"""The fleet's Vast provider (:class:`~lab.fleet.providers.base.Provider`), direct to Vast.ai:
search, rent, destroy and list *our* rentals.

The SDK client is built lazily (``lab.backends.skypilot._get_vast_client``) so importing this
module never needs ``vastai-sdk``. Three rules shape it:

* **Ownership is an anchored regex on the whole label** (``run_label_re``). The account is shared
  with other experiments; a substring test is how a reconcile once destroyed someone else's jobs.
* **Secrets never leave this module.** ``create_instance`` returns ``instance_api_key``; it is
  never logged, put in an error string or returned. SDK errors carry ``?api_key=`` URLs, so every
  error text passes through ``lab.redact`` and has query strings stripped. Instance rows are
  projected onto a whitelist (raw rows carry ``onstart`` and ``extra_env``).
* **Politeness:** at least ``min_interval_s`` (monotonic) between any two SDK calls.

Two more, for the loop's money rules:

* **A listing is whole or it is an error** (:class:`VastListingError`). A page cap reached, a
  page token seen twice (the API ignores a page parameter it does not know and serves page one
  again), a page that is not a list of rows, or a rental of ours with no readable id raises: a
  partial listing would read as "these rentals are gone", which is how live machines get
  forgotten.
* **A rent is a refusal only when Vast said so** (:attr:`RentResult.refused`). An exception
  without a 4xx answer, a timeout, an unreadable reply or "created but no id" may have created a
  rental that bills; the loop keeps such a slice committed until its label sweep finds it.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Literal

from lab.backends.skypilot import cluster_name_for, parse_cluster_name
from lab.fleet.model import FleetSpec
from lab.fleet.predict import DEAD_PRIOR
from lab.fleet.providers.base import (
    BootPayload,
    Id,
    Instance,
    ListingError,
    ProviderTraits,
    RentResult,
    created_time,
)
from lab.fleet.providers.base import Offer as Offer  # re-exported: it lived here first
from lab.placement import DeadHostMemo, machine_key
from lab.redact import redact

_URL_QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")
_MAX_PAGES = 200
#: Rows per page of the v1 listing (the API's own maximum).
_PAGE_LIMIT = 25
#: Default ceiling on an offer's bandwidth prices, $/GB each way (ruling R21b). Bandwidth is
#: billed by Vast on top of ``dph_total`` and is **not** in a fleet's ``spent_usd``, so offers
#: that could make it matter are not rented.
MAX_INET_COST_PER_GB = 0.02


#: Vast's traits: the run's own defaults (``FleetSpec.billing_tail_s``/``boot_allowance_s``),
#: the measured dead-launch prior and the politeness spacing. The decision core prices a Vast
#: rental with the run's spec and :data:`~lab.fleet.predict.DEAD_PRIOR`, never with these: they
#: are what the other providers' traits are measured against.
VAST_TRAITS = ProviderTraits(
    billing_tail_s=float(FleetSpec.model_fields["billing_tail_s"].default),
    dead_prior=DEAD_PRIOR,
    boot_allowance_s=float(FleetSpec.model_fields["boot_allowance_s"].default),
    min_interval_s=2.0,
    self_stop="own_delete",  # the worker deletes its rental through Vast's per-instance API
    lease_s=None,
)


class VastListingError(ListingError):
    """The account's rentals could not be read whole. Never a partial list."""

# Fields of an instance row we keep. Never ``onstart``/``extra_env``/``jupyter_token``.
INSTANCE_FIELDS = (
    "id",
    "label",
    "actual_status",
    "cur_state",
    "intended_status",
    "status_msg",
    "dph_total",
    "start_date",
    "machine_id",
    "gpu_name",
    "num_gpus",
    "image_uuid",
)


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def offer_from_vast(d: Any) -> Offer | None:
    """Parse one ``search_offers`` row; anything malformed is ``None``, never an exception."""
    if not isinstance(d, dict):
        return None
    try:
        offer_id = int(d["id"])
        machine_id = int(d["machine_id"])
        gpu_name = d["gpu_name"]
        num_gpus = int(d.get("num_gpus", 1))
    except (KeyError, TypeError, ValueError):
        return None
    dph = _num(d.get("dph_total"))
    rel = _num(d.get("reliability", d.get("reliability2")))
    if not isinstance(gpu_name, str) or not gpu_name or dph is None or dph <= 0 or rel is None:
        return None
    cc = _num(d.get("compute_cap"))
    geo = d.get("geolocation")
    return Offer(
        offer_id=offer_id,
        machine_id=machine_id,
        gpu_name=gpu_name,
        num_gpus=num_gpus,
        dph_total=dph,
        reliability=rel,
        cpu_cores=_num(d.get("cpu_cores_effective", d.get("cpu_cores"))),
        compute_cap=int(cc) if cc is not None else None,
        cuda_max_good=_num(d.get("cuda_max_good")),
        disk_gb=_num(d.get("disk_space")),
        inet_down_cost_per_gb=_num(d.get("inet_down_cost")),
        geolocation=geo if isinstance(geo, str) else None,
        dlperf=_num(d.get("dlperf")),
        inet_up_cost_per_gb=_num(d.get("inet_up_cost")),
    )


def instance_from_vast(row: Mapping[str, Any]) -> Instance:
    """One listed rental (a row projected onto :data:`INSTANCE_FIELDS`) as an
    :class:`Instance`: its int id, its label, its billed price (:meth:`VastFleet.billed_dph`)
    its host (``machine_id``, ``None`` when unreadable) and its creation time (``start_date``,
    epoch seconds; ``None`` when unreadable). A row without a readable id or label raises
    :class:`ValueError`: such a rental cannot be named."""
    raw = row.get("id")
    if isinstance(raw, bool):
        raise ValueError("a listed rental has no readable id")
    try:
        iid = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError("a listed rental has no readable id") from None
    label = row.get("label")
    if not isinstance(label, str):
        raise ValueError(f"listed rental {iid} has no readable label")
    host: int | None
    try:
        mid = row.get("machine_id")
        host = int(mid) if mid is not None and not isinstance(mid, bool) else None
    except (TypeError, ValueError):
        host = None
    state = row.get("actual_status")
    return Instance(
        provider="vast", instance_id=iid, label=label, billed_dph=VastFleet.billed_dph(row),
        host_id=host, state=state if isinstance(state, str) else "", bills=True,
        raw=dict(row), created_at=created_time(row.get("start_date"), "epoch"),
    )


def is_fleet_label(label: str) -> bool:
    """Has ``label`` the shape every fleet rental's label has -- ``<cluster name>-mNN`` of
    some run of some project (:func:`fleet_label`)? Shape only: it proves no ownership."""
    head, sep, index = label.rpartition("-m")
    return (bool(sep) and re.fullmatch(r"[0-9]{2,}", index) is not None
            and head == head.strip().lower() and parse_cluster_name(head) is not None)


def fleet_label(run_id: str, index: int, *, project: str | None = None) -> str:
    """``<cluster name>-mNN`` — the label every rental of a run carries."""
    return f"{cluster_name_for(run_id, project=project)}-m{index:02d}"


def run_label_re(run_id: str, project: str | None) -> re.Pattern[str]:
    """Anchored full-label pattern for one run's rentals (and nothing else on the account)."""
    return re.compile(rf"^{re.escape(cluster_name_for(run_id, project=project))}-m\d{{2,}}\Z")


def _norm_gpu(name: str) -> str:
    return re.sub(r"[\s_]+", "_", name.strip().lower())


def vast_gpu_name(name: str) -> str:
    """A GPU model as Vast's ``gpu_name`` spells it: ``RTX_4090``, ``RTX_4090:1`` and the
    sky-catalog ``RTX4090`` all become ``RTX 4090`` (underscores are spaces, a ``:count`` is
    dropped, and an ``RTX``/``GTX`` prefix is split from its number)."""
    base = name.split(":", 1)[0].strip()
    base = re.sub(r"[\s_]+", " ", base)
    return re.sub(r"^([RG]TX)(\d)", r"\1 \2", base, flags=re.IGNORECASE)


def _offer_refusal(status: int | None) -> bool:
    """Vast refused *this offer*: an HTTP 4xx other than 429 -- the run never rents it again. A
    rate limit created nothing too but says nothing about the offer, and a refusal with no
    status (an error reply) is not taken as one either: fail open, the worst case is one more
    try at the next search."""
    return status is not None and 400 <= status < 500 and status != 429


def _http_status(e: BaseException) -> int | None:
    status = getattr(getattr(e, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _safe_text(text: object) -> str:
    return _URL_QUERY.sub(r"\1?<query-redacted>", redact(str(text)))[:500]


class CallSpacing:
    """When the last Vast call ended, and the lock that orders calls by it: the politeness
    clock. Each :class:`VastFleet` has its own unless it is given one; clients built one after
    another in one process share one (``lab.backends.fleet`` builds a client per cleanup
    round, and ``lab wait a b c`` over three dead loops sent each run's listing right after the
    last run's re-list -- final review)."""

    def __init__(self) -> None:
        self.last: float | None = None
        self.lock = threading.Lock()


class VastFleet:
    """The Vast provider (:class:`~lab.fleet.providers.base.Provider`): today's direct Vast
    client behind the provider-neutral interface, unchanged in what it sends."""

    name = "vast"
    traits = VAST_TRAITS

    def __init__(
        self,
        client: Any | None = None,
        *,
        min_interval_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        spacing: CallSpacing | None = None,
    ) -> None:
        self._client = client
        self._min_interval_s = min_interval_s
        self._clock = clock
        self._sleep = sleep
        self._spacing = spacing if spacing is not None else CallSpacing()
        #: What the last :meth:`search` did, one line per query and why it stopped (the loop
        #: logs it).
        self.last_search: list[str] = []

    def _get_client(self) -> Any:
        if self._client is None:
            from lab.backends import skypilot

            self._client = skypilot._get_vast_client()
        return self._client

    def _next_call_at(self) -> float:
        """When the next SDK call could start (now, or after the politeness spacing)."""
        now = self._clock()
        last = self._spacing.last
        return now if last is None else max(now, last + self._min_interval_s)

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        client = self._get_client()
        with self._spacing.lock:  # one call at a time on a shared clock, each spaced
            last = self._spacing.last
            if last is not None:
                wait = last + self._min_interval_s - self._clock()
                if wait > 0:
                    self._sleep(wait)
            try:
                return getattr(client, method)(*args, **kwargs)
            finally:
                self._spacing.last = self._clock()

    # -- search -------------------------------------------------------------------------------
    def search(
        self,
        *,
        gpu_names: list[str] | None,
        disk_gb: int,
        min_reliability: float = 0.95,
        max_inet_up_cost_per_gb: float = MAX_INET_COST_PER_GB,
        max_inet_down_cost_per_gb: float = MAX_INET_COST_PER_GB,
        limit: int = 300,
        dead: DeadHostMemo | None = None,
        min_cuda: float | None = None,
        price_bands: int = 1,
        max_s: float | None = None,
    ) -> list[Offer]:
        """Rentable single-node offers, cheapest first. Filters are applied locally as well as in
        the query, so a feed that ignores part of the query cannot widen the result. Bandwidth
        ($/GB up and down) is capped by default: it is billed outside ``dph_total``, and so
        outside the fleet's ``spent_usd``. An offer that does not state a price passes.

        ``price_bands`` > 1 (optimise mode) reaches past the ``limit`` cheapest rows, which can
        be two or three popular cheap models: each further query asks for the ``limit`` cheapest
        rows at or above a price floor -- the dearest row seen so far, or twice the last floor
        (the cheapest row's price, for the first) when that is higher -- so the floors at least
        double and the whole price range is reached in a few queries. It stops at a query that
        returns fewer than ``limit`` rows (everything above its floor was in it), one that adds
        no new offer (a feed that ignores the floor), one that fails (offers are advisory, unlike
        a listing of our rentals: what was seen is kept; the first query failing still raises),
        after ``price_bands`` queries, or when the next query could not start within ``max_s``
        of the first (by this client's clock, politeness spacing included). ``last_search``
        records each query's floor, rows, distinct models and price range (and how many rows
        came back below the floor, if any: Vast is trusted to honour it, and this is the
        evidence), why the search stopped, and how many offers of how many models passed the
        filters."""
        parts = [
            "num_gpus=1",
            f"reliability>={min_reliability}",
            "rentable=true",
            "rented=false",
            f"disk_space>={disk_gb}",
            f"inet_up_cost<={max_inet_up_cost_per_gb}",
            f"inet_down_cost<={max_inet_down_cost_per_gb}",
        ]
        if min_cuda is not None:
            parts.append(f"cuda_vers>={min_cuda}")
        if gpu_names:
            parts.append("gpu_name in [" + ",".join(n.strip().replace(" ", "_") for n in gpu_names) + "]")
        rows: dict[int, Any] = {}
        floor: float | None = None
        log: list[str] = []
        self.last_search = log
        started = self._clock()
        bands = max(1, price_bands)
        why = "one band asked for" if bands == 1 else f"all {bands} bands asked for were used"
        for k in range(1, bands + 1):
            if k > 1 and max_s is not None and self._next_call_at() - started >= max_s:
                why = f"the {max_s:g} s wall-time cap"
                break
            floor_txt = f"{math.floor(floor * 1e4) / 1e4:.4f}" if floor else None
            band = [f"dph_total>={floor_txt}"] if floor_txt else []
            try:
                raw = self._call(
                    "search_offers", query=" ".join(parts + band), order="dph_total",
                    limit=limit, storage=disk_gb,
                )
            except Exception as e:
                if not band:
                    raise  # the first query: the search failed, as it always did
                # offers are advisory: a later band failing keeps what was seen
                why = f"band {k} failed ({_safe_text(e)[:120]}); keeping what was seen"
                break
            page = raw if isinstance(raw, list) else []
            prices: list[float] = []
            models: set[str] = set()
            new = 0
            for row in page:
                o = offer_from_vast(row)
                if o is None:
                    continue
                prices.append(o.dph_total)
                models.add(o.gpu_name)
                if o.offer_id not in rows:
                    rows[int(o.offer_id)] = row
                    new += 1
            where = f">= ${floor_txt}/h" if floor_txt else "cheapest"
            line = f"band {k} ({where}): {len(page)} rows, {len(models)} models"
            if prices:
                line += f", ${min(prices):.4f}-${max(prices):.4f}/h"
            if floor_txt:
                # Vast is asked for rows at or above the floor; say so if it served cheaper ones
                below = sum(1 for p in prices if p < float(floor_txt))
                if below:
                    line += f", {below} below its floor"
            log.append(line)
            if len(page) < limit:
                why = (f"a short page ({len(page)} < {limit} rows) held everything above its "
                       "floor")
                break
            if not new or not prices:
                why = "a band added no new offer (a feed ignoring the floor, or unparsed rows)"
                break
            floor = max(max(prices), 2.0 * (floor if floor is not None else min(prices)))
        log.append(f"stopped: {why}")
        struck = dead.dead_keys("vast", kind="machine") if dead is not None else set()
        wanted = {_norm_gpu(n) for n in gpu_names} if gpu_names else None
        out: list[Offer] = []
        for row in rows.values():
            o = offer_from_vast(row)
            if o is None or o.num_gpus != 1 or o.reliability < min_reliability:
                continue
            if wanted is not None and _norm_gpu(o.gpu_name) not in wanted:
                continue
            if o.disk_gb is not None and o.disk_gb < disk_gb:
                continue
            down, up = o.inet_down_cost_per_gb, o.inet_up_cost_per_gb
            if down is not None and down > max_inet_down_cost_per_gb:
                continue
            if up is not None and up > max_inet_up_cost_per_gb:
                continue
            if min_cuda is not None and (o.cuda_max_good is None or o.cuda_max_good < min_cuda):
                continue
            if o.machine_id is not None and machine_key("vast", o.machine_id) in struck:
                continue
            out.append(o)
        out.sort(key=lambda o: o.dph_total)
        log.append(f"kept {len(out)} offers of {len({o.gpu_name for o in out})} models after "
                   "the filters")
        return out

    # -- rent / destroy -----------------------------------------------------------------------
    def rent(
        self, offer: Offer, *, label: str, image: str, disk_gb: int, boot: BootPayload
    ) -> RentResult:
        """Create a rental of ``offer`` running ``boot.script`` as its onstart. Its ``env`` is
        always empty: it is visible to the whole account, so nothing secret may go there."""
        try:
            resp = self._call(
                "create_instance",
                id=offer.offer_id,
                image=image,
                disk=disk_gb,
                label=label,
                onstart_cmd=boot.script,
                env={},
                runtype="ssh",
                cancel_unavail=True,
            )
        except Exception as e:  # noqa: BLE001 — any SDK/HTTP failure is a failed rent
            # Only an HTTP 4xx is Vast's own answer that it created nothing (the loop's client
            # sends each request once, so it answers *our* request). A timeout, a dropped
            # connection or a 5xx may have created a rental whose reply was lost.
            status = _http_status(e)
            return RentResult(None, _safe_text(e), refused=status is not None and status < 500,
                              status=status, refuse_offer=_offer_refusal(status))
        if not isinstance(resp, dict):
            return RentResult(None, "create_instance returned an unreadable response")
        if resp.get("success") is not True:
            # Only the error fields: the whole dict may carry instance_api_key.
            detail = resp.get("msg") or resp.get("error") or "create_instance did not succeed"
            return RentResult(None, _safe_text(detail), refused=resp.get("success") is False)
        try:
            return RentResult(int(resp["new_contract"]), None)
        except (KeyError, TypeError, ValueError):
            return RentResult(None, "create_instance succeeded but returned no instance id")

    def destroy(self, instance_id: Id) -> Literal["confirmed", "failed", "unknown"]:
        """Destroy-call verdict. ``confirmed`` means the call said so (or the instance was already
        gone); the caller still re-checks the listing before trusting it. An id that is not
        Vast's (not an int) is never sent: ``unknown``."""
        if not isinstance(instance_id, int) or isinstance(instance_id, bool):
            return "unknown"
        try:
            resp = self._call("destroy_instance", id=instance_id)
        except Exception as e:  # noqa: BLE001
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status == 404 or "no_such_instance" in str(e):
                return "confirmed"
            return "unknown"
        if isinstance(resp, dict):
            if resp.get("success") is True:
                return "confirmed"
            if resp.get("error") == "no_such_instance":
                return "confirmed"
            return "failed"
        return "unknown"

    # -- listing ------------------------------------------------------------------------------
    def _all_instances(self) -> list[dict[str, Any]]:
        """Every rental on the account, or :class:`VastListingError` — never part of them.

        The v1 listing pages with ``after_token`` (the parameter vastai-sdk's own CLI sends; an
        unknown one is ignored and page one is served again, which the repeated-token check
        turns into an error rather than a silently short listing)."""
        client = self._get_client()
        rows: list[Any] = []
        if hasattr(client, "show_instances_v1"):
            token: str | None = None
            seen: set[str] = set()
            for _ in range(_MAX_PAGES):
                params: dict[str, Any] = {
                    "order_by": json.dumps([{"col": "id", "dir": "asc"}]),
                    "limit": _PAGE_LIMIT,
                }
                if token:
                    params["after_token"] = token
                page = self._call("show_instances_v1", params)
                if isinstance(page, dict):
                    chunk, nxt = page.get("instances"), page.get("next_token")
                elif isinstance(page, list):
                    chunk, nxt = page, None
                else:
                    raise VastListingError(
                        f"the instance listing returned a {type(page).__name__}, not a page"
                    )
                if not isinstance(chunk, list):
                    raise VastListingError("an instance listing page carries no list of rows")
                rows.extend(chunk)
                if not nxt:
                    break
                if str(nxt) in seen:
                    raise VastListingError(
                        "the instance listing repeated a page token: it cannot be read whole"
                    )
                seen.add(str(nxt))
                token = str(nxt)
            else:
                raise VastListingError(
                    f"the instance listing did not end within {_MAX_PAGES} pages"
                )
        else:
            page = self._call("show_instances")
            if not isinstance(page, list):
                raise VastListingError(
                    f"the instance listing returned a {type(page).__name__}, not a list"
                )
            rows = list(page)
        if not all(isinstance(r, dict) for r in rows):
            raise VastListingError("a listed instance is not a readable row")
        return rows

    def _matching(self, keep: Callable[[str], bool]) -> list[Instance]:
        """Every rental whose label ``keep`` accepts, projected onto :data:`INSTANCE_FIELDS`
        (``raw``). Raises :class:`VastListingError` when the account cannot be listed whole --
        or a kept rental cannot be named (no readable id)."""
        out: list[Instance] = []
        for r in self._all_instances():
            label = r.get("label")
            if isinstance(label, str) and keep(label):
                try:
                    out.append(instance_from_vast({k: r[k] for k in INSTANCE_FIELDS if k in r}))
                except ValueError as e:
                    raise VastListingError(str(e)) from None
        return out

    def instances_for_run(self, run_id: str, project: str) -> list[Instance]:
        """This run's rentals (the anchored label match). Raises when the account cannot be
        listed whole."""
        pat = run_label_re(run_id, project)
        return self._matching(lambda label: pat.fullmatch(label) is not None)

    def fleet_instances(self) -> list[Instance]:
        """Every rental whose label has a fleet label's shape, of any run of any project (for
        the watcher and ``reconcile``, which prove ownership themselves). Raises when the
        account cannot be listed whole."""
        return self._matching(is_fleet_label)

    def renew(self, instance_id: Id, until: datetime) -> bool:
        """Vast has no lease (``traits.lease_s`` is ``None``): nothing to renew."""
        return True

    @staticmethod
    def billed_dph(instance: Mapping[str, Any]) -> float | None:
        v = _num(instance.get("dph_total"))
        return v if v is not None and v >= 0 else None
