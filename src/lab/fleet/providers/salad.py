"""The fleet's SaladCloud provider (:class:`~lab.fleet.providers.base.Provider`): the Container
Engine API at ``https://api.salad.com/api/public``, plain HTTP through ``requests`` (imported
inside :func:`_new_session` only, so this module imports without the ``fleet`` extra).

What it is built on was read in Salad's public OpenAPI (``0.9.0-alpha.17``) and docs
(``research/19-multi-provider-fleet/salad.md``) -- **not off a live account: the Salad spike
(G1) is deferred** (no credit), so :data:`RESTART_POLICY` and the billing tail in
:data:`SALAD_TRAITS` are provisional and Salad stays opt-in (``--providers salad``) and behind
the watcher gate (:func:`watcher_covers`). Salad sells by *GPU class* at a price per priority
(``batch`` is the cheapest), with an availability *estimate* per class and priority, an
org-wide replica quota, no host id before allocation, no spend API, no idempotency key, no
instance-scoped stop and no lease; a group name is unique in its project for ever, even after
its delete.

Rules, as for Vast and RunPod (:mod:`lab.fleet.vast`, :mod:`lab.fleet.providers.runpod`):

* **One container group per machine**, ``replicas: 1`` and one GPU class, named by the
  machine's fleet label: the price is known, and destroying one machine is deleting one group
  (Salad has no delete-one-replica call and does not say which class a replica got).
* **The instance id is** ``salad:<group name>``: every group endpoint takes the name in its
  path, so a destroy needs no lookup (a listing that fails cannot block it), the label sweep
  reads it straight off the listing, and -- names never being reused -- it can never come to
  mean another group. The group's uuid would need a name lookup before every destroy.
* **Ownership is an anchored match on the whole group name** (``run_label_re``/
  ``is_fleet_label``) over this one org and project -- for a run's clients, the pair pinned
  in its spec (R19, :func:`scope_refusal`); else ``SALAD_ORG``/``SALAD_PROJECT``.
* **A destroy always sends the stop, then the delete, and the delete's answer decides** (the
  stop's 404 is undocumented). A delete answered 404 is ``confirmed`` only once this client
  has listed the project whole: before that it may mean a wrong org or project, not a group
  that is gone (R19).
* **The account key never leaves this module.** It is read from ``SALAD_API_KEY`` or the file
  ``SALAD_API_KEY_FILE`` names (:func:`~lab.fleet.providers.base.read_key`), sent only in the
  ``Salad-Api-Key`` header, and masked out of every text this module makes. A group is made
  with no environment. Its command carries a **pre-signed GET of the boot script** -- a secret:
  it is masked out of every error text, and listed groups are projected onto
  :data:`GROUP_FIELDS` (never ``container.command``/``environment_variables``).
* **One attempt per request**, at least ``traits.min_interval_s`` (0.30 s: Salad allows 240
  calls a minute per key, one per 0.25 s, so 0.30 s keeps a margin under it) apart, on this
  client's clock. **A create is never retried**: Salad
  has no idempotency key, so a create whose reply was lost (or a 5xx) is *unknown* -- the loop
  keeps its slice committed until the label sweep adopts the group or shows there is none.
* **A listing is whole or it raises** (:class:`SaladListingError`, R24): the group list, and
  the instances of every group kept.
* **Never a command Salad's security filter rejects** (``curl``/``wget``/``perl`` right after
  ``;``, ``|`` or ``||``, per Salad's "Specifying a Command"): :func:`filter_hazard`; such a rent
  is refused before anything is sent, and Salad is stopped for the run with the reason.

**Renting fast without trusting the estimate.** Salad's availability is "an estimate, not a
reservation" (other customers can take the nodes first), and a create on a class with no node
free is still answered 201: its instance stays ``allocating``. So a search offers half of a
class's estimate, rounded up (:data:`ESTIMATE_SHARE`), up to :data:`MAX_OFFERS_PER_CLASS` -- a
fixed fleet's whole size in one search where the estimate shows it (live run
``20261221-180908-dacfb4`` got 4 a search, a search every ~2 min, and spent 14.5 of its 18 min
renting 32) -- with the estimate still read at most once per class per
:data:`AVAILABILITY_TTL_S` and lowered by one per create meanwhile. What stands in for a create
that failed for capacity is a group this client created that was never seen placed and still
waits for a node :data:`ALLOCATE_STALL_S` after its create (as
:meth:`SaladProvider.instances_for_run` lists it): its class is *held* -- no offer of it, and a
rent of one made before is refused unsent -- while such a group is listed and for
:data:`CLASS_HOLD_S` after the last listing that saw one.

Refusals (``RentResult``), by the problem ``type`` Salad names the cause with: a 429 is a rate
limit; over the replica quota creates nothing and holds further creates until the quota is read
again; ``name_conflict`` is *unknown* (a group of that name exists or existed); a class Salad no
longer has, or whose resource options it refuses (``gpu_class_no_longer_available``,
``invalid_*_option``), is refused for the rest of the run; no credits, 401/403, 404 (the org or
project) or any other 4xx stops Salad for the run.
"""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Literal

from lab.fleet.boot import salad_command
from lab.fleet.gpus import canonical, is_cuda_gpu
from lab.fleet.providers.base import (
    BootPayload,
    Id,
    Instance,
    ListingError,
    Offer,
    ProviderTraits,
    RentResult,
    created_time,
    id_sort_key,
    read_key,
)
from lab.fleet.vast import CallSpacing, is_fleet_label, run_label_re, vast_gpu_name
from lab.redact import redact

SALAD_API = "https://api.salad.com/api/public"
#: Priorities, cheapest first (``batch`` is the portal's "Lowest").
PRIORITIES = ("batch", "low", "medium", "high")
#: An availability estimate is reused for this long per class (Salad: "don't poll continuously");
#: meanwhile each create lowers the cached count by one.
AVAILABILITY_TTL_S = 300
#: The share of a class's availability estimate one search offers, rounded up: the count is
#: "an estimate, not a reservation" -- other customers can take those nodes first, and it counts
#: nodes where our workload exited non-zero, which Salad will not give us again
#: (https://docs.salad.com/container-engine/how-to-guides/troubleshooting).
ESTIMATE_SHARE = 0.5
#: The most offers one class makes in one search, whatever Salad's estimate says: a fixed fleet
#: of up to this many on one class rents in one search (the quota left caps it too). It was 4,
#: which took live run 20261221-180908-dacfb4 8 searches (~2 min apart) to rent 32.
MAX_OFFERS_PER_CLASS = 32
#: A group this client created, never seen placed (no instance ever past ``allocating``), not
#: ended, with an instance and every instance ``allocating`` this long after its create, is a
#: create that failed for capacity: Salad answers 201 whatever the supply, and a class with no
#: node free leaves the instance allocating (troubleshooting). The one live measurement was
#: create -> running in 15 s; 8 creates at batch were all past allocating within 62 s.
ALLOCATE_STALL_S = 180.0
#: How long a class with a stalled group is held (no offer of it, no create on it), counted from
#: the last listing that saw one of its groups stalled (so: while one is listed, and then this). Twice the availability TTL, so the
#: estimate is read afresh when the hold ends.
CLASS_HOLD_S = 600.0
#: What a container does when it exits. Provisional -- not yet live-verified (G1 deferred): the
#: docs never say what ``never`` does on exit (an older page says an exited container is
#: restarted or reallocated), so G1 checks it ends the replica and its billing.
RESTART_POLICY = "never"
#: The group's container (the builder's calls; G1/L2 raises them only if allocation fails).
GROUP_CPU = 2
GROUP_MEMORY_MB = 4096
#: Salad's disk limit, in whole GB (troubleshooting: "from 1 to 250").
MAX_DISK_GB = 250
#: A watcher heartbeat younger than this covers a run (the design: fresher than 5 min).
WATCHER_FRESH_S = 300.0
#: How long Salad may bill after a stop: "several minutes" in the docs. Provisional -- not yet
#: live-verified (G1 deferred).
STOP_TO_BILLING_END_S = 900.0
#: The watcher's reaction when the controller dies: its 15 min silence rule plus one 60 s cycle.
WATCHER_REACTION_S = 960.0

#: Salad's traits: the billing tail is the stop-to-billing-end latency plus the watcher's
#: reaction (provisional -- not yet live-verified, G1 deferred), a 30 % dead-launch prior
#: (consumer PCs, Windows hosts, image pulls into Salad's own registry), a 45 min boot
#: allowance (allocation and the pull are unbilled but slow), a 0.30 s politeness spacing (Salad
#: allows 240 calls a minute per key: 0.25 s would sit exactly on it), no self-stop (nothing on
#: the box can end its own billing) and no lease.
SALAD_TRAITS = ProviderTraits(
    billing_tail_s=STOP_TO_BILLING_END_S + WATCHER_REACTION_S,
    dead_prior=0.3,
    boot_allowance_s=2700.0,
    min_interval_s=0.30,
    self_stop="none",
    lease_s=None,
)

#: ``requests``' timeout for each call; the loop also bounds each call as a whole.
CALL_TIMEOUT_S = 30.0
#: The loop's bound on any one call, whatever ``requests`` does.
CALL_BOUND_S = 45.0

_NAME = re.compile(r"[a-z][a-z0-9-]{0,61}[a-z0-9]")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_URL_QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")
_FILTERED = re.compile(r"(;|\|\||\|)\s*(curl|wget|perl)\b")
_MASK = "…REDACTED…"
_FETCH_MASK = "<pre-signed URL>"

#: Problem types (Salad's troubleshooting table) and what each means for a create.
_QUOTA_TYPES = frozenset({"created_replicas_quota_exceeded", "replicas_quota_exceeded",
                          "updated_replicas_quota_exceeded"})
_CLASS_TYPES = frozenset({"gpu_class_no_longer_available", "invalid_gpu_option",
                          "invalid_ram_option", "invalid_storage_option", "invalid_cpu_option"})
#: Group statuses after which a group with no instance bills nothing until it is started again.
_ENDED = frozenset({"stopped", "succeeded", "failed"})
#: Instance states, furthest along first: a listed group reads as its furthest instance.
_STATE_ORDER = ("running", "creating", "downloading", "allocating", "stopping")
#: Instance states that mean a node took the group (it was placed).
_PLACED_STATES = frozenset({"downloading", "creating", "running", "stopping"})

#: Fields of a listed group we keep. Never ``container.command`` (the boot command and its
#: pre-signed URL), ``environment_variables``, ``registry_authentication`` or ``logging``.
GROUP_FIELDS = (
    "id", "name", "display_name", "priority", "replicas", "restart_policy", "autostart_policy",
    "create_time", "update_time", "version", "pending_change", "country_codes",
)
_CONTAINER_FIELDS = ("image", "resources", "priority")
_STATE_FIELDS = ("status", "start_time", "finish_time", "instance_status_counts")
_INSTANCE_FIELDS = ("id", "machine_id", "state", "ready", "started", "update_time", "version")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class SaladListingError(ListingError):
    """The project's container groups could not be read whole. Never a partial list."""


class SaladCallError(RuntimeError):
    """A call that got no HTTP answer (a timeout, a dropped connection), its text made safe."""


def _new_session() -> Any:
    """A ``requests`` session for the Salad API: one attempt per request (requests' default
    adapter retries nothing) and no credentials of its own -- the key goes into each request's
    header. The seam ``tests/conftest.py`` refuses outside ``live_cloud`` tests."""
    import requests

    return requests.Session()


def _num(v: Any) -> float | None:
    """A positive finite number from a JSON number or Salad's string prices."""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _norm(name: str) -> str:
    return re.sub(r"[\s_]+", "_", vast_gpu_name(name).strip().lower())


def group_name(instance_id: object) -> str | None:
    """The group name in an instance id (``salad:<name>``), or None when it is not a Salad
    group's -- then nothing may be sent for it."""
    if not isinstance(instance_id, str) or not instance_id.startswith("salad:"):
        return None
    name = instance_id.removeprefix("salad:")
    return name if _NAME.fullmatch(name) else None


def filter_hazard(command: Sequence[str]) -> str | None:
    """Why Salad's security filter would reject ``command`` -- ``curl``, ``wget`` or ``perl``
    right after ``;``, ``|`` or ``||`` in any element (Salad's "Specifying a Command": a create
    can be refused, an update left stuck on the old version) -- or None. The reason names the
    element and the words, never the element itself (it carries the pre-signed URL)."""
    for i, element in enumerate(command):
        m = _FILTERED.search(element)
        if m is not None:
            return (f"{m.group(2)!r} right after {m.group(1)!r} in command element {i} "
                    "(use '&&', a new line, or the program's full path)")
    return None


def _problem_type(data: Any) -> str | None:
    """The cause Salad names in a problem reply's ``type`` (a bare name or a URI ending in it)."""
    t = data.get("type") if isinstance(data, dict) else None
    if not isinstance(t, str) or not t.strip():
        return None
    return re.split(r"[/#]", t.strip().rstrip("/"))[-1].lower() or None


def _parse_at(v: Any) -> datetime | None:
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        t = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None else t.replace(tzinfo=timezone.utc)


def watcher_covers(
    hb: Mapping[str, Any] | None,
    *,
    now: datetime,
    bucket: str,
    salad_org: str,
    salad_project: str,
) -> str | None:
    """Why Salad must be left out of this run's ranking, or ``None`` when a fleet watcher
    covers it: its heartbeat (``fleet/_watcher/heartbeat.json``) is younger than
    :data:`WATCHER_FRESH_S` (and not dated further than that ahead of ``now`` -- a clock that
    far off cannot vouch for anything), names this run's ``bucket``, lists ``"salad"`` among the
    providers it actually watches -- its ``providers``: those its last pass listed whole, not
    merely those it holds keys for (``configured``) -- and watches this
    ``salad_org``/``salad_project``. Nothing on
    a Salad box can end its own billing, so a Salad machine is rented only while something
    other than this loop would end it. A naive time (``at`` or ``now``) is read as UTC."""
    if not isinstance(hb, Mapping):
        return "no fleet watcher heartbeat: nothing would end a Salad machine if this loop died"
    at = _parse_at(hb.get("at"))
    if at is None:
        return "the fleet watcher heartbeat's time is unreadable"
    now = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    age = (now - at).total_seconds()
    if age >= WATCHER_FRESH_S:
        return (f"the fleet watcher's heartbeat is {age:.0f} s old (Salad needs one under "
                f"{WATCHER_FRESH_S:.0f} s)")
    if -age >= WATCHER_FRESH_S:
        return (f"the fleet watcher's heartbeat is dated {-age:.0f} s ahead of now: its clock "
                "cannot vouch for it")
    if hb.get("bucket") != bucket:
        return (f"the fleet watcher watches bucket {str(hb.get('bucket'))[:80]!r}, not this "
                f"run's {bucket!r}")
    providers = hb.get("providers")
    if not isinstance(providers, list) or "salad" not in providers:
        configured = hb.get("configured")
        if isinstance(configured, list) and "salad" in configured:
            return ("the fleet watcher could not list Salad on its last pass, so it could not "
                    "end a Salad machine now")
        return "the fleet watcher does not watch Salad"
    org, project = hb.get("salad_org"), hb.get("salad_project")
    if org != salad_org or project != salad_project:
        return (f"the fleet watcher watches Salad {str(org)[:80]}/{str(project)[:80]}, not "
                f"this run's {salad_org}/{salad_project}")
    return None


def _setting(name: str) -> str:
    """A Salad name setting (``SALAD_ORG``/``SALAD_PROJECT``) from the environment: it goes
    into every path, so it must be a Salad name."""
    val = os.environ.get(name, "").strip()
    if not val:
        raise RuntimeError(f"Salad needs {name}: set it to your Salad "
                           f"{'organization' if name == 'SALAD_ORG' else 'project'} name")
    if not _NAME.fullmatch(val):
        raise RuntimeError(f"{name} is not a Salad name (lowercase letters, digits and "
                           "hyphens, starting with a letter)")
    return val


def scope_refusal(
    org: str | None, project: str | None, *, env: Mapping[str, str] | None = None
) -> str | None:
    """Why a run's Salad machines must not be rented, listed or destroyed from this process on
    its pinned ``org``/``project`` (the run spec's ``salad_org``/``salad_project``), or
    ``None``. Ruling R19: a run names its Salad scope once, at submit, and every client built
    for it uses exactly that -- a wrong project that exists lists whole and empty, and every
    destroy there would read confirmed while the run's groups bill in the right one. So: the
    pair must be pinned, be Salad names, and agree with ``SALAD_ORG``/``SALAD_PROJECT`` here
    (``env``, default ``os.environ``) where those are set -- a setting that differs means this
    process's key and settings are for another scope, and nothing it reads may stand for the
    run's."""
    if not org or not project:
        return ("the run names Salad but pins no Salad organization and project (salad_org and "
                "salad_project in its spec)")
    if not _NAME.fullmatch(org) or not _NAME.fullmatch(project):
        return "the run's pinned Salad organization and project are not Salad names"
    env = os.environ if env is None else env
    for var, pinned in (("SALAD_ORG", org), ("SALAD_PROJECT", project)):
        here = env.get(var, "").strip()
        if here and here != pinned:
            return (f"{var} is {here[:80]!r} here, but the run is pinned to {pinned!r}: its Salad "
                    "groups are read and destroyed only in its own organization and project")
    return None


class SaladProvider:
    """The Salad provider (:class:`~lab.fleet.providers.base.Provider`).

    ``session``: what calls go through -- a ``requests`` session (:func:`_new_session`, the
    default), the loop's bounded wrapper of one, or a test's fake; it is called as
    ``session.request(method, url, params=, json=, headers=, timeout=)``. ``priority``: the
    run's Salad priority (``batch``/``low``/``medium``/``high``), what every offer is priced at
    and every group is created with. ``key``/``org``/``project``: by default from
    ``SALAD_API_KEY``/``SALAD_API_KEY_FILE``, ``SALAD_ORG`` and ``SALAD_PROJECT`` (missing:
    raises here, never at the first call). ``clock``/``sleep`` space the calls and age the
    availability cache; ``wall`` stamps offer ids. ``spacing``: a politeness clock shared with
    other clients."""

    name = "salad"
    traits = SALAD_TRAITS

    def __init__(
        self,
        session: Any | None = None,
        *,
        priority: str,
        key: str | None = None,
        org: str | None = None,
        project: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        wall: Callable[[], datetime] = utcnow,
        timeout_s: float = CALL_TIMEOUT_S,
        spacing: CallSpacing | None = None,
    ) -> None:
        if priority not in PRIORITIES:
            raise ValueError(f"Salad priority {priority!r} is not one of {', '.join(PRIORITIES)}")
        key = key if key is not None else read_key("SALAD_API_KEY")
        if not key:
            raise RuntimeError("Salad needs an API key: set SALAD_API_KEY, or "
                               "SALAD_API_KEY_FILE to the file that holds it")
        self._key = key
        self.org = org if org is not None else _setting("SALAD_ORG")
        self.project = project if project is not None else _setting("SALAD_PROJECT")
        if not _NAME.fullmatch(self.org) or not _NAME.fullmatch(self.project):
            raise ValueError("the Salad org and project must be Salad names")
        self.priority = priority
        self._session = session if session is not None else _new_session()
        self._clock = clock
        self._sleep = sleep
        self._wall = wall
        self._timeout = timeout_s
        self._spacing = spacing if spacing is not None else CallSpacing()
        #: What the last :meth:`search` did, one line per read and a summary (the loop logs it).
        self.last_search: list[str] = []
        self._last_stamp = 0
        #: class uuid -> {priority: $/h}, from the last class read (the listing's billed price).
        self._prices: dict[str, dict[str, float]] = {}
        #: (class uuid, disk GB) -> (read at, on the client's clock; the availability reply).
        self._available: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}
        #: Replicas the org may still create, as of the last quota read (None: unreadable).
        self._quota_left: int | None = None
        #: Classes Salad refused for this run: uuid -> why.
        self._refused: dict[str, str] = {}
        #: Groups this client created: name -> (created at, on the client's clock; class uuid).
        self._created: dict[str, tuple[float, str]] = {}
        #: Held classes: uuid -> (held until, on the client's clock; this run's groups on it
        #: seen stalled at the last listing that saw any).
        self._held: dict[str, tuple[float, int]] = {}
        #: Groups a listing has seen placed (an instance past ``allocating``): never a stall
        #: again, even when Salad reallocates them (their instance ``allocating`` once more).
        self._placed: set[str] = set()
        #: Has this client listed the project whole (so it exists, for this key)? Until then a
        #: delete answered 404 proves nothing (R19).
        self._scope_seen = False

    def __repr__(self) -> str:
        return f"SaladProvider(priority={self.priority!r})"

    # -- the wire -------------------------------------------------------------------------------
    def _safe(self, text: object, hide: Sequence[str | None] = ()) -> str:
        """``text`` fit for a log or an error: the key masked wherever it appears, each of
        ``hide`` (a pre-signed URL) and its query masked, then ``lab.redact`` and URL queries
        cut."""
        s = str(text).replace(self._key, _MASK)
        for h in hide:
            if h:
                s = s.replace(h, _FETCH_MASK)
                if "?" in h:
                    s = s.replace(h.split("?", 1)[1], _MASK)
        return _URL_QUERY.sub(r"\1?<query-redacted>", redact(s))[:500]

    def _next_call_at(self) -> float:
        now = self._clock()
        last = self._spacing.last
        return now if last is None else max(now, last + self.traits.min_interval_s)

    def _project_path(self, suffix: str = "") -> str:
        return f"/organizations/{self.org}/projects/{self.project}/containers{suffix}"

    def _request(
        self, method: str, path: str, *, body: Any = None, hide: Sequence[str | None] = ()
    ) -> tuple[int, Any]:
        """One call: ``(HTTP status, JSON body or None)``. A call that got no answer raises
        :class:`SaladCallError`, its text safe to log."""
        headers = {"Salad-Api-Key": self._key, "Accept": "application/json"}
        with self._spacing.lock:  # one call at a time on a shared clock, each spaced
            last = self._spacing.last
            if last is not None:
                wait = last + self.traits.min_interval_s - self._clock()
                if wait > 0:
                    self._sleep(wait)
            try:
                resp = self._session.request(method, SALAD_API + path, params=None, json=body,
                                             headers=headers, timeout=self._timeout)
                status = getattr(resp, "status_code", None)
                if isinstance(status, bool) or not isinstance(status, int):
                    raise RuntimeError("the reply carries no HTTP status")
                try:
                    data = resp.json()
                except Exception:  # noqa: BLE001 — an empty (202) or non-JSON body
                    data = None
            except Exception as e:  # noqa: BLE001 — no answer: the caller judges what it means
                raise SaladCallError(self._safe(
                    f"Salad {method} {path}: {type(e).__name__}: {e}", hide)) from None
            finally:
                self._spacing.last = self._clock()
        return status, data

    def _detail(self, status: int, data: Any, hide: Sequence[str | None] = ()) -> str:
        """Salad's own words for an error reply: the problem ``type``, then ``detail`` (or
        ``title``)."""
        words = None
        if isinstance(data, dict):
            for k in ("detail", "title"):
                if isinstance(data.get(k), str) and data[k]:
                    words = data[k]
                    break
        kind = _problem_type(data)
        text = f"{kind}: {words}" if kind and words else kind or words or f"HTTP {status}"
        return self._safe(text, hide)

    # -- search ---------------------------------------------------------------------------------
    def _read_classes(self) -> list[dict[str, Any]]:
        status, data = self._request("GET", f"/organizations/{self.org}/gpu-classes")
        if status != 200:
            raise RuntimeError(f"Salad answered {status}: {self._detail(status, data)}")
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise RuntimeError("the reply carries no list of GPU classes")
        rows = [r for r in items if isinstance(r, dict)]
        for r in rows:
            uuid, prices = r.get("id"), r.get("prices")
            if isinstance(uuid, str) and isinstance(prices, list):
                self._prices[uuid] = {
                    p["priority"]: v for p in prices if isinstance(p, dict)
                    and p.get("priority") in PRIORITIES and (v := _num(p.get("price"))) is not None
                }
        return rows

    def _read_quota(self) -> int:
        """Replicas the org may still create: ``container_replicas_quota`` less
        ``container_replicas_used``. Raises when it cannot be read."""
        status, data = self._request("GET", f"/organizations/{self.org}/quotas")
        if status != 200:
            raise RuntimeError(f"Salad answered {status}: {self._detail(status, data)}")
        q = data.get("container_groups_quotas") if isinstance(data, dict) else None
        quota = _int(q.get("container_replicas_quota")) if isinstance(q, dict) else None
        used = _int(q.get("container_replicas_used")) if isinstance(q, dict) else None
        if quota is None or used is None:
            raise RuntimeError("the reply carries no replica quota")
        return max(quota - used, 0)

    def _fits(self, row: Mapping[str, Any], disk_bytes: int) -> str | None:
        """Why a create of our group on this class would be refused for its bounds, or None."""
        for lo, hi, have, what in (("min_vcpu", "max_vcpu", GROUP_CPU, "vCPU"),
                                   ("min_ram", "max_ram", GROUP_MEMORY_MB, "MB of RAM"),
                                   ("min_storage", "max_storage", disk_bytes, "bytes of disk")):
            a, b = _int(row.get(lo)), _int(row.get(hi))
            if (a is not None and have < a) or (b is not None and b > 0 and have > b):
                return f"{have} {what} is outside the class's {a}-{b}"
        return None

    def _availability(self, uuid: str, disk_gb: int) -> tuple[dict[str, Any], bool]:
        """The availability reply for one class (``(reply, read now)``), from the cache while it
        is younger than :data:`AVAILABILITY_TTL_S`. Raises when it cannot be read."""
        cached = self._available.get((uuid, disk_gb))
        if cached is not None and self._clock() - cached[0] < AVAILABILITY_TTL_S:
            return cached[1], False
        status, data = self._request(
            "POST", f"/organizations/{self.org}/availability/sce-gpu-availability",
            body={"gpu_classes": [uuid], "cpu": GROUP_CPU, "memory": GROUP_MEMORY_MB,
                  "storage_amount": disk_gb * 1024**3})
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(f"Salad answered {status}: {self._detail(status, data)}")
        self._available[(uuid, disk_gb)] = (self._clock(), data)
        return data, True

    def search(
        self,
        *,
        gpu_names: list[str] | None,
        disk_gb: int,
        min_cuda: float | None = None,
        dead: Any = None,
        price_bands: int = 1,
        max_s: float | None = None,
    ) -> list[Offer]:
        """By-class offers at the run's priority, cheapest first. Reads the GPU classes every
        search, the replica quota when some class is a candidate, and each candidate class's
        availability (one class per
        call, sized as the group will be: 2 vCPU, 4096 MB, ``disk_gb``) at most once per
        :data:`AVAILABILITY_TTL_S`. A candidate is a single-model NVIDIA CUDA class -- of
        ``gpu_names`` (the run's cards, in Vast's spelling), when given -- with a price at the
        run's priority, whose bounds admit our group, and that Salad has not refused this run.
        It is ``min(ceil(available at the priority x ESTIMATE_SHARE), quota left,
        MAX_OFFERS_PER_CLASS)`` copies of one offer, each with its
        own id ``salad:<class uuid>:<priority>@<stamp>#<k>`` (the stamp: the search's wall time
        in whole seconds, one more than the last search's when two fall in one second). A class
        held for a stalled create (:meth:`instances_for_run`) offers nothing and is not asked
        about until its hold ends.

        Never an offer: AMD, workload buckets (``Stable Diffusion Compatible``) and multi-model
        classes; an availability reply that leaves the priority out (*unknown*, not zero); a
        disk outside Salad's 1-250 GB. An unreadable quota caps by availability alone (a create
        over quota is refused, creating nothing). ``min_cuda``, ``dead`` and ``price_bands``
        change nothing (a ``min_cuda`` is only said in :attr:`last_search`): Salad filters by
        no CUDA version and names no host. ``max_s`` stops the
        availability reads (never the class list or the quota). Raises when the class list
        cannot be read, or every availability read this search needed failed."""
        log: list[str] = []
        self.last_search = log
        stamp = max(int(self._wall().timestamp()), self._last_stamp + 1)
        self._last_stamp = stamp
        if not 1 <= disk_gb <= MAX_DISK_GB:
            log.append(f"no offers: a {disk_gb} GB disk is outside Salad's 1-{MAX_DISK_GB} GB")
            return []
        started = self._clock()
        try:
            rows = self._read_classes()
        except Exception as e:  # noqa: BLE001 — no class list: nothing can be offered
            why = self._safe(e)
            log.append(f"the GPU class list could not be read ({why})")
            raise RuntimeError(f"the Salad GPU classes could not be read ({why})") from None
        wanted = {_norm(n) for n in gpu_names} if gpu_names else None
        candidates: list[tuple[str, str, float]] = []  # (uuid, name, price)
        disk_bytes = disk_gb * 1024**3
        for row in rows:
            uuid, name = row.get("id"), row.get("name")
            if not isinstance(uuid, str) or not _UUID.fullmatch(uuid) or not isinstance(name, str):
                continue
            if not is_cuda_gpu("salad", name) or row.get("gpu_count") not in (None, 1):
                continue
            if wanted is not None and _norm(canonical("salad", name)) not in wanted:
                continue
            if uuid in self._refused:
                log.append(f"{name}: refused by Salad earlier in this run ({self._refused[uuid]})")
                continue
            price = self._prices.get(uuid, {}).get(self.priority)
            if price is None:
                log.append(f"{name}: no price at priority {self.priority}")
                continue
            bounds = self._fits(row, disk_bytes)
            if bounds is not None:
                log.append(f"{name}: left out ({bounds})")
                continue
            candidates.append((uuid, name, price))
        if min_cuda is not None:
            log.append(f"a minimum CUDA {min_cuda:g} cannot be asked of Salad (it filters by no "
                       "CUDA version): a host whose driver is older fails the launch")
        if not candidates:
            log.append(f"no offers: none of {len(rows)} GPU classes is a candidate")
            return []
        try:
            self._quota_left = self._read_quota()
            log.append(f"replica quota: {self._quota_left} left")
        except Exception as e:  # noqa: BLE001 — advisory: Salad refuses a create over quota
            self._quota_left = None
            log.append(f"the replica quota could not be read ({self._safe(e)}): offers are "
                       "capped by availability alone")
        if self._quota_left == 0:
            log.append("no offers: no replica quota left")
            return []
        out: list[Offer] = []
        read_ok = failed = 0
        for uuid, name, price in candidates:
            held = self._hold(uuid)
            if held is not None:
                log.append(f"{name}: {held}: no offer")
                continue
            fresh = self._available.get((uuid, disk_gb))
            if (fresh is None or self._clock() - fresh[0] >= AVAILABILITY_TTL_S) and (
                    max_s is not None and self._next_call_at() - started >= max_s):
                log.append(f"{name}: availability not read (the {max_s:g} s wall-time cap)")
                continue
            try:
                reply, read = self._availability(uuid, disk_gb)
            except Exception as e:  # noqa: BLE001 — offers are advisory: this class's are out
                failed += 1
                log.append(f"{name}: the availability read failed ({self._safe(e)})")
                continue
            read_ok += 1
            count = _int(reply.get(f"available_gpu_{self.priority}"))
            if count is None:
                log.append(f"{name}: availability at {self.priority} is unknown (not in the "
                           "reply): no offer")
                continue
            share = math.ceil(max(count, 0) * ESTIMATE_SHARE)
            capacity = max(min(share, MAX_OFFERS_PER_CLASS, self._quota_left)
                           if self._quota_left is not None
                           else min(share, MAX_OFFERS_PER_CLASS), 0)
            log.append(f"{name}: {count} available at {self.priority} "
                       f"({'read' if read else 'cached'}), ${price:g}/h -> {capacity} offers")
            gpu_name = canonical("salad", name)
            out.extend(
                Offer(
                    offer_id=f"salad:{uuid}:{self.priority}@{stamp}#{k}", machine_id=None,
                    gpu_name=gpu_name, num_gpus=1, dph_total=price,
                    reliability=1.0,  # Salad publishes no per-host reliability
                    cpu_cores=None, compute_cap=None, cuda_max_good=None, disk_gb=None,
                    inet_down_cost_per_gb=None, geolocation=None, dlperf=None,
                    provider="salad", capacity=capacity, tier=self.priority, provider_ref=uuid,
                )
                for k in range(1, capacity + 1)
            )
        if failed and not read_ok:
            raise RuntimeError(f"Salad's availability could not be read for any of {failed} "
                               "classes")
        out.sort(key=lambda o: (o.dph_total, id_sort_key(o.offer_id)))
        log.append(f"kept {len(out)} offers of {len({o.gpu_name for o in out})} models")
        return out

    def _hold(self, uuid: str) -> str | None:
        """Why class ``uuid`` is held now (see :meth:`instances_for_run`), or None."""
        held = self._held.get(uuid)
        if held is None:
            return None
        left = held[0] - self._clock()
        if left <= 0:
            del self._held[uuid]
            return None
        return (f"held {left:.0f} s more: {held[1]} of this run's groups on it were never "
                f"placed, still allocating {ALLOCATE_STALL_S:g} s or more after their create")

    def _note_stalls(self, listed: Sequence[Instance]) -> None:
        """Hold every class with a capacity stall among this run's groups (``listed``), until
        :data:`CLASS_HOLD_S` from now. A group is a stall only when all of these hold:

        * this client created it -- a restarted loop cannot know whether a group was ever
          placed, so it never holds on one it did not create;
        * no listing has seen it placed (an instance past ``allocating``): Salad reallocates a
          group whose node is interrupted, and its instance reads ``allocating`` again long
          after the create;
        * it is not stopped, succeeded or failed;
        * it has an instance, and every instance reads ``allocating`` (a group with none yet
          may be in Salad's image-preparing phase);
        * its create was :data:`ALLOCATE_STALL_S` ago or more.

        Its class is the one it was created on."""
        now = self._clock()
        stalled: dict[str, int] = {}
        for inst in listed:
            mine = self._created.get(inst.label)
            if mine is None or inst.label in self._placed:
                continue
            insts = inst.raw.get("instances")
            states = ([i.get("state") for i in insts if isinstance(i, Mapping)]
                      if isinstance(insts, list) else [])
            if any(st in _PLACED_STATES for st in states):
                self._placed.add(inst.label)
                continue
            cur = inst.raw.get("current_state")
            status = cur.get("status") if isinstance(cur, Mapping) else None
            if (status in _ENDED or not states or any(st != "allocating" for st in states)
                    or now - mine[0] < ALLOCATE_STALL_S):
                continue
            stalled[mine[1]] = stalled.get(mine[1], 0) + 1
        for uuid, n in stalled.items():
            self._held[uuid] = (now + CLASS_HOLD_S, n)

    # -- rent / destroy / renew -----------------------------------------------------------------
    def precheck(self, offer: Offer) -> RentResult | None:
        """The refusal :meth:`rent` would answer for ``offer`` before sending anything and
        before it needs a label or a boot -- not Salad's at this run's priority, a class Salad
        refused earlier, a held class (:meth:`_note_stalls`), the replica quota used up -- or
        None. The loop asks it before it uploads the boot script (review M-2)."""
        uuid, prio = offer.provider_ref, offer.tier
        if (offer.provider != self.name or not isinstance(uuid, str)
                or not _UUID.fullmatch(uuid) or prio != self.priority):
            return RentResult(None, f"offer {offer.offer_id} is not a Salad offer at priority "
                              f"{self.priority}: not sent", refused=True)
        if uuid in self._refused:
            return RentResult(None, f"class {uuid} was refused by Salad earlier in this run "
                              f"({self._refused[uuid]}): not sent", refused=True,
                              refuse_offer=True)
        held = self._hold(uuid)
        if held is not None:
            return RentResult(None, f"class {uuid} is {held}: not sent", refused=True)
        if self._quota_left is not None and self._quota_left <= 0:
            return RentResult(None, "no Salad replica quota left as of the last read: not sent",
                              refused=True)
        return None

    def rent(
        self, offer: Offer, *, label: str, image: str, disk_gb: int, boot: BootPayload
    ) -> RentResult:
        """Create one container group for ``offer`` named ``label`` (see the module docstring):
        one replica on the offer's class at the run's priority, :data:`RESTART_POLICY`,
        autostart, 2 vCPU / 4096 MB, ``disk_gb`` of disk, image caching on, no environment,
        and the command
        :func:`~lab.fleet.boot.salad_command` builds from ``boot.fetch_url``. Sent once. A rent
        is refused before anything is sent for an offer that is not Salad's at this run's
        priority, a class Salad refused earlier, a label or disk Salad cannot take, a command
        that does not fit or that Salad's filter rejects (:func:`filter_hazard`), a replica
        quota known to be used up, or a class held for a stalled create (:meth:`_note_stalls`;
        no status, so the offer is not refused for good)."""
        early = self.precheck(offer)
        if early is not None:
            return early
        uuid = str(offer.provider_ref)
        if not _NAME.fullmatch(label):
            why = f"label {label[:80]!r} cannot name a Salad container group: not sent"
            return RentResult(None, why, refused=True, stop_provider=why)
        if not 1 <= disk_gb <= MAX_DISK_GB:
            why = f"a {disk_gb} GB disk is outside Salad's 1-{MAX_DISK_GB} GB: not sent"
            return RentResult(None, why, refused=True, stop_provider=why)
        url = boot.fetch_url
        if not url:
            why = "Salad boots from a fetched script, and this boot has no fetch URL: not sent"
            return RentResult(None, why, refused=True, stop_provider=why)
        try:
            command = salad_command(url)
        except ValueError as e:
            why = f"the boot command cannot go to Salad ({self._safe(e, (url,))}): not sent"
            return RentResult(None, why, refused=True, stop_provider=why)
        hazard = filter_hazard(command)
        if hazard is not None:
            why = (f"Salad's security filter rejects the boot command: {hazard}; not sent "
                   "(lab.fleet.boot.salad_command must change)")
            return RentResult(None, why, refused=True, stop_provider=why)
        body = {
            "name": label,
            "container": {
                "image": image,
                "command": command,
                "resources": {"cpu": GROUP_CPU, "memory": GROUP_MEMORY_MB,
                              "gpu_classes": [uuid], "storage_amount": disk_gb * 1024**3},
                "priority": self.priority,
                # Salad caches the image for the group (``container.image_caching``, a boolean
                # in the create-container-group schema,
                # https://docs.salad.com/reference/saladcloud-api/container-groups/create-container-group;
                # Salad's own recipes set it). Its default is not documented: sent explicitly.
                "image_caching": True,
            },
            "replicas": 1,
            "restart_policy": RESTART_POLICY,
            "autostart_policy": True,
        }
        try:
            status, data = self._request("POST", self._project_path(), body=body, hide=(url,))
        except SaladCallError as e:
            return RentResult(None, f"Salad create got no answer ({e}): a group may exist, and "
                              "the label sweep adopts it")
        return self._answer(status, data, label, uuid, url)

    def _answer(self, status: int, data: Any, label: str, uuid: str, url: str) -> RentResult:
        """What Salad's answer to a create means (see the module docstring)."""
        if 200 <= status < 300:
            named = data.get("name") if isinstance(data, dict) else None
            if named is not None and named != label:
                return RentResult(None, f"Salad create answered {status} for another group "
                                  f"({str(named)[:80]!r})")
            self._created[label] = (self._clock(), uuid)
            if self._quota_left is not None:
                self._quota_left = max(self._quota_left - 1, 0)
            for (u, gb), (at, reply) in list(self._available.items()):  # one fewer to rent
                n = _int(reply.get(f"available_gpu_{self.priority}"))
                if u == uuid and n is not None:
                    self._available[(u, gb)] = (
                        at, {**reply, f"available_gpu_{self.priority}": max(n - 1, 0)})
            return RentResult(f"salad:{label}", None)
        detail = self._detail(status, data, (url,))
        kind = _problem_type(data)
        error = f"Salad {status}: {detail}"
        if not 400 <= status < 500:
            return RentResult(None, f"Salad create answered {status}: {detail}: a group may "
                              "exist, and the label sweep adopts it", status=status)
        if status == 429:
            return RentResult(None, error, refused=True, status=status)
        if kind == "name_conflict":
            # A group of this name exists or existed (names are never reused): if it is ours
            # and live, the label sweep adopts it; if not, the next listings show nothing.
            return RentResult(None, f"{error}: outcome unknown", status=status)
        if kind in _QUOTA_TYPES:
            self._quota_left = 0
            return RentResult(None, f"{error} (the replica quota is used up: nothing more is "
                              "sent until it is read again)", refused=True, status=status)
        if kind in _CLASS_TYPES:
            self._refused[uuid] = kind
            return RentResult(None, f"{error}: class {uuid} is refused for the rest of the run",
                              refused=True, status=status, refuse_offer=True)
        if status in (401, 403):
            stop = f"{error} (the Salad key cannot create container groups here)"
        elif status == 404:
            stop = f"{error} (the Salad organization or project was not found)"
        else:  # no credits, a request bug, ...
            stop = error
        return RentResult(None, stop, refused=True, status=status, stop_provider=stop)

    def destroy(self, instance_id: Id) -> Literal["confirmed", "failed", "unknown"]:
        """Stop the group, then delete it -- always both: the stop's answer decides nothing
        (what its 404 means is not documented), the delete's documented answer decides. 2xx
        (202, asynchronous) ``confirmed``; 404 ``confirmed`` only once this client has listed
        the project whole (R19: until then a 404 may be a wrong org or project, not a group that
        is gone), else ``unknown``; a 429, a 5xx or no answer ``unknown`` (the next round tries
        again); any other 4xx ``failed`` (Salad refused it). An id that is not a Salad group's
        is never sent: ``unknown``. Salad may bill for a while after (the billing tail)."""
        name = group_name(instance_id)
        if name is None:
            return "unknown"
        path = self._project_path(f"/{name}")
        try:
            self._request("POST", path + "/stop")
        except SaladCallError:
            pass  # the delete decides
        try:
            status, _ = self._request("DELETE", path)
        except SaladCallError:
            return "unknown"
        if 200 <= status < 300:
            return "confirmed"
        if status == 404:
            return "confirmed" if self._scope_seen else "unknown"
        if status == 429 or status >= 500:
            return "unknown"
        return "failed" if 400 <= status < 500 else "unknown"

    def renew(self, instance_id: Id, until: datetime) -> bool:
        """Salad has no lease (``traits.lease_s`` is ``None``): nothing to renew."""
        return True

    # -- listing --------------------------------------------------------------------------------
    def _groups(self) -> list[dict[str, Any]]:
        """Every container group in the project (``GET …/containers``; Salad defines no
        pagination for it), or :class:`SaladListingError` -- never part of them."""
        try:
            status, data = self._request("GET", self._project_path())
        except SaladCallError as e:
            raise SaladListingError(f"the container group listing failed: {e}") from None
        if status != 200:
            raise SaladListingError(f"the container group listing answered {status}: "
                                    f"{self._detail(status, data)}")
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise SaladListingError("the container group listing carries no list of groups")
        self._scope_seen = True  # the project exists, for this key: a delete's 404 means gone
        if not all(isinstance(r, dict) for r in items):
            raise SaladListingError("a listed container group is not a readable row")
        return items

    def _instances(self, name: str) -> list[dict[str, Any]]:
        """The instances of group ``name``, or :class:`SaladListingError`."""
        try:
            status, data = self._request("GET", self._project_path(f"/{name}/instances"))
        except SaladCallError as e:
            raise SaladListingError(f"the instances of {name} could not be read: {e}") from None
        if status != 200:
            raise SaladListingError(f"the instances of {name} answered {status}: "
                                    f"{self._detail(status, data)}")
        rows = data.get("instances") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise SaladListingError(f"the instances of {name} are not a readable list")
        return rows

    def _instance(self, g: Mapping[str, Any], insts: list[dict[str, Any]]) -> Instance:
        """One listed group as an :class:`Instance` (see :meth:`instances_for_run`)."""
        name = str(g["name"])
        cur = g.get("current_state")
        status = cur.get("status") if isinstance(cur, dict) else None
        status = status if isinstance(status, str) else ""
        states = [i["state"] for i in insts if isinstance(i.get("state"), str)]
        state = next((s for s in _STATE_ORDER if s in states), states[0] if states else status)
        c = g.get("container")
        container: dict[str, Any] = c if isinstance(c, dict) else {}
        res = container.get("resources")
        classes = res.get("gpu_classes") if isinstance(res, dict) else None
        # A create sends ``container.priority``; a listed group may carry it there or beside
        # ``container`` (not live-verified, G1): either, else the run's own.
        prio = next((p for p in (container.get("priority"), g.get("priority"))
                     if p in PRIORITIES), self.priority)
        dph = (self._prices.get(classes[0], {}).get(str(prio))
               if isinstance(classes, list) and len(classes) == 1
               and isinstance(classes[0], str) else None)
        raw: dict[str, Any] = {k: g[k] for k in GROUP_FIELDS if k in g}
        raw["container"] = {k: container[k] for k in _CONTAINER_FIELDS if k in container}
        if isinstance(cur, dict):
            raw["current_state"] = {k: cur[k] for k in _STATE_FIELDS if k in cur}
            if isinstance(cur.get("description"), str):
                raw["current_state"]["description"] = self._safe(cur["description"])
        raw["instances"] = [{k: i[k] for k in _INSTANCE_FIELDS if k in i} for i in insts]
        return Instance(
            provider="salad", instance_id=f"salad:{name}", label=name, billed_dph=dph,
            host_id=None,  # the platform picks the node, and re-picks it: no host to strike
            state=state, bills=bool(insts) or status not in _ENDED, raw=raw,
            created_at=created_time(g.get("create_time"), "iso"),  # the group's, ISO 8601
        )

    def _matching(self, keep: Callable[[str], bool]) -> list[Instance]:
        """Every group whose name ``keep`` accepts, with its instances. Raises
        :class:`SaladListingError` when the project cannot be listed whole -- or a kept group's
        instances cannot be read."""
        out: list[Instance] = []
        for g in self._groups():
            name = g.get("name")
            if not isinstance(name, str) or not keep(name):
                continue
            if not _NAME.fullmatch(name):
                raise SaladListingError(f"listed group {name[:80]!r} cannot be named")
            out.append(self._instance(g, self._instances(name)))
        return out

    def instances_for_run(self, run_id: str, project: str) -> list[Instance]:
        """This run's groups (the anchored name match), each ``salad:<name>`` with its name as
        the label; its billed price is the class price at the group's priority (Salad has no
        spend API; ``None`` until a search has read the prices); no host; the state of its
        furthest-along instance, else the group's status; ``bills`` unless it is stopped,
        succeeded or failed with no instance left. Raises when the project cannot be listed
        whole. A group still allocating :data:`ALLOCATE_STALL_S` after its create holds its
        class (:meth:`_note_stalls`)."""
        pat = run_label_re(run_id, project)
        listed = self._matching(lambda name: pat.fullmatch(name) is not None)
        self._note_stalls(listed)
        return listed

    def fleet_instances(self) -> list[Instance]:
        """Every group in the project whose name has a fleet label's shape, of any run of any
        project (for the watcher and ``reconcile``, which prove ownership themselves). Raises
        when the project cannot be listed whole."""
        return self._matching(is_fleet_label)
