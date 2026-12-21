"""The fleet's RunPod provider (:class:`~lab.fleet.providers.base.Provider`): REST v2 at
``https://api.runpod.io/v2``, plain HTTP through ``requests`` (imported inside
:func:`_new_session` only, so this module imports without the ``fleet`` extra).

What it is built on was read live on 2026-12-20 (``research/19-multi-provider-fleet/
runpod-l1-spike.md``) or in the v2 OpenAPI spec: RunPod sells by GPU type, at a list price per
cloud (``SECURE``/``COMMUNITY``) with a four-level stock bucket and no host id; out of stock is
an HTTP 400 whose ``detail`` is :data:`OUT_OF_STOCK_DETAIL`; an ``Idempotency-Key`` replays the
first create's pod; ``stopAt`` is a lease the controller moves forward with ``PATCH`` (the pod
stopped ~42 s after it ran out); with ``restarts {NEVER, terminateOnExit}`` a container that
exits removes its pod (a later ``GET`` is a 404); a pod gets a pod-scoped ``RUNPOD_API_KEY``
of its own, which can read and delete only that pod.

Rules, as for Vast (:mod:`lab.fleet.vast`):

* **Ownership is an anchored match on the whole pod name** (``run_label_re``/
  ``is_fleet_label``); the account is listed whole and filtered here, since RunPod has no name
  filter.
* **The account key never leaves this module.** It is read from ``RUNPOD_API_KEY`` or the file
  ``RUNPOD_API_KEY_FILE`` names (:func:`~lab.fleet.providers.base.read_key`), sent only in the
  ``Authorization`` header, and masked out of every text this module makes (``lab.redact``,
  URL queries cut, and the key itself replaced). A pod is created with no ``env``: RunPod puts
  its own pod-scoped key there, and nothing of ours goes on the machine but pre-signed URLs in
  the boot script. Listed pods are projected onto :data:`POD_FIELDS` -- a pod's ``args`` hold
  that script, URLs and all.
* **One attempt per request**, at least ``traits.min_interval_s`` (0.35 s: RunPod allows 180
  calls a minute) apart, on this client's clock. The one exception is a create whose reply was
  lost: :meth:`RunPodProvider.rent` sends it once more with the same ``Idempotency-Key`` (the
  same body), which returns the pod the first attempt made, if it made one.
* **A listing is whole or it raises** (:class:`RunPodListingError`, R24).
* **A rent is "nothing created" only on RunPod's own answer to the one request sent.** Once a
  reply is lost, only a 2xx on the retry settles it; anything else is unknown, and the loop keeps
  the slice committed until its label sweep finds the pod or shows there is none.

Refusals (``RentResult``): out of stock puts that (GPU type, cloud) on a cool-down -- left out
of the next :data:`COOLDOWN_SEARCHES` searches, doubled on each repeat, never longer than
:data:`COOLDOWN_MAX_S` -- and so does a 403 from one pool (RunPod's create table: a pool this
account cannot use, skip that candidate). But RunPod answers a key-scope denial with 403 too (L1),
and a key that can read but not create would cool every pool in turn and never stop: the 403
that makes it :data:`FORBIDDEN_POOLS_TO_STOP` distinct pools stops RunPod for the run. Any other
4xx but a 429 is a request bug, a missing balance (402) or the account's GPU cap (409), and stops
RunPod for the run (``stop_provider``); a 429 is a rate limit.

:data:`RUNPOD_TRAITS` are the builder's calls (billing tail, dead-launch prior, boot allowance,
the lease length within the design's 10-20 min); the L4 evaluation re-measures them.
"""

from __future__ import annotations

import math
import re
import secrets
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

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

RUNPOD_API = "https://api.runpod.io/v2"
#: RunPod's out-of-stock answer to a create (HTTP 400), word for word (L1, 2026-12-20).
OUT_OF_STOCK_DETAIL = ("There are no longer any instances available with the requested "
                       "specifications. Please refresh and try again.")
#: Offers per (GPU type, cloud) by the catalog's stock bucket (the builder's call; NONE is none).
CAPACITY = {"LOW": 1, "MEDIUM": 2, "HIGH": 4}
_STOCK_OF = {n: stock for stock, n in CAPACITY.items()}
#: A search line names at most this many cards per cloud (cheapest first), then "and N more".
MAX_LOGGED_CARDS = 8
#: The clouds searched, in this order (the catalog defaults to SECURE; each needs its own read).
CLOUDS = ("SECURE", "COMMUNITY")

#: RunPod's traits -- the builder's calls, which the L4 evaluation re-measures: a 5 min billing
#: tail after a delete (RunPod bills per second but settles every 5 min, and when the meter stops
#: is not documented), a 15 % dead-launch prior, a 15 min boot allowance, the 0.35 s politeness
#: spacing, self-stop by deleting its own pod, and a 15 min ``stopAt`` lease.
RUNPOD_TRAITS = ProviderTraits(
    billing_tail_s=300.0,
    dead_prior=0.15,
    boot_allowance_s=900.0,
    min_interval_s=0.35,
    self_stop="own_delete",
    lease_s=900.0,
)

#: ``requests``' timeout for each call: (connect, read) seconds. The loop's and the backend's
#: clients also bound each call as a whole (:class:`lab.backends.fleet.BoundedClient`).
CALL_TIMEOUT_S = 30.0
#: The loop's bound on any one call, whatever ``requests`` does.
CALL_BOUND_S = 45.0
#: A lost create reply waits this long before its one same-key retry, so the first attempt has
#: settled and the retry is answered from its record rather than racing it.
CREATE_RETRY_DELAY_S = 3.0
#: An out-of-stock (or 403) (GPU type, cloud) is left out of this many searches, doubled on each
#: repeat (the loop searches every 2 min)...
COOLDOWN_SEARCHES = 2
#: ...and never for longer than this, whatever the count left.
COOLDOWN_MAX_S = 1800.0
#: Distinct (GPU type, cloud) pools whose create answered 403 before RunPod is stopped for the
#: run: one is a pool this account cannot use; two are most likely the key (no ``pods:write``).
FORBIDDEN_POOLS_TO_STOP = 2
_MAX_PAGES = 100
_PAGE_LIMIT = 1000  # the API's maximum
_POD_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_URL_QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")
_MASK = "…REDACTED…"

#: Fields of a listed pod we keep. Never ``args``/``cmd``/``entrypoint`` (the boot script and its
#: pre-signed URLs), ``env`` or ``ssh``.
POD_FIELDS = (
    "id", "name", "status", "desiredStatus", "cloud", "dataCenterId", "cudaVersion", "cost",
    "gpu", "image", "disk", "createdAt", "startedAt", "stopAt", "restarts", "locked",
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RunPodListingError(ListingError):
    """The account's pods could not be read whole. Never a partial list."""


class RunPodCallError(RuntimeError):
    """A call that got no HTTP answer (a timeout, a dropped connection), its text made safe."""


def _new_session() -> Any:
    """A ``requests`` session for the RunPod API: one attempt per request (requests' default
    adapter retries nothing) and no credentials of its own -- the key goes into each request's
    header. The seam ``tests/conftest.py`` refuses outside ``live_cloud`` tests."""
    import requests

    return requests.Session()


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _norm(name: str) -> str:
    return re.sub(r"[\s_]+", "_", vast_gpu_name(name).strip().lower())


def _rfc3339(t: datetime) -> str:
    """``t`` as RFC 3339 in UTC, whole seconds (a naive time is taken as UTC)."""
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cuda(v: float | None) -> str | None:
    """A minimum CUDA version as RunPod spells it (``major.minor``), or None."""
    return None if v is None else f"{v:.1f}"


def pod_id(instance_id: object) -> str | None:
    """The pod id in an instance id (``runpod:<pod id>``), or None when it is not a RunPod
    pod's -- then nothing may be sent for it."""
    if not isinstance(instance_id, str) or not instance_id.startswith("runpod:"):
        return None
    pid = instance_id.removeprefix("runpod:")
    return pid if _POD_ID.fullmatch(pid) else None


def instance_from_runpod(row: Mapping[str, Any]) -> Instance:
    """One listed pod (projected onto :data:`POD_FIELDS`) as an :class:`Instance`:
    ``runpod:<pod id>``, its name as the label, its billed price (the pod's ``cost``, the
    hourly compute rate; ``None`` when it is not a positive number), no host (RunPod names
    none), its ``status``, ``bills=False`` only for an ``EXITED`` (stopped) pod -- created
    with no mounts, a stopped pod keeps nothing that bills -- and its ``createdAt`` (ISO 8601;
    ``None`` when unreadable). A pod with no readable id or name raises :class:`ValueError`: it
    cannot be named."""
    raw = row.get("id")
    if not isinstance(raw, str) or not _POD_ID.fullmatch(raw):
        raise ValueError("a listed pod has no readable id")
    name = row.get("name")
    if not isinstance(name, str):
        raise ValueError(f"listed pod {raw} has no readable name")
    cost = _num(row.get("cost"))
    state = row.get("status") if isinstance(row.get("status"), str) else row.get("desiredStatus")
    state = state if isinstance(state, str) else ""
    return Instance(
        provider="runpod", instance_id=f"runpod:{raw}", label=name,
        billed_dph=cost if cost is not None and cost > 0 else None, host_id=None, state=state,
        bills=state.upper() != "EXITED", raw=dict(row),
        created_at=created_time(row.get("createdAt"), "iso"),
    )


@dataclass
class _Cooldown:
    strikes: int  # out-of-stock (or 403) answers since this (type, cloud) last rented
    searches_left: int
    until: float  # on the client's clock: the cap
    why: str  # what RunPod said: "out of stock", or the 403


class RunPodProvider:
    """The RunPod provider (:class:`~lab.fleet.providers.base.Provider`).

    ``session``: what calls go through -- a ``requests`` session (:func:`_new_session`, the
    default), the loop's or the backend's bounded wrapper of one, or a test's fake; it is called
    as ``session.request(method, url, params=, json=, headers=, timeout=)``. ``key``: the API
    key, by default read from ``RUNPOD_API_KEY``/``RUNPOD_API_KEY_FILE`` (a missing key raises
    here, never at the first call). ``clock``/``sleep`` space the calls; ``wall`` stamps offer
    ids and sets ``stopAt``. ``spacing``: a politeness clock shared with other clients."""

    name = "runpod"
    traits = RUNPOD_TRAITS

    def __init__(
        self,
        session: Any | None = None,
        *,
        key: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        wall: Callable[[], datetime] = utcnow,
        timeout_s: float = CALL_TIMEOUT_S,
        spacing: CallSpacing | None = None,
    ) -> None:
        key = key if key is not None else read_key("RUNPOD_API_KEY")
        if not key:
            raise RuntimeError("RunPod needs an API key: set RUNPOD_API_KEY, or "
                               "RUNPOD_API_KEY_FILE to the file that holds it")
        self._key = key
        self._session = session if session is not None else _new_session()
        self._clock = clock
        self._sleep = sleep
        self._wall = wall
        self._timeout = timeout_s
        self._spacing = spacing if spacing is not None else CallSpacing()
        #: What the last :meth:`search` did, one line per cloud read and a summary (the loop logs
        #: it).
        self.last_search: list[str] = []
        self._cooldowns: dict[tuple[str, str], _Cooldown] = {}
        #: Every (GPU type, cloud) whose create answered 403, in this provider's life.
        self._forbidden: set[tuple[str, str]] = set()
        self._last_stamp = 0
        #: The minimum CUDA version the last search was asked for: every create asks for it too,
        #: so a pod lands only on a host whose driver can start the image.
        self._min_cuda: str | None = None

    def __repr__(self) -> str:
        return "RunPodProvider()"

    # -- the wire -------------------------------------------------------------------------------
    def _safe(self, text: object) -> str:
        """``text`` fit for a log or an error: the key masked wherever it appears, then
        ``lab.redact`` and URL queries cut."""
        s = str(text).replace(self._key, _MASK)
        return _URL_QUERY.sub(r"\1?<query-redacted>", redact(s))[:500]

    def _next_call_at(self) -> float:
        now = self._clock()
        last = self._spacing.last
        return now if last is None else max(now, last + self.traits.min_interval_s)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
        idem: str | None = None,
    ) -> tuple[int, Any]:
        """One call: ``(HTTP status, JSON body or None)``. A call that got no answer raises
        :class:`RunPodCallError`, its text safe to log."""
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        if idem is not None:
            headers["Idempotency-Key"] = idem
        with self._spacing.lock:  # one call at a time on a shared clock, each spaced
            last = self._spacing.last
            if last is not None:
                wait = last + self.traits.min_interval_s - self._clock()
                if wait > 0:
                    self._sleep(wait)
            try:
                resp = self._session.request(
                    method, RUNPOD_API + path, params=dict(params) if params else None,
                    json=body, headers=headers, timeout=self._timeout,
                )
                status = getattr(resp, "status_code", None)
                if isinstance(status, bool) or not isinstance(status, int):
                    raise RuntimeError("the reply carries no HTTP status")
                try:
                    data = resp.json()
                except Exception:  # noqa: BLE001 — an empty or non-JSON body
                    data = None
            except Exception as e:  # noqa: BLE001 — no answer: the caller judges what it means
                raise RunPodCallError(
                    self._safe(f"RunPod {method} {path}: {type(e).__name__}: {e}")) from None
            finally:
                self._spacing.last = self._clock()
        return status, data

    def _detail(self, status: int, data: Any) -> str:
        """RunPod's own words for an error reply (problem+json ``detail``, then ``errors``)."""
        detail = data.get("detail") if isinstance(data, dict) else None
        text = detail if isinstance(detail, str) and detail else f"HTTP {status}"
        errors = data.get("errors") if isinstance(data, dict) else None
        if isinstance(errors, list) and errors:
            text += " (" + "; ".join(str(e) for e in errors[:3]) + ")"
        return self._safe(text)

    # -- search ---------------------------------------------------------------------------------
    def _cooling(self, key: tuple[str, str]) -> bool:
        c = self._cooldowns.get(key)
        return c is not None and c.searches_left > 0 and self._clock() < c.until

    def _cool(self, key: tuple[str, str], why: str) -> _Cooldown:
        """Put (GPU type, cloud) on its cool-down: :data:`COOLDOWN_SEARCHES` searches, doubled
        for each answer like it since that pair last rented, capped at :data:`COOLDOWN_MAX_S`.
        ``why``: RunPod's answer, for the refusals the cool-down makes."""
        prev = self._cooldowns.get(key)
        strikes = prev.strikes + 1 if prev is not None else 1
        c = _Cooldown(strikes=strikes, searches_left=COOLDOWN_SEARCHES * 2 ** (strikes - 1),
                      until=self._clock() + COOLDOWN_MAX_S, why=why)
        self._cooldowns[key] = c
        return c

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
        """By-type offers, cheapest first: one read of the catalog per cloud
        (``GET /v2/catalog/gpus?include=AVAILABILITY&product=POD&cloud=…``, with
        ``minCudaVersion`` when ``min_cuda`` is given), and for each NVIDIA CUDA card in stock
        in that cloud -- of ``gpu_names`` (the run's cards, in Vast's spelling), when given --
        :data:`CAPACITY` copies of one offer at that cloud's list price, each with its own id
        ``runpod:<CLOUD>:<gpu id>@<stamp>#<k>``. The stamp is the search's wall time in whole
        seconds (one more than the last search's when two fall in the same second), so every
        search mints fresh ids. Never an offer: a price of 0 or none (a type not sold in that
        cloud), stock NONE, a cloud whose flag says the type is not sold there, AMD cards and
        other non-CUDA rows, or a (type, cloud) on its cool-down. ``disk_gb``, ``dead`` and
        ``price_bands`` change nothing: RunPod has no per-offer disk and no host to strike, and
        one read holds every type. A cloud whose read fails leaves out only its own offers;
        the search raises when every cloud's did."""
        log: list[str] = []
        self.last_search = log
        stamp = max(int(self._wall().timestamp()), self._last_stamp + 1)
        self._last_stamp = stamp
        self._min_cuda = _cuda(min_cuda)
        wanted = {_norm(n) for n in gpu_names} if gpu_names else None
        cooling = {k for k in self._cooldowns if self._cooling(k)}
        for k in cooling:
            self._cooldowns[k].searches_left -= 1
        started = self._clock()
        out: list[Offer] = []
        failed: list[str] = []
        for i, cloud in enumerate(CLOUDS):
            if i and max_s is not None and self._next_call_at() - started >= max_s:
                log.append(f"{cloud}: not read (the {max_s:g} s wall-time cap)")
                continue
            params: dict[str, Any] = {"include": "AVAILABILITY", "product": "POD",
                                      "cloud": cloud}
            if self._min_cuda is not None:
                params["minCudaVersion"] = self._min_cuda
            try:
                status, data = self._request("GET", "/catalog/gpus", params=params)
                if status != 200:
                    raise RuntimeError(f"answered {status}: {self._detail(status, data)}")
                rows = data.get("gpus") if isinstance(data, dict) else None
                if not isinstance(rows, list):
                    raise RuntimeError("the reply carries no list of GPU types")
            except Exception as e:  # noqa: BLE001 — offers are advisory: this cloud's are out
                why = self._safe(e)
                failed.append(f"{cloud}: {why}")
                log.append(f"{cloud}: the catalog read failed ({why})")
                continue
            got = self._offers(rows, cloud, stamp, wanted, cooling)
            out.extend(got)
            # each card's stock and price, so a run's log says why its offers lost (or won)
            cards = {o.provider_ref: o for o in got}
            priced = sorted(cards.values(), key=lambda o: (o.dph_total, o.gpu_name))
            named = ", ".join(f"{o.gpu_name} {_STOCK_OF.get(o.capacity, '?')} at "
                              f"${o.dph_total:g}/h" for o in priced[:MAX_LOGGED_CARDS])
            if len(priced) > MAX_LOGGED_CARDS:
                named += f" and {len(priced) - MAX_LOGGED_CARDS} more"
            log.append(f"{cloud}: {len(rows)} GPU types, {len(cards)} in stock and wanted -> "
                       f"{len(got)} offers" + (f" ({named})" if named else ""))
        if failed and len(failed) == len(CLOUDS):
            raise RuntimeError("the RunPod catalog could not be read (" + "; ".join(failed) + ")")
        if cooling:
            log.append("cooling down: " + ", ".join(f"{g} {c}" for g, c in sorted(cooling)))
        out.sort(key=lambda o: (o.dph_total, id_sort_key(o.offer_id)))
        log.append(f"kept {len(out)} offers of {len({o.gpu_name for o in out})} models")
        return out

    def _offers(self, rows: list[Any], cloud: str, stamp: int, wanted: set[str] | None,
                cooling: set[tuple[str, str]]) -> list[Offer]:
        out: list[Offer] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            gid = row.get("id")
            if not isinstance(gid, str) or not gid.strip():
                continue
            if row.get("manufacturer") != "NVIDIA" or not is_cuda_gpu("runpod", gid):
                continue
            gpu_name = canonical("runpod", gid)
            if wanted is not None and _norm(gpu_name) not in wanted:
                continue
            if row.get(cloud.lower()) is False:  # not sold in this cloud
                continue
            prices = row.get("price")
            price = _num(prices.get(cloud.lower())) if isinstance(prices, dict) else None
            if price is None or price <= 0:  # 0: not sold in this cloud, never free (L1)
                continue
            capacity = CAPACITY.get(str(row.get("availability")), 0)
            if capacity <= 0 or (gid, cloud) in cooling:
                continue
            out.extend(
                Offer(
                    offer_id=f"runpod:{cloud}:{gid}@{stamp}#{k}", machine_id=None,
                    gpu_name=gpu_name, num_gpus=1, dph_total=price,
                    reliability=1.0,  # RunPod publishes no per-host reliability
                    cpu_cores=None, compute_cap=None, cuda_max_good=None, disk_gb=None,
                    inet_down_cost_per_gb=None, geolocation=None, dlperf=None,
                    provider="runpod", capacity=capacity, tier=cloud, provider_ref=gid,
                )
                for k in range(1, capacity + 1)
            )
        return out

    # -- rent / destroy / renew -------------------------------------------------------------------
    def rent(
        self, offer: Offer, *, label: str, image: str, disk_gb: int, boot: BootPayload
    ) -> RentResult:
        """Create a pod for ``offer`` named ``label``: the image's ENTRYPOINT overridden so
        ``bash -c <boot.script>`` is the container's main process, no SSH, no env, no mounts,
        ``restarts {NEVER, terminateOnExit}`` (the script exiting removes the pod) and a
        ``stopAt`` lease ``traits.lease_s`` ahead. The ``Idempotency-Key`` is
        ``<label>-<token>``, the token fresh for each call; a lost reply or a 5xx is retried
        once with the same key and body (see the module docstring for what each answer
        means)."""
        gid, cloud = offer.provider_ref, offer.tier
        if offer.provider != self.name or not gid or cloud not in CLOUDS:
            return RentResult(None, f"offer {offer.offer_id} is not a RunPod offer: not sent",
                              refused=True)
        if self._cooling((gid, cloud)):
            why = self._cooldowns[(gid, cloud)].why
            return RentResult(None, f"{gid} on {cloud} is cooling down after RunPod refused it "
                              f"({why}): not sent", refused=True)
        gpu: dict[str, Any] = {"id": gid, "count": 1}
        if self._min_cuda is not None:
            gpu["minCudaVersion"] = self._min_cuda
        lease = self.traits.lease_s if self.traits.lease_s is not None else 900.0
        body: dict[str, Any] = {
            "name": label,
            "image": image,
            "cloud": cloud,
            "gpu": gpu,
            "disk": disk_gb,
            "entrypoint": ["bash", "-c", boot.script],
            "startSsh": False,
            "restarts": {"policy": "NEVER", "terminateOnExit": True},
            "stopAt": _rfc3339(self._wall() + timedelta(seconds=lease)),
        }
        idem = f"{label}-{secrets.token_hex(8)}"
        first = self._create(body, idem)
        if isinstance(first, str) or first[0] >= 500:
            self._sleep(CREATE_RETRY_DELAY_S)
            retry = self._create(body, idem)
            lost = first if isinstance(first, str) else f"answered {first[0]}"
            if isinstance(retry, str):
                return RentResult(None, f"RunPod create {lost}; its same-key retry {retry}")
            status, data = retry
            if 200 <= status < 300:
                return self._created(status, data, (gid, cloud))
            # The first attempt may still have made a pod: only a 2xx settles that.
            return RentResult(None, f"RunPod create {lost}; its same-key retry answered "
                              f"{status}: {self._detail(status, data)}", status=status)
        status, data = first
        if 200 <= status < 300:
            return self._created(status, data, (gid, cloud))
        detail = self._detail(status, data)
        error = f"RunPod {status}: {detail}"
        if status == 429:
            return RentResult(None, error, refused=True, status=status)
        if status == 400 and isinstance(data, dict) and data.get("detail") == OUT_OF_STOCK_DETAIL:
            c = self._cool((gid, cloud), "out of stock")
            return RentResult(None, f"RunPod 400, out of stock: {gid} on {cloud} cools down for "
                              f"{c.searches_left} searches ({detail})", refused=True,
                              status=status)
        if status == 403:
            # One pool: this account cannot use it (RunPod: skip the candidate). A second pool:
            # most likely the key itself (no pods:write) -- stop rather than cool every pool.
            self._forbidden.add((gid, cloud))
            c = self._cool((gid, cloud), f"403: {detail}")
            if len(self._forbidden) >= FORBIDDEN_POOLS_TO_STOP:
                stop = (f"RunPod 403 on create for {len(self._forbidden)} pools: {detail} — "
                        "the API key may lack pods:write")
                return RentResult(None, stop, refused=True, status=status, stop_provider=stop)
            return RentResult(None, f"RunPod 403, a pool this account cannot use: {gid} on "
                              f"{cloud} cools down for {c.searches_left} searches ({detail})",
                              refused=True, status=status)
        if 400 <= status < 500:  # a request bug, no balance (402), the GPU cap (409), ...
            return RentResult(None, error, refused=True, status=status, stop_provider=error)
        return RentResult(None, f"RunPod create answered {status}: {detail}", status=status)

    def _create(self, body: dict[str, Any], idem: str) -> tuple[int, Any] | str:
        """One create: ``(status, body)``, or the safe text of why no answer came."""
        try:
            return self._request("POST", "/pods", body=body, idem=idem)
        except RunPodCallError as e:
            return f"got no answer ({e})"

    def _created(self, status: int, data: Any, key: tuple[str, str]) -> RentResult:
        pid = data.get("id") if isinstance(data, dict) else None
        if not isinstance(pid, str) or not _POD_ID.fullmatch(pid):
            return RentResult(None, f"RunPod create answered {status} but named no pod")
        self._cooldowns.pop(key, None)  # it rents again: a later refusal starts afresh
        return RentResult(f"runpod:{pid}", None)

    def destroy(self, instance_id: Id) -> Literal["confirmed", "failed", "unknown"]:
        """``DELETE /v2/pods/<id>``: 2xx (204) or 404 (already gone) is ``confirmed``; a 429 or a
        5xx, or no answer, ``unknown`` (the next round tries again); any other 4xx ``failed``
        (RunPod refused it). An id that is not a RunPod pod's is never sent: ``unknown``."""
        pid = pod_id(instance_id)
        if pid is None:
            return "unknown"
        try:
            status, _ = self._request("DELETE", f"/pods/{pid}")
        except RunPodCallError:
            return "unknown"
        if 200 <= status < 300 or status == 404:
            return "confirmed"
        if status == 429 or status >= 500:
            return "unknown"
        return "failed" if 400 <= status < 500 else "unknown"

    def renew(self, instance_id: Id, until: datetime) -> bool:
        """Move the pod's lease: ``PATCH /v2/pods/<id>`` with ``stopAt`` = ``until``. True on
        200; False for a pod that is gone (404: no lease to move) or an id that is not a RunPod
        pod's (nothing sent); any other answer, or none, raises :class:`RuntimeError` with
        RunPod's words -- the loop logs it and tries again next tick."""
        pid = pod_id(instance_id)
        if pid is None:
            return False
        status, data = self._request("PATCH", f"/pods/{pid}", body={"stopAt": _rfc3339(until)})
        if status == 200:
            return True
        if status == 404:
            return False
        raise RuntimeError(f"RunPod PATCH stopAt answered {status}: {self._detail(status, data)}")

    # -- listing --------------------------------------------------------------------------------
    def _all_pods(self) -> list[dict[str, Any]]:
        """Every pod on the account (``GET /v2/pods``, following ``pagination.nextCursor``), or
        :class:`RunPodListingError` -- never part of them."""
        rows: list[Any] = []
        cursor: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            params: dict[str, Any] = {"limit": _PAGE_LIMIT}
            if cursor is not None:
                params["cursor"] = cursor
            try:
                status, data = self._request("GET", "/pods", params=params)
            except RunPodCallError as e:
                raise RunPodListingError(f"the pod listing failed: {e}") from None
            if status != 200:
                raise RunPodListingError(
                    f"the pod listing answered {status}: {self._detail(status, data)}")
            if not isinstance(data, dict):
                raise RunPodListingError("the pod listing returned something that is not a page")
            pods, page = data.get("pods"), data.get("pagination")
            if not isinstance(pods, list):
                raise RunPodListingError("a pod listing page carries no list of pods")
            if not isinstance(page, dict):
                raise RunPodListingError("a pod listing page carries no pagination: it cannot be "
                                         "read whole")
            rows.extend(pods)
            more, nxt = page.get("hasNextPage"), page.get("nextCursor")
            if more is False:
                break
            if more is not True or not isinstance(nxt, str) or not nxt:
                raise RunPodListingError("a pod listing page says there is more but gives no "
                                         "cursor to it")
            if nxt in seen:
                raise RunPodListingError("the pod listing repeated a cursor: it cannot be read "
                                         "whole")
            seen.add(nxt)
            cursor = nxt
        else:
            raise RunPodListingError(f"the pod listing did not end within {_MAX_PAGES} pages")
        if not all(isinstance(r, dict) for r in rows):
            raise RunPodListingError("a listed pod is not a readable row")
        return rows

    def _matching(self, keep: Callable[[str], bool]) -> list[Instance]:
        """Every pod whose name ``keep`` accepts, projected onto :data:`POD_FIELDS`. Raises
        :class:`RunPodListingError` when the account cannot be listed whole -- or a kept pod
        cannot be named (no readable id)."""
        out: list[Instance] = []
        for r in self._all_pods():
            name = r.get("name")
            if isinstance(name, str) and keep(name):
                try:
                    out.append(instance_from_runpod({k: r[k] for k in POD_FIELDS if k in r}))
                except ValueError as e:
                    raise RunPodListingError(str(e)) from None
        return out

    def instances_for_run(self, run_id: str, project: str) -> list[Instance]:
        """This run's pods (the anchored name match). Raises when the account cannot be listed
        whole."""
        pat = run_label_re(run_id, project)
        return self._matching(lambda name: pat.fullmatch(name) is not None)

    def fleet_instances(self) -> list[Instance]:
        """Every pod whose name has a fleet label's shape, of any run of any project (for the
        watcher and ``reconcile``, which prove ownership themselves). Raises when the account
        cannot be listed whole."""
        return self._matching(is_fleet_label)

    # -- billing (the evaluation report's; the loop's money is FleetState's) ----------------------
    def billed_usd(self, pod_ids: Iterable[Id], since: datetime) -> float | None:
        """What RunPod billed these pods (``runpod:<id>`` or bare ids) from ``since`` on, summed
        from ``GET /v2/billing/pods`` (hour buckets; RunPod snaps ``since`` down to its hour).
        ``None`` when it cannot be read whole. Hour buckets appear some time after the hour
        closes (L1 saw none 6 min after its pods ended), so a read soon after a run undercounts:
        this is for the evaluation report, never for the loop's money."""
        ids = set()
        for p in pod_ids:
            pid = pod_id(p) if isinstance(p, str) and p.startswith("runpod:") else p
            if isinstance(pid, str) and _POD_ID.fullmatch(pid):
                ids.add(pid)
        if not ids:
            return 0.0
        try:
            status, data = self._request("GET", "/billing/pods", params={
                "startTime": _rfc3339(since), "bucketSize": "hour"})
        except RunPodCallError:
            return None
        records = data.get("records") if status == 200 and isinstance(data, dict) else None
        if not isinstance(records, list):
            return None
        total = 0.0
        for rec in records:
            if not isinstance(rec, dict) or rec.get("podId") not in ids:
                continue
            amount = _num(rec.get("totalAmount"))
            if amount is None:
                return None
            total += amount
        return total
