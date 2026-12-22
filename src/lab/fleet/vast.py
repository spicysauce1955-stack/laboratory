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
* **Politeness:** at least ``min_interval_s`` (monotonic) between any two SDK calls -- and,
  for a client given a :class:`PaceFile` (the loop's, the backend's cleanup rounds' and so the
  fleet watcher's, all on :func:`vast_pace_path`), between any two calls of any process on this
  machine that paces through the same file: several fleet loops share one Vast account.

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

import contextlib
import dataclasses
import json
import math
import os
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime
from pathlib import Path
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
#: Interruptible (bid) rentals (``FleetSpec.vast_interruptible``): the bid is the offer's
#: current minimum bid (``min_bid``) times this, so a renter bidding exactly the minimum does
#: not outbid us. An on-demand renter outbids any bid, so a larger margin buys little.
BID_MARGIN = 1.10
#: ... and an interruptible offer is taken only when what it bills (bid + storage) is at most
#: this fraction of the on-demand reference -- the same machine's on-demand ``dph_total``,
#: else the model's cheapest on-demand offer in the same search. A preemption costs a boot
#: (60-210 s typical, up to ~800 s measured) and the lost part of a task, so a bid that saves
#: little is not worth it; and with no on-demand reference at all it is never taken. Measured
#: 2026-12-21 (scripts/vast_supply_filters.py): min_bid is 0.45-0.87 of on-demand by model.
MAX_BID_FRACTION = 0.85
#: ``Offer.tier`` of an interruptible offer.
INTERRUPTIBLE = "interruptible"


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


def _verified(d: Mapping[str, Any]) -> bool | None:
    """Vast's ``verification`` (``verified``/``unverified``/``deverified``, what offer rows carry,
    read live 2026-12-21), else a ``verified`` bool; ``None`` when neither is readable."""
    v = d.get("verification")
    if isinstance(v, str) and v.strip():
        return v.strip().lower() == "verified"
    b = d.get("verified")
    return b if isinstance(b, bool) else None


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
        inet_down_mbps=_num(d.get("inet_down")),
        inet_up_mbps=_num(d.get("inet_up")),
        disk_bw_mbps=_num(d.get("disk_bw")),
        verified=_verified(d),
    )


def interruptible_offer(d: Any, ondemand_ref: float | None) -> Offer | None:
    """One row of an interruptible (``type="bid"``) search as an offer to bid on, or ``None``
    when it is not worth it. The bid is ``min_bid x`` :data:`BID_MARGIN` (rounded up to
    $0.0001, at least Vast's $0.001); the offer's ``dph_total`` is that bid plus the row's
    storage (its ``dph_total`` less its ``dph_base``/``min_bid``), which is what Vast bills
    while it runs. Taken only when that is at most :data:`MAX_BID_FRACTION` of
    ``ondemand_ref`` (so the bid is always under the on-demand price); never without one, and
    never for an unparseable row or one with no positive ``min_bid``."""
    o = offer_from_vast(d)
    if o is None or ondemand_ref is None or ondemand_ref <= 0:
        return None
    min_bid = _num(d.get("min_bid"))
    if min_bid is None or min_bid <= 0:
        return None
    base = _num(d.get("dph_base"))
    storage_h = max(0.0, o.dph_total - (base if base is not None and base > 0 else min_bid))
    bid = max(0.001, math.ceil(round(min_bid * BID_MARGIN * 1e4, 6)) / 1e4)
    total = bid + storage_h
    if total > MAX_BID_FRACTION * ondemand_ref:
        return None
    return dataclasses.replace(o, dph_total=total, tier=INTERRUPTIBLE, bid_dph=bid,
                               ondemand_dph=ondemand_ref)


def _halted(row: Mapping[str, Any]) -> str | None:
    """Why a listed rental reads as stopped by Vast (``cur_state`` stopped: its contract is
    stopped), from its own fields; ``None`` when it does not. ``actual_status`` exited on a
    contract still running is the container crashing, not a preemption: the normal path
    (strike, dead-host memo, the attempt counted) handles it (review M-1). The reason carries
    ``intended_status``: ``running`` there with ``cur_state`` stopped is Vast stopping it
    (outbid), ``stopped`` is a stop someone sent. A running bid rental reads ``cur_state``
    running (seen live 2026-12-21), so this is not its normal state."""
    actual, cur = row.get("actual_status"), row.get("cur_state")
    if cur == "stopped":
        msg = row.get("status_msg")
        why = (f"actual_status={actual}, cur_state={cur}, "
               f"intended_status={row.get('intended_status')}")
        return why + (f", status_msg={_safe_text(msg)[:80]!r}" if isinstance(msg, str) else "")
    return None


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
        halted=_halted(row),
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


def offer_query_parts(
    *,
    gpu_names: list[str] | None,
    disk_gb: int,
    min_reliability: float = 0.95,
    max_inet_up_cost_per_gb: float = MAX_INET_COST_PER_GB,
    max_inet_down_cost_per_gb: float = MAX_INET_COST_PER_GB,
    min_cuda: float | None = None,
    verified: bool = True,
) -> list[str]:
    """The filters of :meth:`VastFleet.search`'s query, one term each (joined with spaces).
    The SDK adds ``verified=true external=false rentable=true`` itself unless a term names
    them; ``verified=False`` names ``verified=any`` (``--vast-unverified``: unverified hosts
    too, +62 % single-GPU offers on our models, 2026-12-21).
    ``scripts/vast_supply_filters.py`` drops terms from this list to measure what each one
    costs in supply."""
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
    if not verified:
        parts.append("verified=any")
    if gpu_names:
        parts.append("gpu_name in [" + ",".join(n.strip().replace(" ", "_") for n in gpu_names) + "]")
    return parts


class CallSpacing:
    """When the last Vast call ended, and the lock that orders calls by it: the politeness
    clock. Each :class:`VastFleet` has its own unless it is given one; clients built one after
    another in one process share one (``lab.backends.fleet`` builds a client per cleanup
    round, and ``lab wait a b c`` over three dead loops sent each run's listing right after the
    last run's re-list -- final review)."""

    def __init__(self) -> None:
        self.last: float | None = None
        self.lock = threading.Lock()


#: The file every fleet loop on this machine paces its Vast calls through (:class:`PaceFile`),
#: when set; else ``~/.lab/fleet/vast_pace.lock``. Blank is unset.
VAST_PACE_ENV = "LAB_FLEET_VAST_PACE_FILE"
#: The longest a Vast call waits for another process's turn before it goes without one (and
#: says so). A turn of the loop's is the spacing plus one call, bounded at 60 s
#: (``lab.fleet.loop.VAST_CALL_BOUND_S``), so only a holder that is stuck -- a stopped process --
#: is ever passed: pacing is politeness, never a reason to hold up a destroy for good.
PACE_LOCK_WAIT_S = 120.0
#: How often a call waiting for its turn tries the lock again.
_PACE_RETRY_S = 0.02


def vast_pace_path() -> Path:
    """The machine-wide pace file: ``$LAB_FLEET_VAST_PACE_FILE``, else
    ``~/.lab/fleet/vast_pace.lock``."""
    raw = (os.environ.get(VAST_PACE_ENV) or "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".lab" / "fleet" / "vast_pace.lock"


class PaceFile:
    """Vast's politeness spacing across processes, through one file (D=64 programme, Task 4).

    :class:`CallSpacing` spaces the calls of one process; several fleet loops side by side
    each kept their own 2 s and together called Vast as often as they liked. A **turn** here
    is: an exclusive ``fcntl.flock`` on the file (waiting while another process has its turn,
    at most ``lock_wait_s``), the last call's end time read from it, a wait until
    ``min_interval_s`` after that, the call, and the call's end written back before the lock is
    released. So this machine sends Vast one call at a time, each starting at least
    ``min_interval_s`` after the previous one *ended* -- the rule each process kept alone, now
    machine-wide, and the cost is the same: the calls of K loops share one rate. Times are the
    wall clock (``time.time``), which every process reads alike; a last time ahead of it (the
    clock stepped back) costs one ``min_interval_s`` at most.

    It never fails a call. A file that cannot be opened, locked, read or written, or a turn not
    had within ``lock_wait_s``, leaves that call paced in-process only; ``log`` is told once per
    kind of failure, and once when the file works again."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        lock_wait_s: float = PACE_LOCK_WAIT_S,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.path = Path(path)
        self._clock = clock
        self._sleep = sleep
        #: The longest a call waits for another process's turn (then goes without one).
        self.lock_wait_s = lock_wait_s
        self._log = log
        self._failing: str | None = None  # the failure last said, until the file works again

    @contextlib.contextmanager
    def turn(self, min_interval_s: float) -> Iterator[None]:
        """This process's turn at Vast: entered once the call may start, left once it ended
        (the end time is written on the way out, the call's exception or not)."""
        fd = self._acquire()
        try:
            if fd is not None:
                last = self._read(fd)
                if last is not None:
                    wait = min(last + min_interval_s - self._clock(), min_interval_s)
                    if wait > 0:
                        self._sleep(wait)
            yield
        finally:
            if fd is not None:
                try:
                    # the new time over the old one, then the rest cut: a write that fails
                    # leaves the old time there (fixed width, so it always covers it), never an
                    # empty file that would let the next call go at once
                    data = f"{self._clock():020.6f}\n".encode()
                    os.pwrite(fd, data, 0)
                    os.ftruncate(fd, len(data))
                    self._ok()
                except OSError as e:
                    self._fail(f"{self.path} cannot be written ({type(e).__name__})")
                finally:
                    os.close(fd)  # releases the lock

    def delay_s(self, min_interval_s: float) -> float:
        """How long a call starting now would wait after the last one written (0 to
        ``min_interval_s``; 0 when the file cannot be read). A glance without the lock, for
        budgets: a turn in progress is not in it."""
        try:
            with self.path.open("rb") as f:
                last = _pace_time(f.read(64))
        except OSError:
            return 0.0
        if last is None:
            return 0.0
        return max(0.0, min(last + min_interval_s - self._clock(), min_interval_s))

    def _acquire(self) -> int | None:
        """The pace file, open and exclusively locked; ``None`` (said once) when it cannot be."""
        try:
            import fcntl
        except ImportError:  # not a POSIX system: in-process spacing only
            self._fail("there is no fcntl on this platform")
            return None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as e:
            self._fail(f"{self.path} cannot be opened ({type(e).__name__})")
            return None
        deadline = time.monotonic() + self.lock_wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    self._fail(f"another process held {self.path} for over "
                               f"{self.lock_wait_s:g} s")
                    return None
                time.sleep(_PACE_RETRY_S)
            except OSError as e:
                os.close(fd)
                self._fail(f"{self.path} cannot be locked ({type(e).__name__})")
                return None

    @staticmethod
    def _read(fd: int) -> float | None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            return _pace_time(os.read(fd, 64))
        except OSError:
            return None

    def _fail(self, why: str) -> None:
        if why != self._failing:
            self._failing = why
            if self._log is not None:
                self._log(f"Vast calls are spaced in this process only for now: {why}")

    def _ok(self) -> None:
        if self._failing is not None:
            self._failing = None
            if self._log is not None:
                self._log(f"Vast calls are spaced across processes again ({self.path})")


def _pace_time(data: bytes) -> float | None:
    """A pace file's last-call time, or ``None`` (empty, not a number, not finite)."""
    try:
        t = float(data.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return None
    return t if math.isfinite(t) else None


def all_instance_rows(call: Callable[..., Any], *, v1: bool) -> list[dict[str, Any]]:
    """Every rental on the account, or :class:`VastListingError` — never part of them.
    ``call(name, *args)`` makes one SDK call; ``v1``: the client has ``show_instances_v1``.

    The v1 listing pages with ``after_token`` (the parameter vastai-sdk's own CLI sends; an
    unknown one is ignored and page one is served again, which the repeated-token check turns
    into an error rather than a silently short listing). It returns the rows as they are: the
    SDK's ``show_instances`` computes ``time.time() - start_date`` for each row and so raises
    on any stopped rental (an outbid bid's ``start_date`` is null), which is why every listing
    of the account -- the loop's, reconcile's, SkyPilot teardown's -- goes through here. Only a
    client without ``show_instances_v1`` (an old SDK) falls back to it."""
    rows: list[Any] = []
    if v1:
        token: str | None = None
        seen: set[str] = set()
        for _ in range(_MAX_PAGES):
            params: dict[str, Any] = {
                "order_by": json.dumps([{"col": "id", "dir": "asc"}]),
                "limit": _PAGE_LIMIT,
            }
            if token:
                params["after_token"] = token
            page = call("show_instances_v1", params)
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
        page = call("show_instances")
        if not isinstance(page, list):
            raise VastListingError(
                f"the instance listing returned a {type(page).__name__}, not a list"
            )
        rows = list(page)
    if not all(isinstance(r, dict) for r in rows):
        raise VastListingError("a listed instance is not a readable row")
    return rows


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
        interruptible: bool = False,
        unverified: bool = False,
        pace: PaceFile | None = None,
    ) -> None:
        self._client = client
        #: The machine-wide spacing (:class:`PaceFile`; the loop's client has one), on top of
        #: this process's; ``None``: this process's alone.
        self.pace = pace
        #: Unverified hosts too (``FleetSpec.vast_unverified``): ``verified=any`` in every query.
        self.unverified = unverified
        #: Search the interruptible (bid) pool too, and bid where it saves enough
        #: (``FleetSpec.vast_interruptible``; :func:`interruptible_offer`).
        self.interruptible = interruptible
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
        """When the next SDK call could start (now, or after the politeness spacing: this
        process's, and the pace file's last call as it reads now)."""
        now = self._clock()
        last = self._spacing.last
        at = now if last is None else max(now, last + self._min_interval_s)
        if self.pace is not None:
            at = max(at, now + self.pace.delay_s(self._min_interval_s))
        return at

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        client = self._get_client()
        with self._spacing.lock:  # one call at a time on a shared clock, each spaced
            last = self._spacing.last
            if last is not None:
                wait = last + self._min_interval_s - self._clock()
                if wait > 0:
                    self._sleep(wait)
            # and one at a time on this machine, spaced the same (PaceFile)
            turn = (self.pace.turn(self._min_interval_s) if self.pace is not None
                    else contextlib.nullcontext())
            with turn:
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
        parts = offer_query_parts(
            gpu_names=gpu_names, disk_gb=disk_gb, min_reliability=min_reliability,
            max_inet_up_cost_per_gb=max_inet_up_cost_per_gb,
            max_inet_down_cost_per_gb=max_inet_down_cost_per_gb, min_cuda=min_cuda,
            verified=not self.unverified,
        )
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

        def passes(o: Offer | None) -> bool:
            if o is None or o.num_gpus != 1 or o.reliability < min_reliability:
                return False
            if wanted is not None and _norm_gpu(o.gpu_name) not in wanted:
                return False
            if o.disk_gb is not None and o.disk_gb < disk_gb:
                return False
            down, up = o.inet_down_cost_per_gb, o.inet_up_cost_per_gb
            if down is not None and down > max_inet_down_cost_per_gb:
                return False
            if up is not None and up > max_inet_up_cost_per_gb:
                return False
            if min_cuda is not None and (o.cuda_max_good is None or o.cuda_max_good < min_cuda):
                return False
            return not (o.machine_id is not None
                        and machine_key("vast", o.machine_id) in struck)

        out: list[Offer] = []
        for row in rows.values():
            o = offer_from_vast(row)
            if o is not None and passes(o):
                out.append(o)
        out.sort(key=lambda o: o.dph_total)
        log.append(f"kept {len(out)} offers of {len({o.gpu_name for o in out})} models after "
                   "the filters")
        if self.interruptible:
            out = self._with_bids(out, query=" ".join(parts), limit=limit, disk_gb=disk_gb,
                                  passes=passes, log=log)
        return out

    def _with_bids(
        self, ondemand: list[Offer], *, query: str, limit: int, disk_gb: int,
        passes: Callable[[Offer | None], bool], log: list[str],
    ) -> list[Offer]:
        """``ondemand`` plus each machine's interruptible offer where :func:`interruptible_offer`
        takes it (the machine's on-demand offer stays too, after it: the fallback when the bid
        is refused), and machines offered only as interruptible. One more query, with the same
        filters, for ``type="bid"``. It is advisory: a failure keeps the on-demand offers as
        they are."""
        try:
            raw = self._call("search_offers", query=query, type="bid", order="dph_total",
                             limit=limit, storage=disk_gb)
        except Exception as e:  # noqa: BLE001 — the on-demand offers stand
            log.append(f"interruptible search failed ({_safe_text(e)[:120]}); on-demand "
                       "offers only")
            return ondemand
        own: dict[Id, float] = {}
        cheapest: dict[str, float] = {}
        for o in ondemand:
            if o.machine_id is not None:
                own[o.machine_id] = min(own.get(o.machine_id, o.dph_total), o.dph_total)
            g = _norm_gpu(o.gpu_name)
            cheapest[g] = min(cheapest.get(g, o.dph_total), o.dph_total)
        bids: dict[Id, Offer] = {}
        page = raw if isinstance(raw, list) else []
        for row in page:
            parsed = offer_from_vast(row)
            if parsed is None or parsed.machine_id is None or not passes(parsed):
                continue
            ref = own.get(parsed.machine_id, cheapest.get(_norm_gpu(parsed.gpu_name)))
            bid = interruptible_offer(row, ref)
            if bid is None or bid.machine_id is None:
                continue
            best = bids.get(bid.machine_id)
            if best is None or bid.dph_total < best.dph_total:
                bids[bid.machine_id] = bid
        # the machine's on-demand offer stays too, after its bid (cheaper by the rule above):
        # the fallback when the bid is refused at create (review M-2). Where Vast lists both
        # under one ask id, a refusal holds out both, as a refused ask always did.
        fallback = sum(1 for o in ondemand if o.machine_id in bids)
        out = sorted([*ondemand, *bids.values()], key=lambda o: o.dph_total)
        log.append(
            f"interruptible: {len(page)} rows, {len(bids)} taken (bid = min_bid x {BID_MARGIN:g},"
            f" billed <= {MAX_BID_FRACTION:g} x on-demand), {fallback} with the on-demand offer "
            f"kept as fallback, {len(bids) - fallback} machines offered only as interruptible")
        return out

    # -- rent / destroy -----------------------------------------------------------------------
    def rent(
        self, offer: Offer, *, label: str, image: str, disk_gb: int, boot: BootPayload
    ) -> RentResult:
        """Create a rental of ``offer`` running ``boot.script`` as its onstart. Its ``env`` is
        always empty: it is visible to the whole account, so nothing secret may go there. An
        interruptible offer (``bid_dph``) is created as a bid at that price; any other sends
        exactly what it always did."""
        kwargs: dict[str, Any] = dict(
            id=offer.offer_id,
            image=image,
            disk=disk_gb,
            label=label,
            onstart_cmd=boot.script,
            env={},
            runtype="ssh",
            # never a stopped instance at create: an outbid bid is an error, nothing rented
            cancel_unavail=True,
        )
        if offer.bid_dph is not None:
            kwargs["price"] = offer.bid_dph  # an interruptible rental at this bid ($/h)
        try:
            resp = self._call("create_instance", **kwargs)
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
        """Every rental on the account, or :class:`VastListingError` — never part of them
        (:func:`all_instance_rows`, through this client's spaced, bounded calls)."""
        client = self._get_client()
        return all_instance_rows(self._call, v1=hasattr(client, "show_instances_v1"))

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
