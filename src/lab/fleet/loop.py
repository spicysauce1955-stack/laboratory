"""The fleet loop: the detached laptop-side process that runs one fleet run to its end.

``python -m lab.fleet.loop <run_id>`` is spawned by :class:`lab.backends.fleet.FleetBackend`
(cwd = the repo, ``LAB_FLEET_HOME`` = the job store). It is the only thing that rents machines
and the only writer of the run's progress. Every tick (``spec.tick_s``) it:

1. reads the world — the run's own rentals on every provider its spec names
   (:meth:`~lab.fleet.providers.base.Provider.instances_for_run`, the anchored label match:
   never the account-wide listing, which holds other experiments' machines; a provider that
   cannot be listed whole makes the whole listing unreadable this tick), every machine's status
   and every running attempt's result (:class:`FleetStore`);
2. verifies uploaded results — every file against the record's sha256 and size, then the
   optional ``spec.verifier`` (``path/to/file.py:func(result_dir) -> bool``, stdlib-only, loaded
   from the repo) — inside a per-tick time bound, so a slow download never stalls a tick;
3. folds that in (:func:`~lab.fleet.decide.apply_observation`), asks
   :func:`~lab.fleet.decide.decide` with the cached offers and carries the actions out. In
   optimise mode ``decide`` is given each machine's in-task rate: the latest ``rate_cps`` a
   status carried for the attempt it is running now; and this workload's priors
   (:mod:`lab.fleet.priors`: per-model rates its earlier runs measured), read once before the
   first tick and logged in one line, which choose only which models are tried first;
4. writes every live machine's assignment (fresh ``loop_heartbeat_at``, current ``deadline_at``:
   the worker's dead-man and deadline hang on it), then persists ``fleet_state.json`` and
   ``fleet_decisions.jsonl`` (locally and in R2) and ``manifest.fleet`` (in optimise mode with
   ``projected_total_usd``), and moves each live machine's lease forward on a provider that
   has one (``traits.lease_s``; Vast has none). A rent or release records the figures the
   decision core used
   (``action.numbers``) with the loop's own beside them, its reason first, so the evaluation
   harness reads both. Only then are offers refreshed (at most every :data:`OFFER_REFRESH_S`,
   a failed search included: offers read as unreadable until the next is due), for the next
   tick -- provider by provider: one whose search fails leaves out only its own offers, and
   offers are unreadable only when every provider still rentable failed -- so a search -- in
   optimise mode up to :data:`OPTIMISE_PRICE_BANDS` price
   bands, 2 s apart, capped at :data:`OFFER_SEARCH_MAX_S` -- never stands between the tick's
   ``now`` and its destroys, nor between what workers were told and the saved state; only a
   tick with no live machine, which has nothing to delay, searches first (in step 3).

**R2 calls go several at once.** Every call a tick makes to the bucket is independent of the
others: the status and result reads of step 1, the assignment writes of step 4 and the two
mirror writes of the persist run up to :data:`R2_IO_WORKERS` at once (:meth:`FleetLoop._gather`),
as do the result poll's reads below. One after another they were most of a tick (measured live
at ~0.3-0.5 s a read and ~1.5 s a write: ~21 s of a 30 s tick at 8 machines). Everything they
return is folded in on the loop's own thread, in the order it always was; a hand-off tick's few
status reads and writes stay one after another, since each stops at the first failure, and so
does an Assign's own write in step 3, which is applied only once it is written.

**Hand-off ticks (ruling R38).** Between scheduled ticks the loop reads, every
:data:`RESULT_POLL_S`, the result JSON of each attempt in flight -- R2 only. When one has
landed it runs a *hand-off tick* at once (:meth:`FleetLoop._handoff_tick`), so the machine that
delivered it gets its next task within seconds instead of on the next tick (the first live run
measured 9-33 s, mean 21 s, between a result and the next assignment). A hand-off tick makes no
Vast call: it folds in what it read as a tick whose listing could not be read, so the decision
core ends no machine on absence and still enforces deadlines, and it decides with the offers
the last scheduled tick holds (so an idle slowest machine can still be released for an
upgrade) -- only while that tick's listing was readable and the cache at most
``OFFER_REFRESH_S + tick_s`` old, else with none, as that tick did; it carries out only
assignments, extends and releases, and leaves every Rent, Destroy and StopAll to the next
scheduled tick, which decides afresh from the listing. The poll also reads the status of
each machine still booting (rented, never seen ready), and one that reads ready is handed its
first task by a hand-off tick the same way: every machine of the live runs before this was
first seen ready on a scheduled tick (all 110 first assignments were made on one), so each
waited half a tick on average, up to a whole one, between its boot and its first task. At most one runs per
:data:`RESULT_POLL_S`; the poll stops reading and none starts once a scheduled tick is due or
after a failed poll read, and one that is running reads statuses and waits for checks only
until then. The poll and a hand-off tick's status reads go through a client with short limits
(:data:`POLL_R2_READ_TIMEOUT_S`); after a failed status read a hand-off tick decides and writes
nothing, and after a failed write it writes nothing more. The scheduled ticks keep their fixed
rate -- late, at most, by the rest of a hand-off tick that was under way when one fell due (a
short-limit read in flight, its decisions and the assignments they write; one write on a store
that began to hang after its reads can take the loop client's full bound). A hand-off tick is
not an observation for the loop-gap accounting: it leaves the state's ``observed_at`` as the
scheduled tick set it, and does not run at all when the loop has been away.

**The fleet watcher (design §7.6).** Every scheduled tick starts by writing the loop's
heartbeat, ``fleet/<run>/loop_heartbeat.json`` -- so before the run's first rent, and before
any rent of a tick -- which the fleet watcher (:mod:`lab.fleet.watch`, on its own droplet)
reads to tell a live loop from one silent for more than 15 min, whose billing machines it then
destroys. It then folds in the watcher's log, ``fleet/<run>/watcher_log.jsonl``: each
``confirmed`` line naming a live machine of this run is recorded as a destroy -- "destroyed by
the fleet watcher", outcome confirmed, so its first listing without it ends it -- once; a
``failed`` or ``unknown`` line is left to the loop's own checks, which see the machine listed or
not. Neither is ever a reason to stop: a heartbeat that cannot be written or a log that cannot
be read is logged and the tick goes on (the watcher then reads the assignments' heartbeat). A
run with no watcher log reads one object more a tick and decides exactly as before.

**Live runs (spec 3, ``spec.referee``).** Before the first tick the loop loads the referee
(``path/to/file.py:func`` from the repo, like the verifier), opens the run's live state
(:class:`lab.fleet.live.LiveRun`: the referee's initial call, or the files a previous loop left)
and publishes the current version to ``fleet/<run>/live/state.json`` -- so version 0 is in R2
before anything is rented; any failure refuses the run. A run's ``run`` assignments then carry
the state's pre-signed GET and the attempt's own outbox PUT. The *live passes*
(:meth:`FleetLoop._live_pass`) run on their own thread, every ``spec.live_poll_s`` on a fixed
timer, with their own R2 client and pool, whatever the main thread is doing (a scheduled tick's
reads, writes and offer search; a hand-off tick's checks): each reads the outboxes of the
attempts in flight -- R2 only, conditional on their ETags, several at once -- and gives the
referee every message it has not had, with those read from result archives
(``live_out.jsonl``, read in the result check before the verifier); a new ``public`` is
published at once. That thread owns the LiveRun while it runs; the main thread reads a snapshot
it publishes after each pass. The referee's ``done`` ends the run ``succeeded`` and a referee
fault (or a pass thread that dies, or passes failing for two minutes) ends it ``failed`` --
either wakes the main thread, whose next tick, started at once, destroys every machine without
waiting for the tasks they run; a run whose every task verified without ``done`` ends
``failed``. A loop restarted after ``done`` stops the run at its first tick. The live files are
mirrored to R2 on scheduled ticks only: the log as append-only chunks, ``referee.json`` when the
version moved (every five minutes at most) and at the end. A run without a referee does none of
this: its R2 calls, assignments, decisions and waits are those it always had (pinned by
``test_static_run_is_byte_identical``).

The decision core is pure and has the money rules; this module keeps the IO honest for it:

* **Time** is the loop's own: the wall clock read once at start, advanced by an elapsed clock
  (:func:`elapsed_clock`: ``CLOCK_BOOTTIME`` on Linux, so a laptop's sleep still counts). A wall
  clock that jumps afterwards cannot make every healthy box look past its deadline; the
  divergence is logged. Each tick uses one ``now`` for the observation, the decisions and the
  record of what was done.
* **Rentals are proved by label, and an unknown create is never forgotten.** A create whose
  outcome is unknown (timeout, an unreadable reply) is recorded with its slice committed and
  adopted when the label sweep finds it; only Vast's definite refusal records nothing. The state
  is written to disk *before* each create call. A listed instance of this run that no machine of
  the state holds is destroyed on sight.
* **Nothing secret leaves the laptop.** Machines get only pre-signed R2 URLs, signed for the
  machine's whole possible life (capped at ``spec.max_run_s``, which its deadline never passes,
  and R2's 7 days); ``create_instance(env=...)`` is empty (it is visible to the whole account);
  nothing from ``CONTAINER_*``/``LAB_FLEET_END_CMD`` is forwarded. Decision texts are scrubbed of
  URL query strings only — never passed through ``lab.redact``, which masks every ``*_key``
  field (``machine_key`` included).
* **Ending.** On ``StopAll`` (work done, budget, ``fleet_stop``, a run ended elsewhere, a
  signal, repeated tick errors) every machine is told to release and destroyed by id, and the
  run's own listing is re-read up to :data:`TEARDOWN_ROUNDS` times, :data:`TEARDOWN_SPACING_S`
  apart, destroying whatever is still listed. ``teardown_status`` is ``succeeded`` only on a
  readable empty listing (``failed`` on a definitive refusal, else ``unknown``) and lands in the
  same manifest write as the terminal status: ``succeeded`` iff every task verified, else
  ``failed`` (``cancelled`` for a stop request) with ``end_reason`` naming verified/total.
  After that write, in either mode, the run's measured per-model rates are recorded for the
  next run of its workload (:func:`lab.fleet.priors.record_run`; advisory, it changes nothing
  about how the run ended).

**Several providers (Vast, RunPod, Salad).** A run rents on every provider its spec names
(``spec.providers``; Vast alone by default). Ids keep their native type -- Vast's ints, the
others' provider-prefixed strings -- so they never collide; every call about a machine goes to
its own provider (``MachineRecord.provider``, ``Offer.provider``, ``Instance.provider``). A
provider that answers a rent with ``stop_provider`` (out of balance, an account cap) is rented
on no more in this run (``FleetState.stopped_providers``, so a restart keeps it); its machines
are still listed, worked and destroyed. R24 is judged per provider: one whose listing cannot be
read whole is left out of that tick -- its machines are no news (never gone), its offers are not
taken -- while the others' listings count and the run keeps renting there; the listing is
unreadable as a whole only when no provider could be listed. At the end, a provider that cannot
be listed keeps the teardown verdict from ``succeeded`` only if the run ever rented there. A
Vast-only run passes no traits to the decision core and decides exactly as it always did.

Imports neither ``vastai-sdk`` nor ``boto3`` at module scope.
"""

from __future__ import annotations

import functools
import hashlib
import importlib.util
import json
import math
import os
import re
import shlex
import shutil
import signal
import sys
import tarfile
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import FrameType
from typing import Any, Literal, TypeVar

from lab._util import atomic_write_text, process_start_time
from lab.backends.fleet import (
    CANCELLED,
    DECISIONS_FILE,
    HOME_ENV,
    SPEC_FILE,
    STATE_FILE,
    STOP_FILE,
    TASKS_DIR,
    TEARDOWN_CONFIRMED,
    BoundedClient,
    fleet_loop_alive,
    teardown_verdict,
)
from lab.fleet.boot import fetches, payload_for
from lab.fleet.coord import (
    HOST_JSON_MAX_BYTES,
    LIVE_OUTBOX_MAX_BYTES,
    WATCHER_HEARTBEAT_KEY,
    FleetStore,
)
from lab.fleet.decide import (
    GPU_MISMATCH_ENDS,
    LOOP_GAP_ALLOWANCE_TICKS,
    NEW_RENTAL_GRACE_S,
    UNLISTED_READS_TO_END,
    Action,
    Assign,
    Destroy,
    Extend,
    Observation,
    Release,
    Rent,
    Skip,
    StopAll,
    adopt_instance,
    apply_action,
    apply_observation,
    decide,
    gpu_mismatch,
    initial_state,
    projected_total,
)
from lab.fleet.live import (
    GOAL_PREFIX,
    LIVE_OUT_NAME,
    LiveRun,
    LiveStateError,
    Message,
    R2Clock,
    RefereeFault,
    parse_live_lines,
    parse_outbox,
    run_params,
)
from lab.fleet.model import (
    Assignment,
    Decision,
    FileDigest,
    FleetMode,
    FleetRuntime,
    FleetSpec,
    FleetState,
    FleetTask,
    LiveRuntime,
    MachinePhase,
    MachineRecord,
    MachineStatus,
    ResultRecord,
    TaskState,
    id_number,
)
from lab.fleet.onstart import worker_args
from lab.fleet.priors import Prior, load_priors, record_run
from lab.fleet.providers import ProviderSet, build_providers, provider_title
from lab.fleet.providers.base import (
    BootPayload,
    Id,
    Instance,
    Offer,
    ProviderTraits,
    RentResult,
    id_sort_key,
)
from lab.fleet.providers.salad import scope_refusal, watcher_covers
from lab.fleet.vast import PaceFile, VastFleet, fleet_label, vast_gpu_name, vast_pace_path
from lab.models import JobManifest, JobState
from lab.fleet import hostmemo
from lab.placement import DeadHostMemo, machine_key
from lab.redact import redact
from lab.storage import CondRead, ObjectTooLarge, R2Store
from lab.store import JobStore

#: Offer searches at most this often (Vast politeness, Global Constraints).
OFFER_REFRESH_S = 120.0
#: Between scheduled ticks, the result JSONs of the attempts in flight are read this often, and
#: a new one runs a hand-off tick (R38): at most one per this interval.
RESULT_POLL_S = 5.0
#: Optimise mode's offer search: at most this many queries (2 s apart), each the cheapest rows
#: above a price floor that at least doubles (``VastFleet.search``'s ``price_bands``), so the
#: hundreds of rows of a few cheap models cannot hide the dearer ones the spread spans to.
OPTIMISE_PRICE_BANDS = 8
#: No further price band is started once this much time has passed since a search's first
#: query (``VastFleet.search``'s ``max_s``): it bounds how long a refresh stretches its tick.
OFFER_SEARCH_MAX_S = 20.0
#: Destroy-and-re-list rounds after a stop, and the wait between them. Vast keeps listing a
#: deleted instance ~10-13 s (spike), so one round's re-list comes well after its destroys.
TEARDOWN_ROUNDS = 5
TEARDOWN_SPACING_S = 30.0
#: R2's limit on a pre-signed URL's life (SigV4: 7 days).
R2_URL_MAX_S = 604800
#: A machine's URLs outlive its capped life by this much (signing happens a little after the
#: rent's ``now``; the worker's last status PUTs come after its deadline).
URL_SLACK_S = 3600
#: How long a tick waits for result checks in flight, at most a fifth of the lease. A check
#: that takes longer keeps running in its own thread and is collected by a later tick.
VERIFY_BUDGET_MAX_S = 60.0
#: Result checks (download, extract, hash, verify) running at once.
MAX_CHECKS = 2
#: A result may stay undecided this long, from its first check (the download, extraction or
#: verifier still running, or failing here), before the run stops: a fault on this side that no
#: machine can fix -- re-running the task would only buy the same failure again.
UNDECIDED_MAX_S = 1800.0
#: R26: with work pending and no machine alive or committed, the run ends after this long --
#: an offer search that matches nothing must not wait forever.
NO_OFFER_TIMEOUT_S = 1800.0
#: R27: what a loop that refuses to start (nothing rented) leads its ``end_reason`` with -- the
#: backend's own never-started marker, which the evaluation harness reads as "measured nothing".
NEVER_STARTED_PREFIX = "fleet loop never started"
#: The loop's R2 client: every call bounded, so a slow bucket cannot stretch a tick past the
#: lease (2 retries = 3 attempts).
R2_CONNECT_TIMEOUT_S = 10
R2_READ_TIMEOUT_S = 30
R2_ATTEMPTS = 3
#: The R2 client of the result poll and of a hand-off tick's status reads (R38). Both are
#: opportunistic -- the scheduled tick reads every result and status anyway -- so a hung read
#: gives up fast (one attempt) rather than hold the loop past a scheduled tick by the loop
#: client's 3 x (10 + 30) s. Writes stay on the loop's client: they need a definite outcome.
POLL_R2_CONNECT_TIMEOUT_S = 3
POLL_R2_READ_TIMEOUT_S = 5
POLL_R2_ATTEMPTS = 1
#: R2 calls a tick makes at once: the scheduled tick's status and result reads and its
#: heartbeat rewrite of every assignment (an Assign's own write stays one at a time: it is
#: applied only once written), the result poll's reads, and a persist's two mirror writes. One after
#: another, they were most of a tick: measured live (Task 9, 8 machines) at ~0.3-0.5 s a read
#: and ~1.5 s an assignment PUT from the laptop, a scheduled tick took ~21 s of its 30 s (~30 s
#: with an offer search), which left hand-off ticks a few seconds of each interval, and would
#: have taken ~55 s at 20 machines. The R2 clients' connection pool is sized for these plus
#: the result checks (:data:`MAX_CHECKS`). :data:`IO_WORKERS_ENV` sets another number.
R2_IO_WORKERS = 8
#: How many R2 calls a live loop makes at once, when set (1 to :data:`IO_WORKERS_MAX`; blank
#: is unset, :data:`R2_IO_WORKERS`): the tick's reads and writes, the live pass pool and the
#: clients' connection pools. A fleet of 160+ machines needs more than 8: the scheduled tick
#: rewrites every assignment, 8 PUTs at a time at ~1.5 s each, which alone fills a 30 s tick
#: (D=64 programme §7.4; ``scripts/fleet_load_harness.py`` measures a setting).
IO_WORKERS_ENV = "LAB_FLEET_IO_WORKERS"
IO_WORKERS_MAX = 64
#: The most of a result archive's ``live_out.jsonl`` a check reads (a box wrote it, so never
#: trusted small; a worker's outbox of the same lines stays under the outbox's read limit).
LIVE_ARCHIVE_MAX_BYTES = LIVE_OUTBOX_MAX_BYTES
#: The live log's R2 mirror is chunk objects (``live/log/<n>.jsonl``) of a fixed range of its
#: lines: a chunk closes at this many lines, or before a line that would take it past this
#: many bytes (a single longer line is a chunk of its own). Only a chunk that gained lines is
#: written, so a scheduled tick sends what is new, not the whole log (review, fix round 1:
#: the whole log every tick was ~24 MB a tick by the end of a 10 h run).
LIVE_LOG_CHUNK_LINES = 10_000
LIVE_LOG_CHUNK_BYTES = 1 << 20
#: ``live/referee.json``'s R2 mirror (~1.8 MB late in a run): written on a scheduled tick when
#: the version moved and at least this long after its last write, and at the end.
LIVE_REFEREE_MIRROR_S = 300.0
#: Live passes failing this long in a row, and at least :data:`LIVE_PASS_ERRORS_MIN` times,
#: stop the run ``failed``: the live path is broken, and a run that cannot give the referee
#: its messages is paying for nothing it can use.
LIVE_PASS_FAILING_MAX_S = 120.0
LIVE_PASS_ERRORS_MIN = 3
#: Failing passes are logged on the first failure, then at most this often (one a pass was
#: ~1,800 lines an hour at 2 s).
LIVE_PASS_LOG_EVERY_S = 60.0
#: Outboxes of attempts out of flight a pass reads at most, beyond those in flight: each
#: attempt's last read after it leaves flight, and a restarted loop's one read of every
#: attempt in its state (spread over passes rather than one long first pass).
LIVE_LAST_READS_PER_PASS = 32
#: How long the end waits for the live pass thread to stop (after the teardown rounds, so a
#: hung referee call can never hold up a destroy).
LIVE_JOIN_S = 30.0
#: The manifest's ``end_reason`` cap (``_record_end``).
END_REASON_MAX = 300
#: A wall clock this far from the loop's own time is reported (each time it moves this much).
CLOCK_DIVERGENCE_S = 60.0
#: The most of the fleet watcher's log a tick reads (it is the watcher's, never trusted small).
WATCHER_LOG_MAX_BYTES = 4 << 20
#: What a decision says of a machine the fleet watcher destroyed (``lab.fleet.watch``).
WATCHER_DESTROYED = "was destroyed by the fleet watcher"
#: Consecutive failing ticks before the loop stops the run rather than keep paying for it.
MAX_TICK_ERRORS = 3
#: ``teardown_detail.via`` of the loop's own end. Deliberately unlike everything the backend's
#: dead-loop cleanup writes (``fleet destroy round …``, ``none…``) and its ``end_reason`` markers
#: (``fleet loop died``/``fleet loop never started``): the evaluation harness reads those as "the
#: loop died, the run measured nothing", so a healthy end must never carry one.
LOOP_TEARDOWN_VIA = "fleet loop teardown"
LOOP_NOTHING_RENTED_VIA = "fleet loop: nothing was rented"
LOOP_UNNAMED_VIA = "fleet loop: the run's rentals cannot be named (run `lab reconcile`)"
#: Vast client knobs for the loop: one attempt per request (a retried create could be answered
#: "offer gone" by the rental the first attempt made) and our own bound on every call.
VAST_CALL_TIMEOUT_S = 45.0
VAST_CALL_BOUND_S = 60.0

_TERMINAL = frozenset(
    {
        JobState.succeeded, JobState.failed, JobState.cancelled,
        JobState.timed_out, JobState.preempted,
    }
)
_URL_QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")
_CUDA_TAG = re.compile(r"cuda[-_:]?(\d+)\.(\d+)", re.IGNORECASE)

#: Names of the signals received (set by :func:`main`'s handlers, read every tick).
_SIGNALS: list[str] = []

_T = TypeVar("_T")
_R = TypeVar("_R")

# ------------------------------------------------------------------------------- small helpers


def elapsed_clock() -> float:
    """Seconds on a clock that never jumps and keeps counting while the laptop sleeps:
    ``CLOCK_BOOTTIME`` on Linux, ``CLOCK_MONOTONIC`` on macOS (whose ``time.monotonic`` stops in
    sleep), else ``time.monotonic``. A clock that stopped in sleep would under-count what the
    machines billed meanwhile."""
    boot = getattr(time, "CLOCK_BOOTTIME", None)
    if boot is not None:
        return time.clock_gettime(boot)
    if sys.platform == "darwin":
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    return time.monotonic()


def task_command(command: str) -> str:
    """The command a worker runs, without a leading ``uv run``: the worker already runs every
    task as ``uv run --frozen --no-default-groups --project <uv_project> <command>``, so a
    command given as ``uv run python x.py`` would be wrapped twice. Flags after ``uv run`` stay
    (they become the worker's ``uv run`` flags)."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return command
    if tokens[:2] == ["uv", "run"]:
        return shlex.join(tokens[2:])
    return command


def scrub(text: str) -> str:
    """``text`` with every URL's query string (a pre-signed signature) cut. Deliberately not
    ``lab.redact``, which would mask every ``*_key`` field (``machine_key`` included): this is
    for decisions and state. Log lines and error texts go through :func:`_err`/:func:`_log`."""
    return _URL_QUERY.sub(r"\1?<query-redacted>", text)


def _err(e: BaseException) -> str:
    """An exception as text that may be logged, recorded or shown: redacted and scrubbed.
    vastai-sdk sends ``api_key`` in the query string and requests quotes the URL without its
    scheme (``/api/v1/instances/?limit=25&api_key=…``), which :func:`scrub` alone misses."""
    return scrub(redact(f"{type(e).__name__}: {e}"))[:500]


def _dur(seconds: float) -> str:
    """``1800`` → ``30m``, ``5400`` → ``1h30m``, ``45`` → ``45s``."""
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    h, m = divmod(s // 60, 60)
    return f"{h}h{m}m" if h and m else (f"{h}h" if h else f"{m}m")


def _id_numbers(name: str, iid: Id | None) -> dict[str, float]:
    """An id as a decision record's ``numbers`` carry it (floats only): an int id (Vast's) as
    itself, no id as ``0.0`` (as the Vast log always had it); a provider-prefixed str id is left
    out -- the record's target and reason name it, and ``float`` would raise on it."""
    if iid is None:
        return {name: 0.0}
    n = id_number(iid)
    return {} if n is None else {name: n}


def _destroy_numbers(m: MachineRecord, action: Destroy) -> dict[str, float]:
    """A Destroy record's ``numbers``. ``dead_launch``: the structured fact the evaluation counts
    dead launches by -- a strike on a box never ready (a wrong answer or a silent worker came
    from a box that was) -- never the reason's text, which may quote anything (Task 13)."""
    return {**_id_numbers("instance_id", m.instance_id), "strike": float(action.strike),
            "dead_launch": float(action.strike and m.ready_at is None)}


def _offer_numbers(offer: Offer) -> dict[str, float]:
    """The bid figures a rent decision records for an interruptible offer: its bid and the
    on-demand price it was held under. An on-demand offer adds nothing, so its decision is
    what it always was (the static-run pin)."""
    out: dict[str, float] = {}
    for name, v in (("bid_dph", offer.bid_dph), ("ondemand_dph", offer.ondemand_dph)):
        if v is not None and math.isfinite(v):
            out[name] = float(v)
    return out


def _offer_quality(offer: Offer) -> str:
    """The host's measured figures as an offer states them, for the rent's log line (joined
    later against its boot time): ``inet_down``/``inet_up`` Mb/s, ``disk_bw`` MB/s, DLPerf,
    reliability, location; ``-`` for one not stated."""
    def f(v: float | None, fmt: str = ".0f") -> str:
        return "-" if v is None or not math.isfinite(v) else format(v, fmt)

    return (f"host {offer.machine_id} {offer.gpu_name}: inet_down={f(offer.inet_down_mbps)} "
            f"inet_up={f(offer.inet_up_mbps)} Mb/s disk_bw={f(offer.disk_bw_mbps)} MB/s "
            f"dlperf={f(offer.dlperf, '.1f')} reliability={f(offer.reliability, '.3f')} "
            f"geo={offer.geolocation or '-'}"
            + (" UNVERIFIED host" if offer.verified is False else "")
            + (f" interruptible bid=${offer.bid_dph:.4f}/h" if offer.bid_dph is not None else ""))


def _min_cuda(image: str) -> float | None:
    """The CUDA version an image tag names (``…:cuda-12.8.1-auto`` → 12.8): offers must support
    it (``cuda_max_good``), or the image cannot start."""
    m = _CUDA_TAG.search(image)
    return float(f"{m.group(1)}.{m.group(2)}") if m else None


def _safe_dir(task_id: str) -> str:
    """A task's directory name: the id itself when it is a safe name, else the id cleaned plus
    ``~`` and a hash of the id. ``~`` is never in a safe name, so no two ids share a dir."""
    cleaned = re.sub(r"[^A-Za-z0-9._=,+-]", "_", task_id)
    if cleaned == task_id and cleaned not in ("", ".", ".."):
        return cleaned
    digest = hashlib.sha256(task_id.encode()).hexdigest()[:12]
    return f"{cleaned if cleaned not in ('', '.', '..') else '_'}~{digest}"


_LOG_LOCK = threading.Lock()


def _log(msg: str) -> None:
    """One stderr line (the loop's log file, which ``lab logs`` can print), redacted: tracebacks
    and exception texts carry whatever the failing call put in them. Never raises. The line and
    its newline go out in one write, under a lock: the tick's R2 pool threads log too, and
    ``print`` writes the text and the newline separately, so two lines could interleave."""
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = f"{stamp} lab-fleet-loop: {scrub(redact(msg))}\n"
        with _LOG_LOCK:
            sys.stderr.write(line)
            sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass


def _log_reruns(live: LiveRun, before: int) -> None:
    """Log the messages a delivery took from re-runs of an attempt (a worker restarted before
    its result was delivered, so its lines reuse seqs an earlier run sent, with other payloads):
    before the fix of 2026-12-22 they were never given to the referee and counted nowhere."""
    new = live.rerun_messages - before
    if new > 0:
        _log(f"live: {new} message(s) had the same (task, attempt, seq) as another delivered "
             f"message but another payload (a re-run of the attempt, or a task that rewrote "
             f"its LAB_LIVE_OUT): each given to the referee ({live.rerun_messages} in the run)")


def _load_function(repo: Path, ref: str, kind: str) -> Callable[..., Any]:
    """``path/to/file.py:func`` (relative to the repo) → the function, loaded from the file
    (``spec_from_file_location``): it runs in the loop's environment, not the task's. ``kind``
    (``verifier``, ``referee``) names it in messages.

    While the file executes, its own directory leads ``sys.path``, as it would for ``python
    file.py``, so it may import a module beside it (``experiments/modmult/verify.py`` imports
    ``derive``; without this the loop refused to start the smoke's own verifier). ``sys.path``
    is restored afterwards, so that directory cannot shadow a module the loop imports later.

    The module is registered in ``sys.modules`` under a name of its own before it executes, as
    an import would: a ``@dataclass`` under ``from __future__ import annotations`` looks its
    module up there while the class is built, and crashed the load without it. A file that
    fails to execute is removed from there again."""
    path_s, sep, func = ref.rpartition(":")
    if not sep or not path_s or not func:
        raise ValueError(f"{kind} {ref!r} is not path/to/file.py:func")
    path = (repo / path_s).resolve()
    if not path.is_file():
        raise ValueError(f"{kind} file {path_s} does not exist in {repo}")
    name = f"lab_fleet_{kind}_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"{kind} file {path_s} cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    saved_path = list(sys.path)
    sys.path.insert(0, str(path.parent))
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    finally:
        sys.path[:] = saved_path
    fn = getattr(module, func, None)
    if not callable(fn):
        sys.modules.pop(name, None)
        raise ValueError(f"{kind} {ref!r}: {func} is not a function in {path_s}")
    return fn  # type: ignore[no-any-return]


def _load_verifier(repo: Path, ref: str) -> Callable[[Path], Any]:
    """The run's ``--verifier`` (:func:`_load_function`)."""
    return _load_function(repo, ref, "verifier")


def _extract_listed(tar_path: Path, dest: Path, files: Mapping[str, FileDigest]) -> None:
    """Extract only the regular files the result record lists, each only when its size is the
    record's: the download is capped (:func:`_tar_cap`), but gzip is not, and a member listed
    at a few bytes could otherwise unpack to gigabytes here. A member left out fails the hash
    check (:func:`_files_match`) as a wrong result. The data filter refuses anything that
    would land outside ``dest``."""
    with tarfile.open(tar_path) as t:
        members = [m for m in t.getmembers()
                   if m.isfile() and m.name in files and m.size == files[m.name].bytes]
        t.extractall(dest, members=members, filter="data")


def _tar_cap(r: ResultRecord) -> int:
    """The most bytes a result's archive may hold: the files its record lists, plus tar headers
    and padding (≤ 1 KiB a file, room for 64 directories), gzip's worst case and 1 MiB. A bigger
    archive does not match its record: the download stops there."""
    listed = sum(d.bytes for d in r.files.values())
    return listed + listed // 64 + 1024 * (len(r.files) + 64) + (1 << 20)


def _files_match(root: Path, record: ResultRecord) -> bool:
    for rel, digest in record.files.items():
        p = (root / rel).resolve()
        if root.resolve() not in p.parents or not p.is_file():
            return False
        if p.stat().st_size != digest.bytes:
            return False
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != digest.sha256:
            return False
    return True


def _headline(reason: str) -> str:
    """The short cause an ``end_reason`` leads with."""
    if reason.startswith("budget exhausted") or (
        reason.startswith("spent $") and "budget" in reason
    ):
        return "budget exhausted"
    if reason.startswith("committed $"):
        return "stopped to protect the budget"
    if reason.startswith("all ") and "tasks terminal" in reason:
        return "tasks failed"
    return reason


@dataclass(frozen=True)
class _Outcome:
    """What one result check found. ``verdict`` ``None``: not decided here (``cause`` says
    why). ``local_fault``: the fault is this side's (the verifier raised) -- the run stops, and
    no machine is blamed."""

    verdict: bool | None
    files: Path | None = None
    cause: str = ""
    local_fault: bool = False
    #: A live run's ``live_out.jsonl`` from the archive, read once its files matched their
    #: record and before the verifier (R-P4); None when there is none or the run is static.
    live: bytes | None = None


@dataclass
class _Check:
    """One result's check, running in its own daemon thread across ticks."""

    staging: Path
    thread: threading.Thread
    box: dict[str, Any]


class _Stranded(Exception):
    """A verified output's move into ``tasks/`` failed. ``where``: where the output is now
    (``None``: nowhere -- there is nothing left to move)."""

    def __init__(self, where: Path | None, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.where = where
        self.cause = cause


def _first_existing(*paths: Path) -> Path | None:
    return next((p for p in paths if p.exists()), None)


@dataclass(frozen=True)
class _Stop:
    """Why the loop is stopping from outside the decision core. ``status`` is the terminal
    status unless every task verified; ``None`` leaves an already-terminal manifest alone."""

    status: JobState | None
    reason: str


class _StartRefused(Exception):
    pass


class _LivePassError(Exception):
    """A live pass that failed on this side after it did what it could (its text is already
    redacted): counted as a failed pass."""


@dataclass(frozen=True)
class _LiveSnap:
    """What the main thread reads of a live run while the pass thread owns the
    :class:`~lab.fleet.live.LiveRun`, published by that thread after each pass (a reference
    swap): the version, how many log lines there are, the manifest's ``live`` block, and
    ``referee.json`` as of the last version change (exact at the end)."""

    version: int
    lines: int
    runtime: LiveRuntime
    referee_json: str


class LiveTimer:
    """How a live run's two threads wait (spec 3.3.3): the pass thread for its next pass on
    its fixed timer, the main thread for its next tick or poll -- on the loop's clock, in real
    time. The main thread's wait ends early once ``wake`` is set (the pass thread reached a
    goal or a fault) or on a signal. The test suite's simulation passes its own, which runs
    the pass thread inside the simulated clock's steps."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock

    def starting(self) -> None:
        """The main thread, just before it starts the pass thread."""

    def started(self) -> None:
        """The main thread, just after: returns once the pass thread waits (or ended)."""

    def halted(self) -> None:
        """The main thread, just after it set the pass thread's ``halt``."""

    def wait_pass(self, until: float, halt: threading.Event) -> bool:
        """The pass thread: wait until the loop's clock reads ``until``; False once ``halt``
        is set."""
        while not halt.is_set():
            left = until - self.clock()
            if left <= 0:
                return True
            halt.wait(min(left, 1.0))
        return False

    def ended(self) -> None:
        """The pass thread, as it ends."""

    def wait_main(self, seconds: float, wake: threading.Event) -> None:
        """The main thread: ``seconds``, cut short by ``wake`` or a signal."""
        end = self.clock() + seconds
        while not _SIGNALS and not wake.is_set():
            left = end - self.clock()
            if left <= 0:
                return
            wake.wait(min(left, 1.0))


# ------------------------------------------------------------------------------- the loop


class FleetLoop:
    def __init__(
        self,
        run_id: str,
        *,
        home: Path,
        repo: Path,
        store: FleetStore,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
        wall: Callable[[], float],
        memo: DeadHostMemo | None,
        max_ticks: int | None,
        providers: ProviderSet | None = None,
        vast: VastFleet | None = None,
        teardown_sleep: Callable[[float], None] | None = None,
        verify_wait_s: float | None = None,
        undecided_max_s: float = UNDECIDED_MAX_S,
        no_offer_timeout_s: float = NO_OFFER_TIMEOUT_S,
        result_poll_s: float | None = RESULT_POLL_S,
        poll_store: FleetStore | None = None,
        io_workers: int = 1,
        live_store: FleetStore | None = None,
        live_timer: LiveTimer | None = None,
        host_memo: DeadHostMemo | None = None,
    ) -> None:
        self.run_id = run_id
        self.jobs = JobStore(Path(home))
        # the cross-run host memo (lab.fleet.hostmemo): slow-boot hosts and gone offers, ranked
        # last; user-global, unlike ``memo`` (the job store's dead-host strikes). ``None``: the
        # environment's (off with LAB_FLEET_HOST_MEMO=0)
        self.host_memo = host_memo if host_memo is not None else hostmemo.open_memo()
        self._boots_noted: set[str] = set()
        self.job_dir = self.jobs.job_dir(run_id)
        self.repo = Path(repo)
        # every provider a run may name, by name (the run uses those its spec names);
        # ``vast=`` is ``providers={"vast": vast}``
        if providers is not None and vast is None:
            self.providers: ProviderSet = dict(providers)
        elif vast is not None and providers is None:
            self.providers = {"vast": vast}
        else:
            raise TypeError("a fleet loop takes exactly one of providers= and vast=")
        # the decision core's traits per provider: None on a Vast-only run (_provider_traits)
        self._traits: dict[str, ProviderTraits] | None = None
        self.fs = store
        # the result poll's and hand-off status reads (R38): a client with short limits, else
        # ``store``'s
        self.poll_fs = poll_store if poll_store is not None else store
        # a live run's pass thread: its own client (its own connection pool; short limits, as
        # the poll's -- an in-run publish that fails is retried at the next pass), else the
        # poll's; and how its threads wait (real time; the simulation passes its own)
        self.live_fs = live_store if live_store is not None else self.poll_fs
        # a status that does not parse reads as none, and is said in the log (review M-5)
        self._malformed_said: set[tuple[str, str]] = set()
        # (no store at all: main's refusal of a run whose clients could not be built, which
        # only ends the run -- it once crashed here instead, and the run read as a dead loop)
        for fs in {id(f): f for f in (self.fs, self.poll_fs) if f is not None}.values():
            fs.on_malformed_status = self._malformed_status
        self._live_timer = live_timer if live_timer is not None else LiveTimer(clock)
        self.clock = clock
        self.sleep = sleep
        # teardown's spacing is what lets Vast's listing catch up with a destroy: it is kept even
        # after a signal (which cuts the tick sleeps short), or five instant rounds would read a
        # just-destroyed rental as still there and report a clean teardown as "unknown"
        self.teardown_sleep = teardown_sleep if teardown_sleep is not None else sleep
        self.wall = wall
        self.memo = memo if memo is not None else DeadHostMemo.for_home(Path(home))
        self.max_ticks = max_ticks
        self.pid = os.getpid()
        self._t0_wall = wall()
        self._t0_clock = clock()
        self._drift_reported = 0.0
        self._offers: list[Offer] | None = None
        self._offers_at: float | None = None
        # when the last offer search failed: none is tried again for OFFER_REFRESH_S after it
        # (offers read as unreadable meanwhile), so a provider is searched at most that often
        # even while it is down
        self._search_failed_at: float | None = None
        self._offers_empty_noted = False
        # was the last scheduled tick's listing readable? A hand-off tick decides on the offer
        # cache only then (:meth:`_handoff_offers`)
        self._listing_readable = False
        # Spec 7.4, the Salad gate: why Salad's offers are left out, as the last scheduled tick
        # read the fleet watcher's heartbeat (None: a watcher covers the run); and the shape of
        # the last cause recorded as a decision (digits masked: a stale heartbeat's age moves
        # every tick, and is recorded once)
        self._salad_unwatched: str | None = "the fleet watcher heartbeat has not been read yet"
        self._salad_noted: str | None = None
        # R24 per provider: the providers whose rentals the last scheduled tick could not list
        # while others' it could, with why (their offers are not taken meanwhile: an unknown
        # create there could not be adopted)
        self._unlisted: dict[str, str] = {}
        # machines whose listed row had no usable dph_total, logged once each (R39: their money
        # stays at the offer x 1.10 while no row prices them)
        self._unpriced_logged: set[str] = set()
        # optimise mode: the latest in-task rate each machine's status carried, and for which
        # attempt (a status that cannot be read this tick is no news, not "no rate")
        self._rates: dict[str, tuple[tuple[str, int], float]] = {}
        # this tick's listing by instance id (ids never collide across providers)
        self._rows: dict[Id, Instance] = {}
        self._decisions: list[Decision] = []
        self._written: set[str] = set()
        self._verified_dirs: dict[tuple[str, int], Path] = {}
        self._verifier: Callable[[Path], Any] | None = None
        self._decisions_dirty = False
        # result checks: in flight, abandoned (their thread still running), and undecided ones
        # with when their first check started and why the last one did not decide
        self._verify_wait_s = verify_wait_s
        self.undecided_max_s = undecided_max_s
        self._checks: dict[tuple[str, int], _Check] = {}
        self._abandoned: list[_Check] = []
        self._undecided_since: dict[tuple[str, int], float] = {}
        self._undecided_cause: dict[tuple[str, int], str] = {}
        # the last result record read for each running attempt: a read that fails is no news
        self._last_results: dict[tuple[str, int], ResultRecord] = {}
        # a stop this side decided (a verifier that raised, a result undecided too long, R26)
        self._local_stop: _Stop | None = None
        # R26: since when no machine has been alive or committed with work pending, and why
        self.no_offer_timeout_s = no_offer_timeout_s
        self._unserved_since: float | None = None
        self._unserved_cause = ""
        # R38: how often results are polled between scheduled ticks (None: never, no hand-off
        # ticks); whether a hand-off tick is running (its decisions say so); and the machines
        # whose result landed on the last tick but whose status did not yet read idle, retried
        # on each poll until the next scheduled tick
        self.result_poll_s = result_poll_s
        self._handoff = False
        self._handoff_keys: set[str] = set()
        # a hand-off tick's time left before the scheduled tick is due: the most it waits
        # for the checks it starts (R38)
        self._check_cap_s: float | None = None
        self._status_read_failures = 0  # how many status reads raised (a hand-off stops at one)
        # machine keys whose status read raised with no read working since: a dead launch among
        # them is not proved (it may have come up unseen), so it strikes nothing (_strike)
        self._status_failed_keys: set[str] = set()
        # per machine key, the loop's time of its last status read that did not raise (an
        # absent object included: a worker not started yet), and of the last such read while
        # it was not ready -- what proves a slow boot (_note_slow_hosts)
        self._status_ok_at: dict[str, datetime] = {}
        self._unready_ok_at: dict[str, datetime] = {}
        # R2 calls made at once (1: one after another); see _gather
        self.io_workers = max(1, io_workers)
        self._io_lock = threading.Lock()
        # ruling R-M3: how many ticks (scheduled and hand-off) this process has logged
        self._ticks_logged = 0
        # Task 15, optimise mode: this workload's per-model rates in earlier runs, read once
        # at start (lab.fleet.priors); they choose only which models are tried first
        self.priors: dict[str, Prior] = {}
        # A live run (spec 3): its referee, state, versions and timings (None: a static run,
        # which none of the live paths below touch). Its passes run on their own thread
        # (:meth:`_live_thread_main`), which owns the LiveRun while it runs; the main thread
        # reads ``_live_snap``, which that thread publishes after each pass, and owns the
        # LiveRun again once the thread is joined. Shared between the two: the messages read
        # from result archives for the next pass (``_live_inbox``, under its lock), this side's
        # offset to R2's clock (under its lock), and the stop the pass thread reached
        # (``_live_stop``, under ``_live_lock``; ``_live_wake`` wakes the main thread's wait).
        self.live: LiveRun | None = None
        self._live_snap: _LiveSnap | None = None
        self._live_lock = threading.Lock()
        self._live_stop: _Stop | None = None
        self._live_wake = threading.Event()
        self._live_halt = threading.Event()
        self._live_thread: threading.Thread | None = None
        self._live_pool: ThreadPoolExecutor | None = None
        self._live_inbox_lock = threading.Lock()
        self._live_inbox: list[tuple[str, int, list[Message], int]] = []
        self._live_clock_lock = threading.Lock()
        self._live_clock = R2Clock()
        # The pass thread's own: the last ETag of each attempt's outbox (moved only once a
        # pass's messages are delivered, so a pass that fails reads them again); a version
        # whose PUT failed (retried at the next pass); attempts whose outbox is not read again
        # (over the read limit) or whose last read failed or gave nothing (each logged once);
        # since when passes have been failing, and how many in a row
        self._outbox_etags: dict[tuple[str, int], str | None] = {}
        self._live_unpublished: dict[str, Any] | None = None
        self._outbox_given_up: set[tuple[str, int]] = set()
        self._outbox_unreadable: set[tuple[str, int]] = set()
        self._outbox_causes: dict[tuple[str, int], str] = {}
        self._outbox_dropped: set[tuple[str, int]] = set()
        self._live_failing_since: float | None = None
        self._live_failure_logged: float | None = None
        self._live_failures = 0
        # the attempts the last pass read as in flight, and those whose outbox a pass reads
        # once more although they are not (:meth:`_live_reads`): each that left flight since,
        # and on a restart every attempt of the state
        self._live_inflight: list[tuple[str, int, str]] = []
        self._live_last_reads: dict[tuple[str, int], tuple[str, int, str]] = {}
        # the version current when each attempt was assigned (an attempt this loop did not
        # assign: the version it started at): a worker's sighting of a version no newer is not
        # a down latency -- it was published before the attempt existed (version 0 before the
        # machine even booted), so the time to it measures the wait for the task, not the
        # state's way down (R-P2). Written by the main thread before the attempt is in the
        # state the pass thread reads.
        self._live_baseline: dict[tuple[str, int], int] = {}
        self._live_start_version = 0
        # The R2 mirrors (main thread, scheduled ticks): the log's chunks -- where each starts,
        # the open one's size, how many lines are assigned to one, and how many lines of each
        # R2 holds -- and referee.json's version, time and text as last written; once the pass
        # thread is joined at the end, ``_live_closed`` (referee.json then goes whatever it is)
        self._log_starts: list[int] = [0]
        self._log_open_bytes = 0
        self._log_scanned = 0
        self._log_mirrored: dict[int, int] = {}
        self._live_referee_version: int | None = None
        self._live_referee_at: float | None = None
        self._live_referee_mirrored: str | None = None
        self._live_closed = False
        self.spec: FleetSpec
        self.dspec: FleetSpec
        self.state: FleetState

    # -- time ------------------------------------------------------------------------------
    def now(self) -> datetime:
        """The loop's time: the wall clock at start plus elapsed time since (see module doc)."""
        return datetime.fromtimestamp(
            self._t0_wall + (self.clock() - self._t0_clock), tz=timezone.utc
        )

    def _check_clock(self, now: datetime) -> None:
        drift = self.wall() - now.timestamp()
        if abs(drift - self._drift_reported) <= CLOCK_DIVERGENCE_S:
            return
        self._drift_reported = drift
        self._note(
            now,
            f"the wall clock reads {drift:+.0f}s from the loop's own time (the wall clock at "
            "start plus elapsed time): the loop keeps its own time, so a wall-clock jump cannot "
            "move a machine's deadline or make a healthy one look past it",
            {"drift_s": drift},
        )

    # -- small records -----------------------------------------------------------------------
    def _record(
        self,
        now: datetime,
        kind: Literal["rent", "release", "assign", "extend", "destroy", "stop_all", "skip"],
        target: str | None,
        reason: str,
        numbers: Mapping[str, float] | None = None,
    ) -> None:
        self._decisions.append(Decision(
            at=now, kind=kind, target=target, reason=scrub(reason)[:2000],
            numbers=dict(numbers or {}), tick="handoff" if self._handoff else None,
        ))

    def _note(self, now: datetime, reason: str, numbers: Mapping[str, float] | None = None) -> None:
        _log(reason)
        self._record(now, "skip", None, reason, numbers)

    def _note_superseded(self, before: FleetState, now: datetime) -> None:
        """Log, once, each attempt the last observation superseded: another attempt of its task
        verified first (optimise mode's backups). Its machine is idle from here, and whatever
        result it still uploads is never read."""
        for tid, task in sorted(self.state.tasks.items()):
            was = {a.n: a.outcome for a in before.tasks[tid].attempts} if (
                tid in before.tasks) else {}
            ok = next((a for a in task.attempts if a.outcome == "ok"), None)
            for a in task.attempts:
                if a.outcome != "superseded" or was.get(a.n) == "superseded":
                    continue
                by = f"attempt {ok.n} on {ok.machine_key}" if ok is not None else "another attempt"
                why = (f"{tid} attempt {a.n} on {a.machine_key} is superseded: {by} verified "
                       f"first. {a.machine_key} is idle now; any result it still uploads is "
                       "ignored")
                _log(why)
                self._record(now, "skip", a.machine_key, why,
                             {"attempt": float(a.n), "superseded": 1.0})

    def _note_slow_hosts(self, before: FleetState) -> None:
        """Once per machine, as it first reports ready: a boot *provably* of
        :data:`~lab.fleet.hostmemo.SLOW_BOOT_S` or more marks its host in the cross-run host
        memo. Proved means by a read: its last status read before the ready one that showed it
        not ready came that long after its rental -- a read that did not raise, an absent object
        included (its worker not started yet: :meth:`_read_status`), or ``before``'s
        ``status_read_at`` -- or its censored lower bound after a loop gap
        (``boot_at_least_s``) is that long. A late
        ``ready_at`` alone -- a laptop asleep, a loop gap, a status-read outage -- proves nothing
        and marks nothing (review round 2). Only a machine first seen ready in this tick is
        judged (``before`` shows it not ready), so a restarted loop never re-judges one that was
        ready before it started (review round 3). A host already marked inside its TTL is not
        stamped again. A dead launch is marked where it is
        struck (:meth:`_strike`). Advisory: never raises."""
        if self.host_memo is None:
            return
        for key, m in sorted(self.state.machines.items()):
            if m.ready_at is None:
                ok = self._status_ok_at.get(key)
                if ok is not None:
                    self._unready_ok_at[key] = ok
                continue
            if key in self._boots_noted:
                continue
            self._boots_noted.add(key)
            prev = before.machines.get(key)
            if prev is None or prev.ready_at is not None or m.host_id is None:
                # judged only as it is first seen ready, in this tick: a restarted loop, whose
                # memory is new, never re-judges a machine that has long been ready (its
                # ``status_read_at`` is then a ready read, any time after its boot)
                continue
            reads = [r for r in (prev.status_read_at if prev is not None else None,
                                 self._unready_ok_at.get(key)) if r is not None]
            proved = max([m.boot_at_least_s or 0.0,
                          *((r - m.rented_at).total_seconds() for r in reads)])
            if proved < hostmemo.SLOW_BOOT_S:
                continue
            if hostmemo.mark_slow_once(self.host_memo, m.provider, m.host_id):
                _log(f"{key}'s host {m.host_id} was still booting {proved:.0f}s after its "
                     f"rental (>= {hostmemo.SLOW_BOOT_S:.0f}s): ranked last by later runs for "
                     f"{hostmemo.SLOW_HOST_TTL_S / 3600:.0f} h")

    def _note_gpus(self, before: FleetState, now: datetime) -> None:
        """Log, once per machine, a GPU its worker reports (its first status naming one) that is
        not the model it was rented as (:func:`~lab.fleet.decide.gpu_mismatch`). On Salad,
        where the platform picks the card, the decision core destroys the machine; on Vast and
        RunPod it is logged only: a spelling difference must never end a healthy machine."""
        for key, m in sorted(self.state.machines.items()):
            was = before.machines.get(key)
            if was is not None and was.gpu_reported is not None:
                continue
            if not gpu_mismatch(m):
                continue
            ends = m.provider in GPU_MISMATCH_ENDS
            why = (f"GPU mismatch: {key} was rented as {m.gpu_name} on "
                   f"{provider_title(m.provider)} but its worker reports {m.gpu_reported}"
                   + (": it is destroyed (the platform picks the card)" if ends else
                      ": logged only (the offer named the card: a spelling difference must "
                      "never end a healthy machine)"))
            _log(why)
            self._record(now, "skip", key, why)

    def _note_boots(
        self, before: FleetState, statuses: Mapping[str, MachineStatus | None]
    ) -> None:
        """Log, once per machine -- when it is first seen ready -- where its boot went: its rent
        to ready (the loop's reading), and from its worker's own timeline
        (``MachineStatus.boot``, by the box's clock against the loop's) the container's start,
        the worker's, and the end of each boot stage, in seconds after the rent."""
        for key, m in sorted(self.state.machines.items()):
            was = before.machines.get(key)
            if m.ready_at is None or (was is not None and was.ready_at is not None):
                continue
            rent = m.rented_at.timestamp()
            parts = [f"boot of {key}{self._on(m.provider)}: seen ready "
                     f"{m.ready_at.timestamp() - rent:.0f} s after its rent"]
            st = statuses.get(key)
            b = st.boot if st is not None else None
            if b and isinstance(b.get("worker_start"), float):
                ws = b["worker_start"]
                if isinstance(b.get("container_start"), float):
                    parts.append(f"container start +{b['container_start'] - rent:.0f} s")
                parts.append(f"worker start +{ws - rent:.0f} s")
                parts.extend(f"{stage} +{ws + b[stage] - rent:.0f} s"
                             for stage in ("gpu", "assignment", "bundle", "uv", "synced")
                             if isinstance(b.get(stage), float))
                parts.append("(the box's clock)")
            _log("; ".join(parts[:1]) + (": " + ", ".join(parts[1:]) if parts[1:] else ""))

    # -- startup -------------------------------------------------------------------------------
    def _load_spec(self) -> FleetSpec:
        path = self.job_dir / SPEC_FILE
        try:
            return FleetSpec.model_validate_json(path.read_text())
        except (OSError, ValueError) as local_err:
            here = _err(local_err)
            try:
                text = self.fs.r2.get_text(self.fs.spec_key())
                if text is None:
                    raise _StartRefused(f"the run's spec is unreadable ({here}; none in R2)")
                return FleetSpec.model_validate_json(text)
            except _StartRefused:
                raise
            except Exception as e:  # noqa: BLE001
                raise _StartRefused(
                    f"the run's spec is unreadable ({here}; R2: {_err(e)})") from e

    def _load_state(self) -> FleetState:
        """The state a previous loop of this run left (a restart), else a fresh one."""
        path = self.job_dir / STATE_FILE
        if not path.exists():
            return initial_state(self.spec)
        try:
            st = FleetState.model_validate_json(path.read_text())
        except (OSError, ValueError) as e:
            raise _StartRefused(f"{STATE_FILE} is unreadable: {_err(e)}") from e
        if st.spec_digest != self.spec.digest():
            raise _StartRefused(f"{STATE_FILE} belongs to a different spec")
        return st

    def _record_pid(self, now: datetime) -> None:
        """Record this process as the run's loop — runtime and manifest — and move the run to
        ``running``. Raises when either write fails: then nothing may be rented."""
        from lab.backends.skypilot import cluster_name_for

        self.jobs.write_runtime(
            self.run_id,
            runner_pid=self.pid,
            runner_start_time=process_start_time(self.pid),
            cluster=cluster_name_for(self.run_id, project=self.spec.project),
        )

        def fields(cur: JobManifest) -> dict[str, Any]:
            fleet = (cur.fleet or FleetRuntime()).model_copy(update={
                "loop_pid": self.pid,
                "tasks_total": len(self.spec.tasks),
                "loop_heartbeat_at": now,
            })
            out: dict[str, Any] = {"fleet": fleet}
            if cur.status is JobState.queued:
                out["status"] = JobState.running
            if cur.started_at is None:
                out["started_at"] = now
            return out

        m = self.jobs.update_manifest(self.run_id, only_if_active=True, fields_from=fields)
        if m.status not in _TERMINAL and (m.fleet is None or m.fleet.loop_pid != self.pid):
            raise OSError("the manifest does not name this loop after recording it")

    def _another_loop(self, m: JobManifest) -> int | None:
        """The pid of a *different* live loop recorded for this run, if any."""
        rt: dict[str, Any] = {}
        try:
            rt = self.jobs.read_runtime(self.run_id)
        except (OSError, ValueError):
            pass
        pid = (m.fleet.loop_pid if m.fleet is not None else None) or rt.get("runner_pid")
        if not pid or int(pid) == self.pid:
            return None
        return int(pid) if fleet_loop_alive(self.jobs, m) else None

    # -- the run -------------------------------------------------------------------------------
    def run(self) -> None:
        now = self.now()
        try:
            self.spec = self._load_spec()
            self.dspec = self._decision_spec(self.spec)
            missing = [n for n in self.spec.providers if n not in self.providers]
            if missing:
                raise _StartRefused(f"no client for provider(s) {', '.join(missing)} named by "
                                    "the run's spec")
            if "salad" in self.spec.providers:
                why = self._salad_scope_refusal()
                if why is not None:
                    raise _StartRefused(why)
            self._traits = self._provider_traits()
            self.state = self._load_state()
        except _StartRefused as e:
            _log(f"refusing to start: {e}")  # built from _err texts
            self._end_unstarted(str(e), rented=(self.job_dir / STATE_FILE).exists())
            return
        try:
            m = self.jobs.read_manifest(self.run_id)
        except Exception as e:  # noqa: BLE001
            _log(f"refusing to start: the manifest is unreadable ({_err(e)})")
            return
        if m.status in _TERMINAL:
            _log(f"run {self.run_id} is already {m.status.value}: nothing to run")
            if self._ever_rented():
                self._finalize(_Stop(None, f"the run was already {m.status.value}"), now)
            return
        other = self._another_loop(m)
        if other is not None:
            _log(f"refusing to start: loop pid {other} is already running {self.run_id}")
            return
        try:
            self._record_pid(now)
        except Exception as e:  # noqa: BLE001 — unrecorded, the loop must not rent
            _log(f"could not record this loop's pid ({_err(e)}): renting nothing")
            self._refuse(f"could not record its pid ({_err(e)})", now)
            return
        if self.spec.verifier:
            try:
                self._verifier = _load_verifier(self.repo, self.spec.verifier)
            except Exception as e:  # noqa: BLE001
                self._refuse(f"verifier {self.spec.verifier} could not be loaded: {_err(e)}", now)
                return
        try:  # every rent builds one: a run whose boot cannot be built must not start
            self._sample_onstart(now)
        except Exception as e:  # noqa: BLE001
            self._refuse(f"its machines' onstart script cannot be built: {_err(e)}", now)
            return
        if self.spec.referee:
            try:  # spec 3.4.1: the current version is in R2 before the first tick's rents
                self._start_live()
            except Exception as e:  # noqa: BLE001 — a run whose referee cannot start must not
                self._refuse(f"referee {self.spec.referee}: {_err(e)}", now)
                return
        _log(
            f"run {self.run_id}: {len(self.spec.tasks)} task(s), budget "
            f"${self.spec.budget_usd:.2f}, {self.spec.mode.value} mode, pid {self.pid}"
        )
        if self.spec.mode is FleetMode.optimize:
            self._load_priors(now)
        if self.live is not None and self._live_stop is None:
            try:
                self._start_live_thread()
            except Exception as e:  # noqa: BLE001 — a live run without its passes must not run
                self._refuse(f"its live pass thread could not start: {_err(e)}", now)
                return
        try:
            self._ticks()
        finally:
            self._halt_live_thread()

    def _load_priors(self, now: datetime) -> None:
        """Task 15: read this workload's priors once, and log them in one line. Advisory: a
        memo that cannot be read is no priors, never a reason not to run."""
        try:
            self.priors = dict(load_priors(self.spec, now))
        except Exception as e:  # noqa: BLE001 — load_priors never raises; a stand-in might
            self.priors = {}
            _log(f"fleet priors: could not be read ({_err(e)}): no priors for this workload")
            return
        if not self.priors:
            _log("fleet priors: no priors for this workload (no earlier run of it measured a "
                 "model, or the memo is off)")
            return
        modmult = "modmult" in (self.spec.cycles_metric or "").lower()
        parts = [
            f"{g} " + (f"{p.cps / 1e9:.3g} Gmodmult/s" if modmult else f"{p.cps:.4g} cycles/s")
            + f" ({p.runs} run{'' if p.runs == 1 else 's'})"
            for g, p in sorted(self.priors.items(), key=lambda kv: (-kv[1].cps, kv[0]))
        ]
        _log("fleet priors (this workload's earlier runs, used only to choose which models to "
             "try first): " + ", ".join(parts))

    def _sample_onstart(self, now: datetime) -> list[BootPayload]:
        """The longest boot this run can need on each provider its spec names: a 4-digit
        machine key and a deadline at the end of a machine's capped life (its URLs are as long
        as any), each built under its own provider's limit (``boot.MAX_BOOT_BYTES``: Vast's
        onstart, RunPod's script, Salad's command). Raises when any cannot be built. Nothing is
        uploaded."""
        deadline = datetime.fromtimestamp(now.timestamp() + self._life_cap_s, tz=timezone.utc)
        return [self._boot(name, "m9999", deadline) for name in self.spec.providers]

    def _live_keys(self) -> set[str]:
        return {k for k, m in self.state.machines.items() if m.ended_at is None}

    def _log_tick(self, kind: str, started: float, machines: int) -> None:
        """Ruling R-M3: one ``[tick] n=<int> kind=<scheduled|handoff> s=<seconds>
        machines=<int>`` line per tick for the run's analysis: ``n`` counts this process's
        ticks of both kinds in order, ``s`` is the tick's own time on the loop's clock (the
        wait after it not included) and ``machines`` the machines it handled -- a scheduled
        tick's, every machine live at its start or end; a hand-off tick's, those whose status
        it read."""
        self._ticks_logged += 1
        _log(f"[tick] n={self._ticks_logged} kind={kind} s={self.clock() - started:.3f} "
             f"machines={machines}")

    def _ticks(self) -> None:
        ticks = 0
        errors = 0
        while True:
            started = self.clock()
            stop = self._stop_requested()
            self._take_live_stop()
            tick_at, live_before = self.clock(), self._live_keys()
            try:
                self._tick(stop)
                errors = 0
            except Exception as e:  # noqa: BLE001 — a tick bug must not leave machines unwatched
                self._log_tick("scheduled", tick_at, len(live_before | self._live_keys()))
                errors += 1
                _log(f"tick failed ({errors}/{MAX_TICK_ERRORS}): {_err(e)}\n"
                     + traceback.format_exc())
                if errors >= MAX_TICK_ERRORS:
                    reason = f"fleet loop error: {_err(e)}"
                    self._finalize(_Stop(JobState.failed, reason), self.now(), waited=False)
                    return
            else:
                self._log_tick("scheduled", tick_at, len(live_before | self._live_keys()))
            if self.state.stopped_reason is not None:
                self._finalize(stop or self._local_stop, self.now())
                return
            ticks += 1
            if self.max_ticks is not None and ticks >= self.max_ticks:
                return
            self._until_next_tick(started)

    def _until_next_tick(self, started: float) -> None:
        """Wait for the next scheduled tick, ``spec.tick_s`` after ``started`` (the fixed rate
        it always had). Meanwhile, every :attr:`result_poll_s`, read the result JSONs of the
        attempts in flight and run a hand-off tick when one has landed, or while a machine
        whose result landed still waits for its idle status (R38). A poll comes only after a
        full :attr:`result_poll_s` of sleep that ends before the tick is due, and stops reading
        once it is due; a hand-off tick starts only if the tick is still not due after the
        poll and no poll read failed (R2 is failing: the scheduled tick does it all), and
        reads statuses and waits for checks only until it is. So at most one
        hand-off tick runs per interval, none starts once the tick is due, and the scheduled
        tick is late at most by what a hand-off tick had under way when it fell due: one read
        in flight, then its decisions and the assignments they write. A signal cuts the wait
        short, as before. A hand-off tick that fails is logged and the rest of the wait is
        slept: the scheduled tick does everything it would have.

        A live run's waits (:meth:`_wait`) also end at once when its pass thread reaches the
        referee's goal or a fault (``_live_wake``), so the next tick applies the stop -- the
        machines are destroyed then, not a tick later. Its live passes are not here: they run
        on their own thread (spec 3.3.3). A static run waits exactly as it always did."""
        due = started + self.spec.tick_s
        poll = self.result_poll_s
        while True:
            left = due - self.clock()
            if poll is None or left <= poll:
                self._wait(max(0.0, left))
                return
            self._wait(poll)
            if _SIGNALS or self._live_wake.is_set() or self.clock() >= due:
                return
            try:
                fresh, landed, failed, booted = self._poll_results(due)
                if not failed:  # a machine that booted gets its first task from this hand-off
                    self._handoff_keys |= booted
                if (landed or self._handoff_keys) and not failed and self.clock() < due:
                    self._handoff_tick(fresh, due)
            except Exception as e:  # noqa: BLE001 — the scheduled tick does all of it anyway
                _log(f"hand-off tick failed (the scheduled tick goes on): {_err(e)}\n"
                     + traceback.format_exc())
                self._wait(max(0.0, due - self.clock()))
                return

    def _wait(self, seconds: float) -> None:
        """The main thread's sleep between ticks: a static run's injected ``sleep``, as it
        always was; a live run's :class:`LiveTimer` wait, which its pass thread can cut short."""
        if self.live is None:
            self.sleep(seconds)
        else:
            self._live_timer.wait_main(seconds, self._live_wake)

    def _stop_requested(self) -> _Stop | None:
        if _SIGNALS:
            return _Stop(JobState.failed, f"fleet loop stopped by {_SIGNALS[0]}")
        if (self.job_dir / STOP_FILE).exists():
            return _Stop(JobState.cancelled, CANCELLED)
        try:
            m = self.jobs.read_manifest(self.run_id)
        except Exception:  # noqa: BLE001 — unreadable is not "ended"
            return None
        if m.status in _TERMINAL:
            return _Stop(None, f"the run was ended elsewhere ({m.status.value})")
        return None

    @staticmethod
    def _decision_spec(spec: FleetSpec) -> FleetSpec:
        """The spec the decision core sees: accelerators in Vast's spelling."""
        if not spec.accelerators:
            return spec
        return spec.model_copy(update={
            "accelerators": [vast_gpu_name(a) for a in spec.accelerators],
        })

    def _provider_traits(self) -> dict[str, ProviderTraits] | None:
        """The traits the decision core prices each provider's rentals with: ``None`` on a
        Vast-only run, which decides exactly as it always did (Vast's terms are the spec's)."""
        if self._vast_only:
            return None
        return {n: self.providers[n].traits for n in self.spec.providers}

    @property
    def _vast_only(self) -> bool:
        return all(n == "vast" for n in self.spec.providers)

    def _salad_scope_refusal(self) -> str | None:
        """R19: why this run's Salad machines must not be rented, listed or destroyed from here
        -- no pinned ``salad_org``/``salad_project``, a ``SALAD_ORG``/``SALAD_PROJECT`` here
        that differs from them (:func:`~lab.fleet.providers.salad.scope_refusal`), or a Salad
        client built for another org or project -- else ``None``. A wrong project that exists
        lists whole and empty: every destroy there would read confirmed while the run's groups
        bill elsewhere, so the loop refuses to start (R27) rather than run on it."""
        why = scope_refusal(self.spec.salad_org, self.spec.salad_project)
        if why is not None:
            return why
        client = self.providers["salad"]
        have = (getattr(client, "org", None), getattr(client, "project", None))
        pinned = (self.spec.salad_org, self.spec.salad_project)
        if have != (None, None) and have != pinned:
            return (f"its Salad client is for {str(have[0])[:80]}/{str(have[1])[:80]}, not the "
                    f"run's pinned {pinned[0]}/{pinned[1]}")
        return None

    def _on(self, name: str) -> str:
        """`` on <provider>`` in a text of a multi-provider run; nothing in a Vast-only run's,
        whose decisions read as they always did."""
        return "" if self._vast_only else f" on {provider_title(name)}"

    def _destroy(self, provider: str, iid: Id) -> Literal["confirmed", "failed", "unknown"]:
        """Destroy instance ``iid`` on its own provider; ``unknown`` when the run has no
        client for that provider (nothing was sent)."""
        p = self.providers.get(provider)
        return p.destroy(iid) if p is not None else "unknown"

    def _rented_on(self, provider: str) -> bool:
        """May ``provider`` hold a machine of this run? Yes once any create was sent there: the
        state holds every machine from before its create call (ended ones included), and a
        create refused outright records none."""
        return any(m.provider == provider for m in self.state.machines.values())

    def _ever_rented(self) -> bool:
        """Has this run ever sent a create? The state is written to disk before every create
        call, and a rent advances ``next_machine_index`` whatever came of it."""
        return self.state.next_machine_index > 1 or bool(self.state.machines)

    # -- one tick ------------------------------------------------------------------------------
    def _tick(self, stop: _Stop | None) -> None:
        now = self.now()
        self._check_clock(now)
        self._write_heartbeat(now)  # before any rent: the fleet watcher's ordering (§7.6)
        self._fold_watcher_log(now)
        self._written = set()
        self._handoff_keys = set()  # this tick reads every status
        listed, unread = self._list()
        if listed is not None:  # unreadable as a whole: no offer is taken this tick anyway
            self._note_unlisted(unread, now)
        stopping = stop is not None or self.state.stopped_reason is not None
        obs = self._observe(listed, now, stopping=stopping, unread=frozenset(unread))
        delivered = self._delivered(obs.results)
        before = self.state
        self.state = apply_observation(self.state, obs, self.dspec, now)
        self._note_superseded(before, now)
        self._note_gpus(before, now)
        self._note_boots(before, obs.statuses)
        self._note_slow_hosts(before)
        self._note_rates(obs.statuses)
        self._keep_verified()
        self._fold_live_stop()  # a goal or fault the pass thread reached during the listing
        if stop is None and self.state.stopped_reason is None:
            stop = self._local_stop or self._unserved_stop()
            if stop is not None:
                self._local_stop = stop
        if stop is not None and self.state.stopped_reason is None:
            self._stop_all(stop, now)
        # Offers: the cache, refreshed after this tick's actions -- and after the state they
        # changed is saved -- for the next one, so a search (several queries 2 s apart) never
        # delays a destroy, an extend or an assignment, nor leaves workers holding deadlines the
        # saved state does not (a loop killed mid-search). The cache is in memory only. With no
        # live machine there is nothing to delay: then it searches first, and the run's first
        # rents are not a tick late. A cache holding nothing (a restarted loop, or a last
        # refresh that failed) reads as offers unreadable: nothing is rented until the next tick.
        offers = None
        readable = listed is not None and self.state.stopped_reason is None
        self._listing_readable = readable
        searched = False
        # Spec 7.4: whether a fleet watcher covers the run, read once per scheduled tick just
        # before any offer is taken -- from a search or from the cache -- and kept for this
        # tick's offers and the hand-off ticks until the next one.
        if readable and "salad" in self.spec.providers and (
                "salad" not in self.state.stopped_providers):
            self._check_salad_watch(now)
        if readable and not any(m.ended_at is None for m in self.state.machines.values()):
            offers, searched = self._current_offers(now), True
        elif readable:
            offers = self._watched(self._offers) if self._offers is not None else None
        if stop is None and self.state.stopped_reason is None and self._fold_live_stop():
            # ... or during the offer search just made: this tick applies it all the same
            stop = self._local_stop
            assert stop is not None
            self._stop_all(stop, now)
        for action in decide(self.dspec, self.state, offers, now,
                             in_task_rates=self._in_task_rates(), priors=self.priors,
                             traits=self._traits):
            self._apply(action, now)
        if self.state.stopped_reason is None:  # R38: retried on the next poll
            self._handoff_keys = {k for k in delivered if self._awaits_handoff(k)}
        self._write_assignments(now)
        self._persist(now)
        # Provider calls after the state is saved (Task 3 review): what the workers were just
        # told and the saved state are never apart by a slow provider.
        if self.state.stopped_reason is None:
            self._renew_leases(now)
        if readable and not searched and self.state.stopped_reason is None:
            self._current_offers(now)

    def _stop_all(self, stop: _Stop, now: datetime) -> None:
        self.state = apply_action(self.dspec, self.state, StopAll(stop.reason), now)
        self._record(now, "stop_all", None, stop.reason)
        _log(f"stopping: {stop.reason}")

    def _write_heartbeat(self, now: datetime) -> None:
        """The loop's heartbeat for the fleet watcher, at the start of every scheduled tick.
        A write that fails is logged, never fatal: the watcher then reads the newest heartbeat
        in the assignments, which the tick rewrites anyway."""
        try:
            self.fs.write_loop_heartbeat(now)
        except Exception as e:  # noqa: BLE001 — never a failed tick
            _log(f"the loop's heartbeat could not be written (the fleet watcher reads the "
                 f"assignments' instead): {_err(e)}")

    def _fold_watcher_log(self, now: datetime) -> None:
        """Record what the fleet watcher destroyed of this run: each ``confirmed`` line of its
        log whose provider, instance id and label's machine key name a machine of the run that
        is not ended and not yet recorded as confirmed is applied as a :class:`Destroy` with
        outcome ``confirmed`` (the first listing without it ends it) and one decision. Every
        other line -- ``failed``, ``unknown``, unreadable, someone else's -- is skipped: the
        loop's own listing and checks deal with that machine. A log that cannot be read is
        read again next tick."""
        try:
            data = self.fs.r2.get_bytes(self.fs.watcher_log_key(),
                                        max_bytes=WATCHER_LOG_MAX_BYTES)
        except Exception as e:  # noqa: BLE001 — never a failed tick
            _log(f"the fleet watcher's log could not be read (read again next tick): {_err(e)}")
            return
        if not data:
            return
        for raw in data.decode("utf-8", "replace").splitlines():
            try:
                self._fold_watcher_line(raw, now)
            except Exception as e:  # noqa: BLE001 — the bucket's content never fails a tick
                _log(f"a line of the fleet watcher's log was skipped: {_err(e)}")

    def _fold_watcher_line(self, raw: str, now: datetime) -> None:
        """One line of the watcher's log (:meth:`_fold_watcher_log`): applied only when its
        outcome is ``confirmed`` and its provider, instance id and full label are those of a
        machine of this run that is neither ended nor already confirmed destroyed."""
        try:
            line = json.loads(raw)
        except ValueError:
            return
        if not isinstance(line, dict) or line.get("outcome") != "confirmed":
            return
        iid, label = line.get("instance_id"), line.get("label")
        if isinstance(iid, bool) or not isinstance(iid, (int, str)):
            return
        m = next((m for m in self.state.machines.values()
                  if m.instance_id == iid and m.provider == line.get("provider")), None)
        if m is None or m.ended_at is not None or m.destroy_outcome == "confirmed":
            return
        if label != fleet_label(self.run_id, int(m.key[1:]), project=self.spec.project):
            return
        at = line.get("at")
        reason = (f"{m.key} {WATCHER_DESTROYED} (instance {iid}{self._on(m.provider)}"
                  + (f", at {at[:40]}" if isinstance(at, str) else "")
                  + "): its loop was silent; ended at its first listing without it")
        self.state = apply_action(self.dspec, self.state, Destroy(m.key, reason), now,
                                  destroy_outcome="confirmed")
        self._record(now, "destroy", m.key, scrub(reason), _id_numbers("instance_id", iid))
        _log(reason)

    def _list(self) -> tuple[list[Instance] | None, dict[str, str]]:
        """This run's rentals on every provider its spec names -- a stopped one's too: its
        machines are still watched -- and the providers whose rentals could not be read whole,
        with why. R24 holds per provider: one whose listing fails (or lists an instance with no
        usable id or label, or one it does not own) is left out *whole* and named, never read
        as "its machines are gone" -- its machines are no news this tick
        (``Observation.unread_providers``) and its offers are not taken (:meth:`_watched`) --
        while the others' listings still count. The instances are ``None`` when no provider
        could be listed: the listing is unreadable as a whole, as on a Vast-only run whose
        listing fails."""
        by_id: dict[Id, Instance] = {}
        unread: dict[str, str] = {}
        causes: list[str] = []
        for name in self.spec.providers:
            try:
                found = self.providers[name].instances_for_run(self.run_id, self.spec.project)
            except Exception as e:  # noqa: BLE001 — unreadable is "no news", never "gone"
                _log(f"listing this run's rentals{self._on(name)} failed: {_err(e)}")
                unread[name] = _err(e)
                causes.append(f"this run's rentals{self._on(name)} could not be listed "
                              f"({_err(e)})")
                continue
            mine: dict[Id, Instance] = {}
            for inst in found:
                iid = inst.instance_id
                if (isinstance(iid, bool) or not isinstance(iid, (int, str))
                        or not isinstance(inst.label, str) or inst.provider != name):
                    _log(f"a listed rental of this run{self._on(name)} has no readable id: "
                         "listing unreadable")
                    unread[name] = "a listed rental has no readable id"
                    break
                mine[iid] = inst
            else:
                by_id.update(mine)
        if unread and len(unread) == len(self.spec.providers):
            if causes:
                self._unserved_cause = "; ".join(causes)
            self._rows = {}
            return None, unread
        self._rows = by_id
        return list(by_id.values()), unread

    @staticmethod
    def _key_of(label: str) -> str:
        """``lab-<slug>-<run_id>-mNN`` → ``mNN`` (the label already matched the run's
        anchored pattern)."""
        return label.rsplit("-", 1)[1]

    def _observe(
        self, listed: list[Instance] | None, now: datetime, *, stopping: bool = False,
        unread: frozenset[str] = frozenset(),
    ) -> Observation:
        alive: set[Id] | None = None
        keys: dict[Id, str] | None = None
        billed: dict[str, float] = {}
        halted: dict[str, str] = {}
        if listed is not None:
            alive, keys = set(), {}
            for inst in sorted(listed, key=lambda i: id_sort_key(i.instance_id)):
                iid, key = inst.instance_id, self._key_of(inst.label)
                alive.add(iid)
                keys[iid] = key
                if self._place(inst, key, now):
                    if inst.halted is not None:
                        halted[key] = inst.halted
                    dph = inst.billed_dph
                    if dph is not None:
                        billed[key] = dph
                    if (dph is None or dph <= 0) and key not in self._unpriced_logged:
                        self._unpriced_logged.add(key)
                        _log(f"{key}'s listed row has no usable dph_total "
                             f"({str(inst.raw.get('dph_total'))[:40]!r}): its money is counted at "
                             "the highest billed price seen, or at its offer x 1.10 while none "
                             "has been (R39); logged once per machine")
        live = [key for key, m in sorted(self.state.machines.items()) if m.ended_at is None]
        statuses: dict[str, MachineStatus | None] = dict(
            zip(live, self._gather(self._read_status, live), strict=True))
        results, verified = self._read_results(now, stopping=stopping)
        return Observation(
            statuses=statuses, results=results, verified=verified,
            instances_alive=alive, billed_dph=billed, instance_keys=keys,
            unread_providers=unread if listed is not None else frozenset(), halted=halted,
        )

    def _place(self, inst: Instance, key: str, now: datetime) -> bool:
        """Tie a listed instance of this run to its machine: ``True`` when it is (or now is,
        through adoption) the instance of machine ``key`` -- on the machine's own provider; an
        instance no machine holds is destroyed on its provider — it is this run's (the label
        proves it) and bills outside the budget."""
        iid = inst.instance_id
        m = self.state.machines.get(key)
        if m is not None and m.provider != inst.provider:
            m = None  # never another provider's machine, whatever the label says
        if m is not None and m.instance_id == iid:
            return True
        if m is not None and m.instance_id is None:
            try:
                self.state = adopt_instance(self.dspec, self.state, key, iid, now)
            except ValueError as e:
                _log(f"instance {iid} could not be adopted for {key}: {_err(e)}")
            else:
                self._record(
                    now, "rent", key,
                    f"adopted instance {iid}: the label sweep found the rental that {key}'s "
                    "create (outcome unknown) made",
                    _id_numbers("instance_id", iid),
                )
                return True
        if any(o.instance_id == iid for o in self.state.machines.values()):
            return False
        outcome = self._destroy(inst.provider, iid)
        self._record(
            now, "destroy", f"instance {iid}",
            f"instance {iid} carries this run's label ({key}) but no machine of the run holds "
            f"it: destroyed on sight (outcome {outcome})",
            _id_numbers("instance_id", iid),
        )
        return False

    def _gather(
        self,
        fn: Callable[[_T], _R],
        items: Sequence[_T],
        *,
        go_on: Callable[[], bool] | None = None,
    ) -> list[_R | None]:
        """``fn`` over ``items``, up to :attr:`io_workers` calls at once (one after another
        when it is 1), the answers in ``items``' order. The R2 calls of a tick are independent,
        and one after another they were most of the tick (:data:`R2_IO_WORKERS`). ``go_on`` is
        asked before each call starts: once it says no, the calls not started yet are skipped
        and answer ``None``. A call that raises is re-raised (the first in ``items``' order)
        once every call started has returned, as the serial loop raised it; callers that must
        not raise pass an ``fn`` that catches. ``fn`` runs in worker threads: it only reads and
        writes R2, and whatever it records goes through :attr:`_io_lock` or back to the caller."""
        if self.io_workers <= 1 or len(items) <= 1:
            out: list[_R | None] = []
            for item in items:
                out.append(fn(item) if go_on is None or go_on() else None)
            return out

        def call(item: _T) -> _R | None:
            return fn(item) if go_on is None or go_on() else None

        with ThreadPoolExecutor(max_workers=min(self.io_workers, len(items)),
                                thread_name_prefix="fleet-r2") as ex:
            futures = [ex.submit(call, item) for item in items]
        return [f.result() for f in futures]

    def _malformed_status(self, key: str, why: str) -> None:
        """Log -- once per machine and error -- a status that is there but does not parse: it
        reads as no status, so a machine whose worker writes a shape this loop does not know
        (a newer or older lab) would otherwise just never read ready. Thread-safe (poll reads
        run in :meth:`_gather`'s threads)."""
        first = " ".join(why.split())[:300]
        with self._io_lock:
            if (key, first) in self._malformed_said:
                return
            self._malformed_said.add((key, first))
        _log(f"status of {key} malformed, read as no status (a worker from another lab "
             f"version, or a damaged object): {first}")

    def _read_status(self, key: str, *, fs: FleetStore | None = None) -> MachineStatus | None:
        """Machine ``key``'s status through ``fs`` (default the loop's store); a read that
        raises is "no news" and counted in ``_status_read_failures``. Safe to call from
        :meth:`_gather`'s threads."""
        try:
            out = (fs or self.fs).read_status(key)
            with self._io_lock:
                self._status_ok_at[key] = self.now()
                # a read that works after one that raised proves the box's state again: an
                # early transient failure spares no later dead launch its strike (_strike)
                self._status_failed_keys.discard(key)
            return out
        except Exception as e:  # noqa: BLE001 — unreadable is "no news"
            with self._io_lock:
                self._status_read_failures += 1
                self._status_failed_keys.add(key)
            _log(f"status of {key} unreadable: {_err(e)}")
            return None

    def _try_read_result(
        self, rkey: tuple[str, int], *, fs: FleetStore | None = None
    ) -> tuple[ResultRecord | None, Exception | None]:
        """Attempt ``rkey``'s result record through ``fs`` (default the loop's store), or the
        exception its read raised. Never raises: safe in :meth:`_gather`'s threads."""
        try:
            return (fs or self.fs).read_result(*rkey), None
        except Exception as e:  # noqa: BLE001 — the caller decides what a failed read means
            return None, e

    def _read_results(
        self,
        now: datetime,
        *,
        stopping: bool = False,
        fresh: Mapping[tuple[str, int], ResultRecord | None] | None = None,
    ) -> tuple[dict[tuple[str, int], ResultRecord | None], dict[tuple[str, int], bool]]:
        """Every running attempt's uploaded result, and the verdicts reached so far.

        ``fresh`` (a hand-off tick): what the poll just read for the attempts in flight. Then
        nothing is read here -- an attempt the poll did not read keeps what was read before.

        Each result is checked (downloaded, extracted, hashed, verified) once, in its own thread
        that lives across ticks: a tick starts the checks it has room for, waits a little for
        them (none on a stop: its destroys come first) and collects those that finished. A check
        that could not decide is started again on a later tick; a result undecided for
        ``undecided_max_s`` from its first check stops the run, as does a verifier that raises
        -- faults on this side, which no machine is struck for."""
        results: dict[tuple[str, int], ResultRecord | None] = {}
        verified: dict[tuple[str, int], bool] = {}
        eligible: list[tuple[tuple[str, int], ResultRecord, str]] = []
        last, self._last_results = self._last_results, {}
        running = [(task.task_id, a.n, a.machine_key)
                   for task in sorted(self.state.tasks.values(), key=lambda t: t.task_id)
                   for a in task.attempts if a.outcome == "running"]
        reads = ([None] * len(running) if fresh is not None else
                 self._gather(self._try_read_result, [(tid, n) for tid, n, _ in running]))
        for (tid, n, machine), read in zip(running, reads, strict=True):
            rkey = (tid, n)
            if fresh is not None:
                r = fresh[rkey] if rkey in fresh else last.get(rkey)
            else:
                r, err = read if read is not None else (None, None)
                if err is not None:  # no news: keep what was read before, so a check in
                    # flight (and its undecided clock) survives the blip
                    _log(f"result of {tid} attempt {n} unreadable: {_err(err)}")
                    r = last.get(rkey)
            if r is not None:
                self._last_results[rkey] = r
            results[rkey] = r
            if r is None or (r.task_id, r.attempt, r.machine_key) != (*rkey, machine):
                continue
            if r.exit_code != 0 or r.self_check == "failed":
                continue  # failed or wrong whatever the files say: nothing to verify
            eligible.append((rkey, r, machine))
        wanted = {rkey for rkey, _, _ in eligible}
        for rkey in [k for k in self._checks if k not in wanted]:
            self._abandoned.append(self._checks.pop(rkey))  # no verdict is needed any more
        for rkey in [k for k in self._undecided_since if k not in wanted]:
            self._undecided_since.pop(rkey, None)
            self._undecided_cause.pop(rkey, None)
        self._reap_abandoned()
        if not stopping and not self._live_done():
            # spec 3.6: results that arrive after a live run's goal are not verified
            self._run_checks([(rkey, r) for rkey, r, _ in eligible])
        for rkey, _r, machine in eligible:
            check = self._checks.get(rkey)
            if check is None or check.thread.is_alive():
                continue
            del self._checks[rkey]
            out: _Outcome | None = check.box.get("value")
            if out is None:  # the check itself broke: a fault here, decided by a later one
                err = check.box.get("error")
                out = _Outcome(None, cause=f"checking it failed here: {_err(err)}" if isinstance(
                    err, BaseException) else "checking it failed here")
                shutil.rmtree(check.staging, ignore_errors=True)
            tid, n = rkey
            if out.live is not None:  # R-P4: for the next live pass, whatever the verdict
                self._queue_archive(tid, n, machine, out.live)
            if out.verdict is None:
                self._undecided_cause[rkey] = out.cause
                _log(f"{tid} attempt {n} from {machine} not decided: {out.cause}")
                if out.local_fault and self._local_stop is None:
                    self._local_stop = _Stop(JobState.failed, out.cause)
                continue
            verified[rkey] = out.verdict
            self._undecided_since.pop(rkey, None)
            self._undecided_cause.pop(rkey, None)
            if out.verdict and out.files is not None:
                self._verified_dirs[rkey] = out.files
            if not out.verdict:
                self._record(now, "skip", machine,
                             f"{tid} attempt {n} from {machine} failed verification: {out.cause}")
        if not stopping and self._local_stop is None:
            for rkey, since in sorted(self._undecided_since.items()):
                if rkey in verified or self.clock() - since < self.undecided_max_s:
                    continue
                cause = self._undecided_cause.get(rkey) or "its check is still running"
                self._local_stop = _Stop(
                    JobState.failed,
                    f"result of {rkey[0]} attempt {rkey[1]} could not be verified for "
                    f"{_dur(self.undecided_max_s)} ({cause})",
                )
                break
        return results, verified

    # -- live runs (spec 3) --------------------------------------------------------------------
    def _r2_now(self) -> datetime:
        """The loop's time on R2's clock (spec 3.5): its own time plus the offset measured on
        the ``Date`` of its live reads and writes (unchanged before the first one). Either
        thread."""
        with self._live_clock_lock:
            return self._live_clock.to_r2(self.now())

    def _observe_r2(self, server: datetime | None, local: datetime) -> None:
        with self._live_clock_lock:
            self._live_clock.observe(server, local)

    def _start_live(self) -> None:
        """Spec 3.1, 3.4.1, 3.7: load the referee from the working tree (cwd), open the run's live state --
        the referee's initial call on a fresh run, the files a previous loop left on a restart
        (whose repairs are logged) -- and publish the current version through the loop's
        client, so that it is in R2 before the first tick rents anything. Raises on any
        failure (a referee that cannot be loaded, a fault in its first call, live files this
        lab did not write, a PUT that fails): the run is then refused.

        On a restart, every attempt of the state not in flight gets one more (conditional)
        outbox read (:meth:`_live_reads`): what the last loop held only in memory -- messages
        read from a result archive, not yet given to the referee -- is then not lost. And a
        restart after the referee reached its goal stops the run at once: the stop that loop
        had not taken yet is taken by the first tick (the pass thread does not start)."""
        ref = self.spec.referee
        assert ref is not None
        fn = _load_function(self.repo, ref, "referee")
        if self._ever_rented() and not (self.job_dir / "live" / "state.json").exists():
            raise LiveStateError(
                "machines were rented but live/state.json is missing: starting fresh would "
                "publish version 0 under workers holding a later one")
        ref_path = (self.repo / ref.rpartition(":")[0]).resolve()
        live = LiveRun.open(self.job_dir, fn, run_params(self.spec.tasks), self._r2_now(),
                            hashlib.sha256(ref_path.read_bytes()).hexdigest(),
                            ref.rpartition(":")[0])
        if live.recovery is not None:
            _log(f"live: the run's live files were repaired: {live.recovery}")
        self._write_live_state(live.state_doc(self._r2_now()), self.fs)
        self.live = live
        self._live_start_version = live.version
        self._snap_live(whole=True)
        for task in self.state.tasks.values():
            for a in task.attempts:
                if not (a.outcome == "running" and a.ended_at is None):
                    self._live_last_reads[(task.task_id, a.n)] = (task.task_id, a.n,
                                                                  a.machine_key)
        reruns = (f", {live.rerun_messages} of them from re-runs of an attempt"
                  if live.rerun_messages else "")
        _log(f"live run: referee {ref}; version {live.version} published "
             f"({live.runtime().messages} message(s) delivered before{reruns}); live passes "
             f"every {self.spec.live_poll_s:g}s on their own thread")
        if live.done:
            self._live_goal()

    def _snap_live(self, *, whole: bool = False) -> None:
        """Publish :class:`_LiveSnap` for the main thread (by the LiveRun's owner): its
        ``referee.json`` is made again only when the version moved, or ``whole``."""
        live = self.live
        assert live is not None
        prev = self._live_snap
        text = (prev.referee_json if prev is not None and not whole
                and prev.version == live.version else live.referee_json())
        self._live_snap = _LiveSnap(version=live.version, lines=live.log_length,
                                    runtime=live.runtime(), referee_json=text)

    def _live_done(self) -> bool:
        """Has the referee reached its goal (as the pass thread last published)?"""
        snap = self._live_snap
        return snap is not None and snap.runtime.done

    def _write_live_state(self, doc: Mapping[str, Any], fs: FleetStore) -> None:
        """PUT ``live/state.json`` through ``fs`` and take R2's clock from the response.
        Raises when the PUT fails."""
        before = self.now()
        server = fs.write_live_state(doc)
        after = self.now()
        self._observe_r2(server, before + (after - before) / 2)

    def _publish_live(self, doc: dict[str, Any]) -> None:
        """Publish ``doc`` (a version's ``state.json``) through the pass thread's client; a
        PUT that fails is logged and the version stays pending, retried at the next pass
        unless a newer one is published first (a publish is idempotent)."""
        try:
            self._write_live_state(doc, self.live_fs)
        except Exception as e:  # noqa: BLE001 — retried at the next live pass
            self._live_unpublished = doc
            _log(f"live: publishing version {doc.get('version')} failed (retried at the next "
                 f"live pass): {_err(e)}")
            return
        self._live_unpublished = None
        _log(f"live: version {doc.get('version')} published")

    # the pass thread
    def _start_live_thread(self) -> None:
        """Start the live pass thread (spec 3.3.3): a pass every ``spec.live_poll_s`` on its
        own fixed timer, whatever the main thread is doing -- a scheduled tick's listing,
        reads, writes and offer search, a hand-off tick's checks -- with its own R2 client and
        its own :attr:`io_workers` reads at once (review, fix round 1: passes run between ticks
        were held up by every tick, up to 19 s by an offer search)."""
        self._live_halt.clear()
        if self.io_workers > 1:
            self._live_pool = ThreadPoolExecutor(max_workers=self.io_workers,
                                                 thread_name_prefix="fleet-live-r2")
        thread = threading.Thread(target=self._live_thread_main, name="lab-fleet-live",
                                  daemon=True)
        self._live_timer.starting()
        try:
            thread.start()
        except BaseException:
            if self._live_pool is not None:
                self._live_pool.shutdown(wait=False)
                self._live_pool = None
            raise
        self._live_thread = thread  # only a started thread is ever joined
        self._live_timer.started()

    def _halt_live_thread(self, *, join: bool = True) -> bool:
        """Ask the pass thread to end (it finishes the pass under way: its reads stop
        starting) and, with ``join``, wait for it up to :data:`LIVE_JOIN_S`. True once it has
        ended (or never ran). The end halts it first and joins it only after the teardown
        rounds, so a hung referee call never holds up a destroy."""
        thread = self._live_thread
        if thread is None:
            return True
        if not self._live_halt.is_set():
            self._live_halt.set()
            self._live_timer.halted()
        if not join:
            return not thread.is_alive()
        thread.join(LIVE_JOIN_S)
        if thread.is_alive():
            _log(f"live: the live pass thread did not stop within {_dur(LIVE_JOIN_S)} (a "
                 "referee call or an R2 read still running)")
            return False
        if self._live_pool is not None:
            self._live_pool.shutdown(wait=False)
            self._live_pool = None
        return True

    def _live_thread_main(self) -> None:
        """The pass thread: :meth:`_live_pass_guarded` every ``spec.live_poll_s`` on a fixed
        rate (a pass that runs late moves the next to the following slot, never several back to
        back) until halted. Whatever escapes it stops the run ``failed`` -- never a silent
        end of the live passes."""
        timer = self._live_timer
        try:
            every = float(self.spec.live_poll_s)
            next_at = self.clock() + every
            while timer.wait_pass(next_at, self._live_halt):
                self._live_pass_guarded()
                now = self.clock()
                while next_at <= now + 1e-9:
                    next_at += every
        except BaseException as e:  # noqa: BLE001 — reported as the run's stop
            _log(f"live pass thread crashed: {_err(e)}\n" + traceback.format_exc())
            self._set_live_stop(_Stop(JobState.failed, f"live pass thread crashed: {_err(e)}"))
        finally:
            timer.ended()

    def _live_pass_guarded(self) -> None:
        """:meth:`_live_pass`; a pass that raises -- or that could not give the referee its
        messages for a fault on this side (its files) -- is a failed pass: the next one reads
        again what it did not deliver, but passes failing for :data:`LIVE_PASS_FAILING_MAX_S`
        (and at least :data:`LIVE_PASS_ERRORS_MIN` in a row) stop the run ``failed``. Logged on
        the first failure, then every :data:`LIVE_PASS_LOG_EVERY_S` at most, and when they
        work again."""
        try:
            self._live_pass()
        except Exception as e:  # noqa: BLE001 — the next pass tries again
            now = self.clock()
            why = str(e) if isinstance(e, _LivePassError) else _err(e)
            if self._live_failing_since is None:
                self._live_failing_since = self._live_failure_logged = now
                _log(f"live pass failed (the next one tries again): {why}" + (
                    "" if isinstance(e, _LivePassError) else "\n" + traceback.format_exc()))
            elif now - (self._live_failure_logged or now) >= LIVE_PASS_LOG_EVERY_S:
                self._live_failure_logged = now
                _log(f"live passes still failing ({self._live_failures + 1} in a row): {why}")
            self._live_failures += 1
            span = now - self._live_failing_since
            if self._live_failures >= LIVE_PASS_ERRORS_MIN and span >= LIVE_PASS_FAILING_MAX_S:
                self._set_live_stop(_Stop(
                    JobState.failed, f"live passes failing for {_dur(span)}: {why}"))
            return
        if self._live_failing_since is not None:
            _log(f"live passes work again (after {self._live_failures} failed)")
        self._live_failing_since = None
        self._live_failures = 0

    def _set_live_stop(self, stop: _Stop) -> bool:
        """The pass thread's stop (the first one counts), and the main thread woken for it."""
        with self._live_lock:
            if self._live_stop is not None:
                return False
            self._live_stop = stop
        self._live_wake.set()
        return True

    def _live_stop_now(self) -> _Stop | None:
        """The stop the pass thread has reached, if any (None for a static run)."""
        if self.live is None:
            return None
        with self._live_lock:
            return self._live_stop

    def _fold_live_stop(self) -> bool:
        """Take the pass thread's stop as this side's (``_local_stop``) if there is none yet,
        mid-tick (re-review, fix round 2): a goal or fault reached while a tick lists or
        searches is applied by that tick, as a cancel is, not by the next -- which it would
        precede by its rents and assignments. True when one was taken."""
        stop = self._live_stop_now()
        if stop is None or self._local_stop is not None:
            return False
        self._local_stop = stop
        return True

    def _take_live_stop(self) -> None:
        """The main thread, before each scheduled tick: take the stop the pass thread reached
        as this side's (``_local_stop``, applied by the tick), and clear the wake-up -- so a
        tick that fails is retried a tick later, not at once. A pass thread found ended with no
        stop (it cannot: what escapes it is a stop) stops the run all the same."""
        if self.live is None:
            return
        self._live_wake.clear()
        with self._live_lock:
            stop = self._live_stop
            thread = self._live_thread
            if (stop is None and thread is not None and not thread.is_alive()
                    and not self._live_halt.is_set()):
                stop = self._live_stop = _Stop(JobState.failed,
                                               "live pass thread ended unexpectedly")
        if stop is not None and self._local_stop is None:
            self._local_stop = stop

    def _live_targets(self) -> list[tuple[str, int, str]]:
        """The attempts in flight whose outbox a pass reads: (task, attempt, machine). The
        main thread replaces the state, never changes it: one read of the reference is one
        whole state."""
        state = self.state
        return [(task.task_id, a.n, a.machine_key)
                for task in sorted(state.tasks.values(), key=lambda t: t.task_id)
                for a in task.attempts
                if a.outcome == "running" and a.ended_at is None
                and (task.task_id, a.n) not in self._outbox_given_up]

    def _live_reads(self) -> list[tuple[str, int, str]]:
        """What a pass reads: every attempt in flight, and up to
        :data:`LIVE_LAST_READS_PER_PASS` attempts out of flight once more -- each that has
        left flight since a pass last read it as in flight, and on a restart every attempt of
        the state. Its last outbox is PUT before its result, but a result can be folded in
        before any pass read it -- and a result that exits non-zero is never checked, so its
        archive is never read: without this last read its last messages would never reach the
        referee. An attempt stays on the list until a pass that read it (changed, unchanged or
        missing) has delivered."""
        current = self._live_targets()
        keys = {(t, n) for t, n, _ in current}
        for target in self._live_inflight:
            if (target[0], target[1]) not in keys:
                self._live_last_reads[(target[0], target[1])] = target
        self._live_inflight = current
        last = [t for k, t in sorted(self._live_last_reads.items())
                if k not in keys and k not in self._outbox_given_up]
        return current + last[:LIVE_LAST_READS_PER_PASS]

    def _read_outbox(
        self, target: tuple[str, int, str]
    ) -> tuple[CondRead | None, Exception | None, datetime]:
        """One attempt's outbox, read conditionally on its last ETag through the pass thread's
        client (R-P3), with the local time of the read (the midpoint) for R2's clock; or the
        exception. Never raises: safe in the pass thread's pool."""
        tid, n, _ = target
        before = self.now()
        try:
            got = self.live_fs.read_outbox(tid, n, self._outbox_etags.get((tid, n)))
        except Exception as e:  # noqa: BLE001 — the pass decides what a failed read means
            return None, e, before
        after = self.now()
        return got, None, before + (after - before) / 2

    def _live_gather(
        self, fn: Callable[[_T], _R], items: Sequence[_T]
    ) -> list[_R | None]:
        """``fn`` over ``items`` in the pass thread's own pool (one after another without
        one); none started once the thread is halted (``None``). ``fn`` must not raise."""
        def call(item: _T) -> _R | None:
            return None if self._live_halt.is_set() else fn(item)

        pool = self._live_pool
        if pool is None or len(items) <= 1:
            return [call(item) for item in items]
        futures = [pool.submit(call, item) for item in items]
        return [f.result() for f in futures]

    def _live_pass(self) -> None:
        """One live pass (spec 3.3.3-3.4.1), on the pass thread: R2 reads and the referee only,
        never a provider.

        Reads the outbox of every attempt in flight, and once more of attempts out of flight
        (:meth:`_live_reads`) -- each conditional on its last ETag (a 304 is unchanged) --
        parses each under its limits, notes what it dropped and the versions its worker saw,
        and gives the referee, in one call, every message it has not had: these, and those
        read from result archives since the last pass (``_live_inbox``). A new ``public`` is
        published at once. A referee fault stops the run ``failed`` (no machine is blamed);
        ``done`` stops it ``succeeded`` (R-P8): the main thread is woken and its next tick
        applies the stop. Nothing read is logged raw: counts and fixed-word causes only (3.9).
        An outbox over the read limit is not read again for that attempt (its archive still
        carries its messages); a read that fails is no news, logged once until one
        succeeds."""
        live = self.live
        if (live is None or live.done or self._live_stop is not None
                or self._local_stop is not None):
            return
        t0 = self.clock()
        targets = self._live_reads()
        reads = self._live_gather(self._read_outbox, targets)
        messages: list[Message] = []
        etags: dict[tuple[str, int], str | None] = {}
        read_once: set[tuple[str, int]] = set()  # read, with nothing new in it
        for (tid, n, machine), read in zip(targets, reads, strict=True):
            if read is None:
                continue  # not started: the thread is halted
            got, err, local = read
            rkey = (tid, n)
            if err is not None or got is None:
                if isinstance(err, ObjectTooLarge):
                    self._outbox_given_up.add(rkey)
                    _log(f"live: the outbox of {tid} attempt {n} is larger than "
                         f"{LIVE_OUTBOX_MAX_BYTES:,} bytes: it is not read again (its result "
                         "archive still carries its messages)")
                elif rkey not in self._outbox_unreadable:
                    self._outbox_unreadable.add(rkey)
                    _log(f"live: the outbox of {tid} attempt {n} could not be read (read again "
                         f"at the next pass): {_err(err) if err is not None else 'no reply'}")
                continue
            self._outbox_unreadable.discard(rkey)
            self._observe_r2(got.server_time, local)
            if got.status != "changed" or got.data is None:
                read_once.add(rkey)
                continue
            with self._live_clock_lock:
                received_at = self._live_clock.to_r2(local)
            ob = parse_outbox(got.data, task_id=tid, attempt=n, machine=machine,
                              received_at=received_at)
            live.note_dropped(tid, n, ob.dropped)
            if ob.dropped and rkey not in self._outbox_dropped:
                self._outbox_dropped.add(rkey)
                _log(f"live: {tid} attempt {n}: messages dropped (over a limit or malformed; "
                     "counted in the run's live figures)")
            if ob.cause is not None and self._outbox_causes.get(rkey) != ob.cause:
                self._outbox_causes[rkey] = ob.cause
                _log(f"live: the outbox of {tid} attempt {n} gave nothing ({ob.cause})")
            base = self._live_baseline.get(rkey, self._live_start_version)
            live.note_seen(machine, [(v, at) for v, at in ob.seen if v > base])
            messages.extend(ob.messages)
            etags[rkey] = got.etag
        with self._live_inbox_lock:
            inbox = list(self._live_inbox)
        for tid, n, msgs, dropped in inbox:
            live.note_dropped(tid, n, dropped)
            messages.extend(msgs)
        pending = self._live_unpublished
        version, reruns = live.version, live.rerun_messages
        failure: Exception | None = None
        try:
            result = live.deliver(messages, self._r2_now())
        except RefereeFault as e:
            self._snap_live()
            self._live_fault(e)
            return
        except Exception as e:  # noqa: BLE001 — this side's files: the next pass reads again
            failure, result = e, None
        _log_reruns(live, reruns)  # also when a write after the commit failed
        if result is not None:
            self._outbox_etags.update(etags)
            with self._live_inbox_lock:
                del self._live_inbox[:len(inbox)]  # the main thread only appends
            for rkey in [k for k in self._live_last_reads if k in etags or k in read_once]:
                del self._live_last_reads[rkey]  # its last read is delivered (or had nothing)
        doc = result.published if result is not None else None
        if doc is None and live.version != version:  # committed, then a later write failed
            doc = live.state_doc(self._r2_now())
        if doc is None:
            doc = pending
        if doc is not None:
            self._publish_live(doc)
        live.note_pass(max(0.0, self.clock() - t0))
        self._snap_live()
        if live.done:
            self._live_goal()
        if failure is not None:  # a failed pass (re-review minor 1): counted and logged there
            raise _LivePassError(
                f"giving {len(messages)} message(s) to the referee failed here (read again at "
                f"the next pass): {_err(failure)}") from failure

    def _live_fault(self, e: RefereeFault) -> None:
        """Spec 3.2: a referee fault is this side's -- no machine is struck -- and stops the
        run ``failed``, naming it (unless another stop came first)."""
        fault = f"referee fault: {scrub(redact(str(e)))[:300]}"
        if self._set_live_stop(_Stop(JobState.failed, fault)):
            _log(f"{fault}: stopping the run (no machine is blamed)")

    def _live_goal(self) -> None:
        """Spec 3.6, R-P8: the referee said ``done``: stop the run ``succeeded`` (by the
        LiveRun's owner)."""
        assert self.live is not None
        reason = scrub(redact(self.live.reason))[:200]
        if self._set_live_stop(_Stop(JobState.succeeded, f"{GOAL_PREFIX}: {reason}")):
            _log(f"live: the referee reached the goal ({reason}): stopping the run")

    # the main thread
    def _queue_archive(self, tid: str, n: int, machine: str, data: bytes) -> None:
        """Spec 3.3.4, R-P4: an attempt's ``live_out.jsonl`` from its verified-or-not result
        archive, as messages for the next pass (the outbox's numbering, so nothing it already
        delivered is given twice), with what it dropped. Nothing once the goal is reached."""
        if self.live is None or self._live_done():
            return
        msgs, dropped = parse_live_lines(data, task_id=tid, attempt=n, machine=machine,
                                         received_at=self._r2_now())
        with self._live_inbox_lock:
            self._live_inbox.append((tid, n, msgs, dropped))

    def _archive_live(self, files: Path, r: ResultRecord) -> bytes | None:
        """A result's ``live_out.jsonl`` (its files already match their record), at most
        :data:`LIVE_ARCHIVE_MAX_BYTES` of it; None when the record lists none or it cannot be
        read here. Runs in the check's thread."""
        if LIVE_OUT_NAME not in r.files:
            return None
        try:
            with (files / LIVE_OUT_NAME).open("rb") as f:
                return f.read(LIVE_ARCHIVE_MAX_BYTES)
        except OSError as e:
            _log(f"live: the {LIVE_OUT_NAME} of {r.task_id} attempt {r.attempt} could not be "
                 f"read here: {_err(e)}")
            return None

    def _live_final(self, stop: _Stop | None) -> _Stop | None:
        """At the end, once the pass thread is joined: give the referee what result archives
        brought since its last pass (the last results land on the tick that ends the run, so
        their messages would otherwise never be delivered) -- the goal they reach counts, a
        fault they raise stops the run ``failed`` unless an explicit stop came first -- and
        publish a version still pending. Not for a run ended elsewhere. A pass thread that
        will not stop keeps the LiveRun: the end is then recorded from its last snapshot."""
        live = self.live
        if live is None:
            return stop
        if not self._halt_live_thread():
            _log("live: the run's last messages are not given to the referee (the pass "
                 "thread still holds the live state)")
            return stop
        self._live_closed = True
        with self._live_inbox_lock:
            inbox, self._live_inbox = self._live_inbox, []
        version = live.version
        result = None
        if not live.done and inbox and not (stop is not None and stop.status is None):
            messages: list[Message] = []
            for tid, n, msgs, dropped in inbox:
                live.note_dropped(tid, n, dropped)
                messages.extend(msgs)
            reruns = live.rerun_messages
            try:
                result = live.deliver(messages, self._r2_now())
            except RefereeFault as e:
                fault = f"referee fault: {scrub(redact(str(e)))[:300]}"
                _log(f"{fault} (on the run's last messages)")
                self._snap_live(whole=True)
                return stop if stop is not None and stop.status is not None else _Stop(
                    JobState.failed, fault)
            except Exception as e:  # noqa: BLE001 — the end is recorded anyway
                _log(f"live: the run's last messages could not be given to the referee: "
                     f"{_err(e)}")
            _log_reruns(live, reruns)  # also when a write after the commit failed
        doc = result.published if result is not None else None
        if doc is None and live.version != version:
            doc = live.state_doc(self._r2_now())
        if doc is None:
            doc = self._live_unpublished
        if doc is not None:
            self._publish_live(doc)
        self._snap_live(whole=True)
        if result is not None and live.done:
            _log(f"live: the referee reached the goal on the run's last messages "
                 f"({scrub(redact(live.reason))[:200]})")
        return stop

    def _live_end(self, stop: _Stop | None, verified: int,
                  total: int) -> tuple[JobState, str] | None:
        """A live run's status and ``end_reason`` (spec 3.6, R-P8), or None for the static
        rules. The referee's ``done`` ends it ``succeeded`` -- "goal reached: <reason>; k/n
        tasks verified, the rest not needed" -- unless an explicit stop came first (a cancel,
        a signal, a fault); every task verified without ``done`` is ``failed``: "goal not
        reached: all n tasks verified; <the referee's summary>" (:meth:`_goal_not_reached`)."""
        snap = self._live_snap
        assert snap is not None
        rt = snap.runtime
        explicit = (stop is not None and stop.status is not None
                    and not stop.reason.startswith(GOAL_PREFIX))
        if rt.done and not explicit:
            reason = scrub(redact(rt.reason or ""))[:200]
            return JobState.succeeded, (f"{GOAL_PREFIX}: {reason}; {verified}/{total} tasks "
                                        "verified, the rest not needed")
        if verified != total:
            return None
        if stop is not None and stop.status is not None:
            return stop.status, f"{stop.reason}: {verified}/{total} tasks verified"
        return JobState.failed, self._goal_not_reached(total, rt.summary)

    @staticmethod
    def _goal_not_reached(total: int, summary: Mapping[str, Any]) -> str:
        """"goal not reached: all n tasks verified; <summary as compact JSON>" within
        :data:`END_REASON_MAX`: a summary too long is cut on a JSON boundary -- the keys that
        fit, in order, then " (summary cut: ...)" -- never mid-token (review minor 7); the whole
        summary is the manifest's ``fleet.live.summary``."""
        head = f"goal not reached: all {total} tasks verified; "

        def text(d: Mapping[str, Any]) -> str | None:
            t = scrub(redact(json.dumps(d, sort_keys=True, separators=(",", ":"))))
            try:
                json.loads(t)
            except ValueError:
                return None  # a mask that broke the JSON: not shown
            return t

        whole = text(summary)
        if whole is not None and len(head) + len(whole) <= END_REASON_MAX:
            return head + whole
        note = " (summary cut: the whole summary is the run's fleet.live.summary)"
        part: dict[str, Any] = {}
        shown = "{}"
        for key in sorted(summary):
            trial = {**part, key: summary[key]}
            t = text(trial)
            if t is None or len(head) + len(t) + len(note) > END_REASON_MAX:
                break
            part, shown = trial, t
        return head + shown + note

    def _live_log_chunks(self, total: int) -> list[tuple[int, int, int]]:
        """The R2 log chunks a scheduled tick writes, as (index, first line, end line): those
        that gained lines since their last write -- the open one, and any closed since. Chunk
        boundaries are fixed by the lines themselves (:data:`LIVE_LOG_CHUNK_LINES`,
        :data:`LIVE_LOG_CHUNK_BYTES`), so a restarted loop draws the same ones (and writes them
        all once). Main thread; the lines are read with :meth:`LiveRun.log_slice`."""
        live = self.live
        assert live is not None
        for i, line in enumerate(live.log_slice(self._log_scanned, total)):
            at = self._log_scanned + i
            size = len(line.encode()) + 1
            count = at - self._log_starts[-1]
            if count >= LIVE_LOG_CHUNK_LINES or (
                    count > 0 and self._log_open_bytes + size > LIVE_LOG_CHUNK_BYTES):
                self._log_starts.append(at)
                self._log_open_bytes = 0
            self._log_open_bytes += size
        self._log_scanned = max(self._log_scanned, total)
        out: list[tuple[int, int, int]] = []
        for idx, start in enumerate(self._log_starts):
            end = (self._log_starts[idx + 1] if idx + 1 < len(self._log_starts)
                   else self._log_scanned)
            if end > start and self._log_mirrored.get(idx) != end:
                out.append((idx, start, end))
        return out

    # -- hand-off ticks (R38) -------------------------------------------------------------------
    def _poll_results(
        self, due: float
    ) -> tuple[dict[tuple[str, int], ResultRecord | None], bool, bool, set[str]]:
        """R2 reads only: the result JSON of every attempt in flight (running, no result read
        yet), then the status of every machine still booting (rented, live, never seen ready),
        until the scheduled tick is ``due`` (loop clock). What was read, whether any is
        the result of the run it names (same task, attempt and machine), whether a read
        failed, and the booting machines whose status now reads ready (``idle``, ``running`` or
        ``uploading``: the boot is over). The reads run :attr:`io_workers` at once
        (:meth:`_gather`). No read starts
        after one has failed -- R2 is slow or failing, and the scheduled tick reads every
        result again -- or once the tick is due: an attempt not read is no news. The reads go
        through :attr:`poll_fs`, whose client gives up fast (:data:`POLL_R2_READ_TIMEOUT_S`),
        so hung reads delay the scheduled tick by about that at most (the ones in flight
        together)."""
        fresh: dict[tuple[str, int], ResultRecord | None] = {}
        landed = False
        inflight = [((task.task_id, a.n), a.machine_key)
                    for task in sorted(self.state.tasks.values(), key=lambda t: t.task_id)
                    for a in task.attempts if a.outcome == "running" and a.ended_at is None]
        failed = threading.Event()

        def go_on() -> bool:
            return not failed.is_set() and self.clock() < due

        def read(rkey: tuple[str, int]) -> tuple[ResultRecord | None, Exception | None]:
            out = self._try_read_result(rkey, fs=self.poll_fs)
            if out[1] is not None:
                failed.set()  # no news; the scheduled tick reads it again
            return out

        reads = self._gather(read, [rkey for rkey, _ in inflight], go_on=go_on)
        for (rkey, machine), got in zip(inflight, reads, strict=True):
            if got is None or got[1] is not None:
                continue  # not read (the tick fell due, or a read failed): no news
            r = got[0]
            fresh[rkey] = r
            if r is not None and (r.task_id, r.attempt, r.machine_key) == (*rkey, machine):
                landed = True
        booting = [k for k, m in sorted(self.state.machines.items())
                   if m.ended_at is None and m.instance_id is not None and m.ready_at is None
                   and m.phase is not MachinePhase.releasing]
        booted: set[str] = set()
        if booting and not failed.is_set():

            def status(key: str) -> MachineStatus | None:
                try:
                    return self.poll_fs.read_status(key)
                except Exception:  # noqa: BLE001 — no news; the scheduled tick reads (and logs)
                    failed.set()  # every status again; stop at once, as a result read does
                    return None

            for key, st in zip(booting, self._gather(status, booting, go_on=go_on),
                               strict=True):
                if st is not None and st.phase in ("idle", "running", "uploading"):
                    booted.add(key)
        return fresh, landed, failed.is_set(), booted

    def _delivered(self, results: Mapping[tuple[str, int], ResultRecord | None]) -> set[str]:
        """The machines whose attempt in flight (in the state before ``results`` is folded in)
        has its result in ``results``: what they ran has landed."""
        out: set[str] = set()
        for t in self.state.tasks.values():
            for a in t.attempts:
                if a.outcome != "running" or a.ended_at is not None:
                    continue
                r = results.get((t.task_id, a.n))
                if r is not None and (r.task_id, r.attempt, r.machine_key) == (
                        t.task_id, a.n, a.machine_key):
                    out.add(a.machine_key)
        return out

    def _awaits_handoff(self, key: str) -> bool:
        """Machine ``key`` is live and still ``running`` in the state with no attempt in flight:
        its result landed, but no status read since said it is idle (the worker PUTs that just
        after the result), so the decision core cannot hand it a task yet. (A machine the
        poll found booted joins the hand-off keys for one hand-off tick: :meth:`_poll_results`.)"""
        m = self.state.machines.get(key)
        if m is None or m.ended_at is not None or m.phase is not MachinePhase.running:
            return False
        return not any(
            a.machine_key == key and a.outcome == "running" and a.ended_at is None
            for t in self.state.tasks.values() for a in t.attempts
        )

    def _handoff_tick(
        self, fresh: Mapping[tuple[str, int], ResultRecord | None], due: float
    ) -> None:
        """A tick between scheduled ones, run when a result has landed (R38) or a booting machine's
        status now reads ready: the machine that delivered it gets its next task now -- and the
        one that booted its first -- not on the next scheduled tick.

        It reads R2 only -- nothing more for the results (``fresh``, the poll's reads), then the
        status of each machine that delivered one or still waits for its idle status, through
        the poll's short-limit client, until the scheduled tick is ``due`` or a read fails
        (one not read is no news) -- and never calls Vast. After a failed status read it folds
        what it read but decides and writes nothing: R2 is failing, and an assignment write
        goes through the loop's client (it needs a definite outcome), which a hung store would
        hold for up to its full bound. A write that fails ends the tick's writes. It
        verifies results with the same bounded checks as a scheduled tick, waiting for them
        only until ``due`` (a check still running then goes on in its thread and a later tick
        collects it).
        Its observation is a tick's whose listing could not be read (``instances_alive=None``,
        no billed price): the decision core then ends no machine on absence and still enforces
        deadlines. It decides with the offers the last scheduled tick holds (no search, no Vast
        call), so in optimise mode the machine that just went idle can still be released for an
        upgrade (R30): it is the slowest machine's idle moment, and a hand-off that handed it its
        next task without weighing one would spend that moment for good -- nearly every result
        is caught here, so the swap would almost never be made (Task 9, live). It does so only
        when that tick's listing was readable and the cache is fresh
        (:meth:`_handoff_offers`); else it decides with ``offers=None``, as the scheduled tick
        did. Of the actions,
        only those that need no Vast call are carried out -- assignments, extends and releases,
        each written to its machine at once, and an upgrade's ``Skip`` (the value ceiling or
        the per-model price guard kept a swap's offers out, Task 14) logged; a Rent (and a
        rent's ``Skip``), a Destroy or a StopAll is left to the next scheduled tick,
        which decides afresh from the listing (on its fixed schedule, late at most by the rest
        of a hand-off tick under way when it fell due). One ``now`` for the whole tick, as on a
        scheduled one; its decisions carry ``tick: handoff``. The state and decisions are saved
        locally and the manifest updated; their R2 mirrors wait for the scheduled tick (the
        decision log is sent whole each time).

        The statuses read here are not let to say that status reads work *this tick* for the
        next scheduled tick (``status_read_at``, the decision core's ``store_ok``): that tick's
        silence verdicts rest on its own reads, as before. Nor is the tick an observation for
        the loop-gap accounting: ``observed_at`` is left as the scheduled tick set it, so a
        loop absence is credited to every machine's silence, lease and boot clock from the
        last scheduled tick, as before. For the same reason it does not run when the loop has
        been away (``observed_at`` over ``LOOP_GAP_ALLOWANCE_TICKS`` ticks old: scheduled
        ticks failed): its fold would credit that absence and the scheduled tick credit it
        again."""
        if (self.state.stopped_reason is not None or self._live_stop is not None
                or self._stop_requested() is not None):
            return  # the scheduled tick carries the stop (a live run's goal or fault too)
        now = self.now()
        last = self.state.observed_at
        if last is not None and (
                (now - last).total_seconds() > LOOP_GAP_ALLOWANCE_TICKS * self.dspec.tick_s):
            return  # the loop was away: the scheduled tick credits the absence, once
        self._handoff = True
        tick_at = self.clock()
        statuses: dict[str, MachineStatus | None] = {}
        try:
            self._written = set()
            delivered = self._delivered(fresh)
            self._check_cap_s = due - self.clock()
            results, verified = self._read_results(now, fresh=fresh)
            # read after the results (and their checks): the worker PUTs "idle" just after
            # the result JSON, so the later read is the likelier to see it
            keys = sorted(k for k in delivered | self._handoff_keys
                          if k in self.state.machines and self.state.machines[k].ended_at is None)
            failures = self._status_read_failures
            for k in keys:
                if self.clock() >= due:
                    break  # the scheduled tick reads every status
                statuses[k] = self._read_status(k, fs=self.poll_fs)
                if self._status_read_failures > failures:
                    break  # R2 is failing: read no more, and write nothing (below)
            store_failing = self._status_read_failures > failures
            read_at = {k: self.state.machines[k].status_read_at for k in statuses}
            obs = Observation(statuses=statuses, results=results, verified=verified,
                              instances_alive=None)
            before = self.state
            self.state = apply_observation(self.state, obs, self.dspec, now)
            self._note_superseded(before, now)
            self._note_gpus(before, now)
            self._note_boots(before, statuses)
            self._note_slow_hosts(before)
            machines = dict(self.state.machines)
            for k, at in read_at.items():
                machines[k] = machines[k].model_copy(update={"status_read_at": at})
            self.state = self.state.model_copy(update={"machines": machines, "observed_at": last})
            self._note_rates(statuses)
            self._keep_verified()
            if self._local_stop is None and self._live_stop is None and not store_failing:
                actions = decide(self.dspec, self.state, self._handoff_offers(), now,
                                 in_task_rates=self._in_task_rates(), priors=self.priors,
                                 traits=self._traits)
                if not any(isinstance(a, StopAll) for a in actions):
                    told: set[str] = set()
                    for action in actions:
                        if isinstance(action, (Assign, Extend, Release)):
                            self._apply(action, now)
                            told.add(action.machine_key)
                            if isinstance(action, Assign) and action.machine_key not in (
                                    self._written):
                                break  # its write failed: no more writes on this tick
                        elif isinstance(action, Skip) and action.stage == "upgrade":
                            # what the price guards kept out of an upgrade: this tick could
                            # have released for it (a rent's is the scheduled tick's to log)
                            self._apply(action, now)
                    else:
                        self._write_assignments(now, only=told, stop_at_failure=True)
            self._handoff_keys = {k for k in keys if self._awaits_handoff(k)}
            self._persist(now, mirror=False)
        finally:
            self._handoff = False
            self._check_cap_s = None
            self._log_tick("handoff", tick_at, len(statuses))

    def _verify_wait(self) -> float:
        """How long (real time) a tick waits for the checks it starts. A hand-off tick waits
        at most until the scheduled tick is due."""
        if self._verify_wait_s is not None:
            wait = self._verify_wait_s
        else:
            wait = min(VERIFY_BUDGET_MAX_S, self.spec.lease_s / 5)
        if self._check_cap_s is not None:
            wait = min(wait, max(0.0, self._check_cap_s))
        return wait

    def _run_checks(self, queue: list[tuple[tuple[str, int], ResultRecord]]) -> None:
        """Start checks for the results in ``queue`` that have none, at most
        :data:`MAX_CHECKS` running at once, and wait up to :meth:`_verify_wait` (real time)
        for the ones *this tick* started, starting more as slots free. Checks from earlier
        ticks are only polled: one slow result must not make every tick wait out the budget
        (decide would read the gaps as a loop that stalled)."""
        todo = [(rkey, r) for rkey, r in queue if rkey not in self._checks]
        end = time.monotonic() + self._verify_wait()
        mine: list[_Check] = []
        while True:
            running = [c for c in self._checks.values() if c.thread.is_alive()]
            while todo and len(running) < MAX_CHECKS:
                rkey, r = todo.pop(0)
                check = self._start_check(rkey, r)
                running.append(check)
                mine.append(check)
            waiting = [c for c in mine if c.thread.is_alive()]
            left = end - time.monotonic()
            if not waiting or left <= 0 or self._live_wake.is_set():
                return  # (a live run's goal or fault: its stop comes first)
            waiting[0].thread.join(min(left, 0.02))

    def _start_check(self, rkey: tuple[str, int], r: ResultRecord) -> _Check:
        self._undecided_since.setdefault(rkey, self.clock())
        staging = (self.job_dir / ".staging"
                   / f"{_safe_dir(r.task_id)}-{r.attempt}-{uuid.uuid4().hex[:8]}")
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                box["value"] = self._verify(r, staging)
            except BaseException as e:  # noqa: BLE001 — reported by the tick that collects it
                box["error"] = e

        t = threading.Thread(target=run, name="lab-fleet-check", daemon=True)
        check = _Check(staging=staging, thread=t, box=box)
        self._checks[rkey] = check
        t.start()
        return check

    def _reap_abandoned(self) -> None:
        """Remove the staging of abandoned checks once their threads are done."""
        alive = []
        for c in self._abandoned:
            if c.thread.is_alive():
                alive.append(c)
            else:
                shutil.rmtree(c.staging, ignore_errors=True)
        self._abandoned = alive

    def _verify(self, r: ResultRecord, staging: Path) -> _Outcome:
        """One result's check (in its own thread): the archive streamed to disk and capped at
        what its record lists (:func:`_tar_cap`), its listed files extracted and hashed, then
        the verifier. A wrong result is the machine's; a failure here is not."""
        tar_path = staging / "result.tar.gz"

        def drop(out: _Outcome) -> _Outcome:
            shutil.rmtree(staging, ignore_errors=True)
            return out

        try:
            got = self.fs.fetch_result_tar(r.task_id, r.attempt, tar_path,
                                           max_bytes=_tar_cap(r))
        except ObjectTooLarge:
            return drop(_Outcome(False, cause=(
                f"its archive is larger than the {len(r.files)} file(s) its record lists "
                f"({_tar_cap(r):,} bytes at most)")))
        except Exception as e:  # noqa: BLE001 — R2 or this disk: decide later
            return drop(_Outcome(None, cause=f"downloading it failed: {_err(e)}"))
        if got is None:  # the worker writes the tar before the JSON: a JSON without it is wrong
            return drop(_Outcome(False, cause="its record has no archive"))
        files = staging / "files"
        try:
            _extract_listed(tar_path, files, r.files)
        except OSError as e:
            return drop(_Outcome(None, cause=f"extracting it failed here: {_err(e)}"))
        except Exception as e:  # noqa: BLE001 — a corrupt or hostile archive is a wrong result
            return drop(_Outcome(False, cause=f"its archive is unreadable: {_err(e)}"))
        tar_path.unlink(missing_ok=True)
        try:
            ok = _files_match(files, r)
        except OSError as e:
            return drop(_Outcome(None, cause=f"hashing it failed here: {_err(e)}"))
        if not ok:
            return drop(_Outcome(False, cause="a file does not match its sha256"))
        # R-P4: a live run's messages in the archive, read before the verifier runs
        live = self._archive_live(files, r) if self.live is not None else None
        if self._verifier is not None:
            try:
                answer = self._verifier(files)
            except Exception as e:  # noqa: BLE001 — the verifier's fault, not the machine's
                return drop(_Outcome(None, cause=f"verifier raised: {_err(e)}",
                                     local_fault=True, live=live))
            if not isinstance(answer, bool):  # a forgotten ``return`` is None: not a "no"
                return drop(_Outcome(
                    None, cause=f"verifier returned {type(answer).__name__}, not a bool",
                    local_fault=True, live=live))
            if not answer:
                return drop(_Outcome(False, cause="the verifier rejected it", live=live))
        return _Outcome(True, files=files, live=live)

    def _keep_verified(self) -> None:
        """Move each verified result whose attempt is now ``ok`` into ``tasks/<task_id>/`` and
        drop the rest. A move that fails leaves the result where it is, to be moved by a later
        tick: it may be the only copy of what the run paid for."""
        for (tid, n), files in list(self._verified_dirs.items()):
            task = self.state.tasks.get(tid)
            ok = task is not None and any(a.n == n and a.outcome == "ok" for a in task.attempts)
            if ok:
                try:
                    self._move_into_tasks(tid, files)
                except _Stranded as s:
                    if s.where is None:
                        _log(f"the verified output of {tid} is no longer in {files} "
                             f"({_err(s.cause)}): there is nothing left to move")
                        del self._verified_dirs[(tid, n)]
                        continue
                    _log(f"keeping the verified output of {tid} failed ({_err(s.cause)}): it "
                         f"is in {s.where} and is moved again next tick")
                    self._verified_dirs[(tid, n)] = s.where
                    continue
            self._drop_staging(files)
            del self._verified_dirs[(tid, n)]

    def _drop_staging(self, files: Path) -> None:
        """Remove a result's staging (its check's directory), or ``files`` itself when it no
        longer lives there -- never the directory a stranded output was found in."""
        if files.parent.parent == self.job_dir / ".staging":
            shutil.rmtree(files.parent, ignore_errors=True)
        elif files.name.startswith("."):  # a stranded ``.<task>.incoming-…`` beside tasks/
            shutil.rmtree(files, ignore_errors=True)

    def _move_into_tasks(self, tid: str, files: Path) -> None:
        """``files`` → ``tasks/<dir>/`` by renames: first beside it, then swapped in, so neither
        the new output nor an existing one is ever lost half-way. On failure the output is put
        back where it was if it can be; :class:`_Stranded` names where it really is."""
        if not files.exists():
            raise _Stranded(None, FileNotFoundError(f"{files} does not exist"))
        dest = self.job_dir / TASKS_DIR / _safe_dir(tid)
        tag = uuid.uuid4().hex[:8]
        incoming = dest.parent / f".{dest.name}.incoming-{tag}"
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(files), str(incoming))
        except OSError as e:
            raise _Stranded(_first_existing(files, incoming), e) from e
        old = None
        try:
            if dest.exists():
                old = dest.parent / f".{dest.name}.old-{tag}"
                os.rename(dest, old)
            os.rename(incoming, dest)
        except OSError as e:
            if old is not None and old.exists() and not dest.exists():
                try:
                    os.rename(old, dest)
                except OSError as e2:
                    _log(f"the earlier output of {tid} could not be put back ({_err(e2)}): it "
                         f"is in {old}")
            try:
                shutil.move(str(incoming), str(files))  # back where it was
            except OSError:
                pass  # it stays in ``incoming``, which _Stranded names
            raise _Stranded(_first_existing(files, incoming), e) from e
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)

    # -- offers --------------------------------------------------------------------------------
    def _handoff_offers(self) -> list[Offer] | None:
        """The offers a hand-off tick decides with: the cache, only when the last scheduled
        tick's listing was readable (that tick decided on the cache too) and the cache is at
        most ``OFFER_REFRESH_S + tick_s`` old -- the oldest a healthy loop lets it get between
        two scheduled ticks. Else ``None``, as that scheduled tick had. During a listing outage
        the cache is no longer refreshed, and an upgrade released on it would free a slot no
        tick can rent into (review, fix round 1: a working machine was released on a 105 s
        old cache, and the cache was reused until it was 855 s old)."""
        if not self._listing_readable or self._offers is None or self._offers_at is None:
            return None
        if self.clock() - self._offers_at > OFFER_REFRESH_S + self.dspec.tick_s:
            return None
        return self._watched(self._offers)  # the last scheduled tick's Salad gate: no read

    # -- the Salad gate (spec 7.4) -------------------------------------------------------------
    def _salad_watch_reason(self, now: datetime) -> str | None:
        """Why no fleet watcher covers this run's Salad machines now -- read from its heartbeat
        (one R2 GET) and judged by :func:`~lab.fleet.providers.salad.watcher_covers` against the
        run's bucket and pinned Salad org and project -- or ``None``. A heartbeat that cannot be
        read is a reason, never cover."""
        try:
            raw = self.fs.r2.get_bytes(WATCHER_HEARTBEAT_KEY, max_bytes=HOST_JSON_MAX_BYTES)
        except Exception as e:  # noqa: BLE001 — unreadable: not covered
            return f"the fleet watcher heartbeat could not be read ({_err(e)})"
        hb: Any = None
        if raw is not None:
            try:
                hb = json.loads(raw)
            except ValueError:
                return "the fleet watcher heartbeat is unreadable (not JSON)"
            if not isinstance(hb, dict):
                return "the fleet watcher heartbeat is unreadable (not a JSON object)"
        return watcher_covers(hb, now=now, bucket=self.fs.r2.bucket,
                              salad_org=self.spec.salad_org or "",
                              salad_project=self.spec.salad_project or "")

    def _check_salad_watch(self, now: datetime) -> None:
        """Spec 7.4: Salad's offers are ranked only while a fleet watcher covers the run --
        nothing on a Salad box can end its own billing, so one is rented only while something
        other than this loop would end it. Read once per scheduled tick (never on a hand-off
        tick, which keeps this verdict); a cause is recorded as a ``skip`` decision when it
        first appears (or changes), and the watcher's return once. Machines already rented
        are unaffected: their controller is alive."""
        why = self._salad_watch_reason(now)
        self._salad_unwatched = why
        if why is None:
            if self._salad_noted is not None:
                self._note(now, "Salad offers are ranked again: a fresh fleet watcher heartbeat "
                                "covers this run")
            self._salad_noted = None
            return
        shape = re.sub(r"\d+", "N", why)
        if shape != self._salad_noted:
            self._salad_noted = shape
            self._note(now, f"Salad offers left out until a fleet watcher covers this run: {why}")

    def _watched(self, offers: Sequence[Offer]) -> list[Offer]:
        """``offers`` less those of a provider whose rentals the last scheduled tick could not
        list (R24 per provider: a create there whose outcome is unknown could never be adopted
        or confirmed gone), and less Salad's while no fleet watcher covers the run (the last
        check's verdict)."""
        out = [o for o in offers if o.provider not in self._unlisted]
        if self._salad_unwatched is None:
            return out
        return [o for o in out if o.provider != "salad"]

    def _note_unlisted(self, unread: Mapping[str, str], now: datetime) -> None:
        """Keep the providers this scheduled tick could not list while it could list others
        (``unread``) for :meth:`_watched`, and record a ``skip`` decision when that set
        changes: which are left out and why, or that every provider lists again. Never called
        on a listing unreadable as a whole (no offer is taken then), so a Vast-only run never
        records one."""
        before = set(self._unlisted)
        self._unlisted = dict(unread)
        if set(unread) == before:
            return
        if unread:
            self._note(now, "offers left out on " + ", ".join(
                f"{provider_title(n)} (this run's rentals there could not be listed: "
                f"{why[:200]})" for n, why in sorted(unread.items()))
                + ": no rent there until it lists again; its machines are no news meanwhile, "
                  "never gone")
        else:
            self._note(now, "every provider of the run lists again: "
                            + ", ".join(provider_title(n) for n in sorted(before))
                            + " offers are taken again")

    def _current_offers(self, now: datetime) -> list[Offer] | None:
        """The cached offers, refreshed at most every :data:`OFFER_REFRESH_S` while there is
        pending work; ``None`` when a refresh failed (nothing is rented then) -- and for
        :data:`OFFER_REFRESH_S` after it, with no new search: a failed search counts against
        the refresh interval like any other (final review: it was retried every tick while
        Vast was down). The cache stays dropped meanwhile, so a hand-off tick decides with no
        offers either (:meth:`_handoff_offers`).

        A refresh searches each provider still rentable (``spec.providers`` less
        ``stopped_providers``) in turn. One whose search fails is logged and leaves out only
        its own offers (Review Focus 1: RunPod down must not stop a run Vast can serve); the
        refresh has failed only when every one of them did. With none left rentable there is
        nothing to search: no offers, which is not "unreadable".

        Salad's offers are left out of what is returned unless a fleet watcher covers the run,
        as the scheduled tick last read it (:meth:`_check_salad_watch`). The cache keeps them: a
        watcher that comes back lets them in at once."""
        pending = any(t.state is TaskState.pending for t in self.state.tasks.values())
        failed = self._search_failed_at
        if pending and failed is not None and self.clock() - failed < OFFER_REFRESH_S:
            return None
        stale = self._offers_at is None or self.clock() - self._offers_at >= OFFER_REFRESH_S
        if pending and stale:
            rentable = [n for n in self.spec.providers if n not in self.state.stopped_providers]
            found: list[Offer] = []
            errors: list[str] = []
            for name in rentable:
                provider = self.providers[name]
                try:
                    found.extend(provider.search(
                        gpu_names=self.dspec.accelerators,
                        disk_gb=self.spec.disk_gb,
                        dead=self.memo,
                        min_cuda=_min_cuda(self.spec.image),
                        price_bands=(OPTIMISE_PRICE_BANDS
                                     if self.spec.mode is FleetMode.optimize else 1),
                        max_s=OFFER_SEARCH_MAX_S,
                    ))
                    _log(f"offer search{self._on(name)}: " + "; ".join(provider.last_search))
                except Exception as e:  # noqa: BLE001 — that provider unreadable: its offers out
                    _log(f"offer search{self._on(name)} failed: {_err(e)}")
                    errors.append(f"{_err(e)}" if self._vast_only else f"{name}: {_err(e)}")
            if rentable and len(errors) == len(rentable):  # every provider unreadable
                self._unserved_cause = f"the offer search failed ({'; '.join(errors)})"
                self._offers, self._offers_at = None, None
                self._search_failed_at = self.clock()
                return None
            self._offers = hostmemo.mark_offers(found, self.host_memo)
            self._offers_at = self.clock()
            self._search_failed_at = None
            if not rentable:
                self._unserved_cause = "every provider of the run is stopped (" + "; ".join(
                    f"{n}: {why}" for n, why in sorted(self.state.stopped_providers.items())
                ) + ")"
            elif not self._offers:
                self._unserved_cause = (
                    "the offer search matched nothing for "
                    f"{', '.join(self.dspec.accelerators or ['any GPU'])}"
                    + (f" (search failed: {'; '.join(errors)})" if errors else "")
                )
            if not self._offers and rentable and not self._offers_empty_noted:
                self._offers_empty_noted = True
                self._note(
                    now,
                    "no rentable offer matches "
                    f"{', '.join(self.dspec.accelerators or ['any GPU'])} (single GPU, "
                    f"reliability >= 0.95, disk >= {self.spec.disk_gb} GB, bandwidth <= "
                    "$0.02/GB): waiting for one",
                )
            elif self._offers:
                self._offers_empty_noted = False
        if self._offers is None:
            return []
        offers = self._watched(self._offers)
        if self._offers and not offers and self._unlisted:
            self._unserved_cause = "the offers on " + ", ".join(
                f"{provider_title(n)} are left out (this run's rentals there could not be "
                f"listed: {why[:200]})" for n, why in sorted(self._unlisted.items()))
        elif self._offers and not offers and self._salad_unwatched is not None:
            self._unserved_cause = f"Salad's offers are left out ({self._salad_unwatched})"
        return offers

    def _unserved_stop(self) -> _Stop | None:
        """R26: the stop for a run that has had work pending and no machine alive or committed
        for ``no_offer_timeout_s`` of loop time (an offer search that matches nothing, offers
        that all refuse, onstarts that cannot be built); ``None`` until then."""
        pending = any(
            t.task_id not in self.state.tasks
            or self.state.tasks[t.task_id].state is TaskState.pending
            for t in self.spec.tasks
        )
        live = any(m.ended_at is None for m in self.state.machines.values())
        if live or not pending:
            self._unserved_since = None
            self._unserved_cause = ""  # a cause belongs to the stretch it was found in
            return None
        if self._unserved_since is None:
            self._unserved_since = self.clock()
            return None
        if self.clock() - self._unserved_since < self.no_offer_timeout_s:
            return None
        cause = self._unserved_cause or "nothing could be rented"
        return _Stop(
            JobState.failed, f"no matching offers for {_dur(self.no_offer_timeout_s)} ({cause})"
        )

    def _drop_offer(self, offer: Offer) -> None:
        if self._offers is not None:
            self._offers = [o for o in self._offers if o.offer_id != offer.offer_id]

    # -- acting --------------------------------------------------------------------------------
    def _apply(self, action: Action, now: datetime) -> None:
        if isinstance(action, StopAll):
            self.state = apply_action(self.dspec, self.state, action, now)
            self._record(now, "stop_all", None, action.reason)
            _log(f"stopping: {action.reason}")
        elif isinstance(action, Destroy):
            m = self.state.machines[action.machine_key]
            if action.strike:
                self._strike(m)
            outcome: Literal["confirmed", "failed", "unknown"] = (
                self._destroy(m.provider, m.instance_id) if m.instance_id is not None
                else "unknown"
            )
            self.state = apply_action(
                self.dspec, self.state, action, now, destroy_outcome=outcome
            )
            self._record(
                now, "destroy", action.machine_key,
                f"{action.reason} -> destroy {outcome}", _destroy_numbers(m, action),
            )
        elif isinstance(action, Release):
            if action.strike:
                self._strike(self.state.machines[action.machine_key])
            self.state = apply_action(self.dspec, self.state, action, now)
            self._record(now, "release", action.machine_key, action.reason,
                         {**action.numbers, "strike": float(action.strike)})
        elif isinstance(action, Extend):
            self.state = apply_action(self.dspec, self.state, action, now)
            self._record(now, "extend", action.machine_key, action.reason,
                         {"add_usd": action.add_usd})
        elif isinstance(action, Assign):
            self._assign(action, now)
        elif isinstance(action, Rent):
            self._rent(action, now)
        elif isinstance(action, Skip):
            # a choice not made (optimise mode's price guards, Task 14): one line, no call
            self._record(now, "skip", None, action.reason, action.numbers)

    def _strike(self, m: MachineRecord) -> None:
        """A strike on the physical host in ``DeadHostMemo``, keyed by the machine's provider
        (advisory; never raises). The host is read from this tick's listing while the instance
        still exists, else from the offer it was rented from; a machine with no host (a
        provider that sells by type) strikes nothing. Nor does a dead launch whose last status
        read raised (a store outage): it may have come up unseen, so neither its dead-host
        strike nor its slow-host mark is proved (review round 2). A later read that works
        clears that (:meth:`_read_status`)."""
        if m.ready_at is None and m.key in self._status_failed_keys:
            _log(f"not striking {m.key}'s host: never seen ready, but its status was unreadable "
                 "at times, so that is not proved")
            return
        try:
            inst = self._rows.get(m.instance_id) if m.instance_id is not None else None
            listed = inst.host_id if inst is not None and inst.provider == m.provider else None
            host = listed if listed is not None else m.host_id
            if host is not None:
                self.memo.record(machine_key(m.provider, host))
                if m.ready_at is None:  # a dead launch: the slowest boot of all
                    hostmemo.mark_slow_once(self.host_memo, m.provider, host)
        except Exception as e:  # noqa: BLE001 — a memo is advice: never a failed tick
            _log(f"striking {m.key}'s host failed (the strike is advisory): {_err(e)}")

    def _assign(self, action: Assign, now: datetime) -> None:
        m = self.state.machines[action.machine_key]
        assignment = self._assignment(m, now, run=(action.task_id, action.attempt))
        try:
            self.fs.write_assignment(m.key, assignment)
        except Exception as e:  # noqa: BLE001 — never apply an Assign the worker cannot see
            self._record(
                now, "skip", m.key,
                f"not assigned: writing {action.task_id} attempt {action.attempt} for {m.key} "
                f"failed ({_err(e)}); retried next tick",
            )
            return
        self._written.add(m.key)
        if self._live_snap is not None:  # before the state the pass thread reads has it
            self._live_baseline[(action.task_id, action.attempt)] = self._live_snap.version
        self.state = apply_action(self.dspec, self.state, action, now)
        self._record(now, "assign", m.key, action.reason,
                     {**action.numbers, "attempt": float(action.attempt)})

    def _rent(self, action: Rent, now: datetime) -> None:
        # a cancel or a signal, or a live run's goal or fault, that came after this tick decided
        stop = self._stop_requested() or self._live_stop_now()
        if stop is not None:
            self._record(now, "skip", None, f"not renting: {stop.reason}")
            return
        index = self.state.next_machine_index
        key = f"m{index:02d}"
        offer = action.offer
        provider = self.providers.get(offer.provider)
        if provider is None or offer.provider in self.state.stopped_providers:
            # stopped earlier this tick (a rent decided on the same offers), or never built
            why = self.state.stopped_providers.get(offer.provider, "the run has no client for it")
            self._drop_offer(offer)
            self._record(now, "skip", None, f"not renting offer {offer.offer_id}: "
                         f"{provider_title(offer.provider)} is stopped for this run ({why})")
            return
        # A refusal the provider can give before anything is sent (Salad: a held class, the
        # quota used up) comes first: nothing is built or uploaded for it (review M-2).
        precheck = getattr(provider, "precheck", None)
        early: RentResult | None = precheck(offer) if callable(precheck) else None
        if early is not None:
            self._rent_outcome(action, offer, key, self.state, early, now)
            return
        # What the state will hold if the outcome is unknown: its deadline is the box's own.
        pending = apply_action(self.dspec, self.state, action, now, rent_unknown=True,
                               traits=self._traits)
        try:
            boot = self._boot(offer.provider, key, self._worker_deadline(pending.machines[key]))
        except Exception as e:  # noqa: BLE001 — nothing was sent: nothing can exist
            self._drop_offer(offer)
            self._unserved_cause = f"the onstart could not be built ({_err(e)})"
            self._record(now, "skip", key, f"not renting offer {offer.offer_id}: the onstart "
                         f"could not be built ({_err(e)})")
            return
        if boot.fetch_url is not None:
            try:  # the machine fetches it at boot: it must be there before the create
                self.fs.write_boot(key, boot.script)
            except Exception as e:  # noqa: BLE001 — nothing was sent: nothing can exist
                self._drop_offer(offer)
                self._unserved_cause = f"a boot script could not be uploaded ({_err(e)})"
                self._record(now, "skip", key, f"not renting offer {offer.offer_id}: its boot "
                             f"script could not be uploaded to R2 ({_err(e)})")
                return
        before = self.state
        # Written ahead: from the moment the call is sent a rental may exist and bill.
        self.state = pending
        self._save_state_local()
        result = provider.rent(
            offer,
            label=fleet_label(self.run_id, index, project=self.spec.project),
            image=self.spec.image,
            disk_gb=self.spec.disk_gb,
            boot=boot,
        )
        self._rent_outcome(action, offer, key, before, result, now)

    def _rent_outcome(self, action: Rent, offer: Offer, key: str, before: FleetState,
                      result: RentResult, now: datetime) -> None:
        """Fold rent ``result`` for ``action`` into the state (``before``: the state before
        the rent was written ahead) and record it."""
        numbers = {
            **action.numbers,  # optimise mode's figures (fixed mode has none)
            **_id_numbers("offer_id", offer.offer_id), "dph": offer.dph_total,
            "slice_usd": action.slice_usd, **_offer_numbers(offer),
        }
        if result.instance_id is not None:
            self.state = apply_action(
                self.dspec, before, action, now, instance_id=result.instance_id,
                traits=self._traits,
            )
            numbers.update(_id_numbers("instance_id", result.instance_id))
            self._record(now, "rent", key, f"{action.reason} -> instance {result.instance_id}",
                         numbers)
            _log(f"{key} rented on {provider_title(offer.provider)}: {_offer_quality(offer)}")
        elif result.refused:
            # Nothing created: the slice is released. Only the provider's refusal of the offer
            # itself (on Vast a 4xx other than 429) keeps it out for the rest of the run; a rate
            # limit, or a refusal with no status, leaves it to come back at the next search
            # (fail open).
            self.state = apply_action(self.dspec, before, action, now,
                                      offer_refused=result.offer_refused, traits=self._traits)
            self._drop_offer(offer)
            if result.status == 410:  # gone: other runs rank it last for a while (hostmemo)
                hostmemo.record_gone_offer(self.host_memo, offer.provider, offer.offer_id)
            self._unserved_cause = (
                f"every offer tried was refused (last: offer {offer.offer_id}: {result.error})"
            )
            after = (
                "never chosen again in this run" if result.offer_refused
                else "a rate limit (429): the offer stays eligible" if result.rate_limited
                else "no HTTP status to judge the offer by: it stays eligible"
            )
            self._record(now, "rent", key, f"{action.reason} -> refused by "
                         f"{provider_title(offer.provider)}, nothing created ({result.error}); "
                         f"{after}",
                         {**numbers, "http_status": float(result.status)}
                         if result.status is not None else numbers)
        else:
            self._drop_offer(offer)
            self._record(
                now, "rent", key,
                f"{action.reason} -> outcome unknown ({result.error}): its slice stays "
                "committed until the label sweep finds the rental or two listings show nothing",
                numbers,
            )
        if result.stop_provider:
            self._stop_provider(offer.provider, result.stop_provider, now)

    def _stop_provider(self, name: str, reason: str, now: datetime) -> None:
        """Rent nothing more on provider ``name`` in this run (it said why: out of balance, an
        account cap): it leaves the rentable set -- in the state, so a restart keeps it -- and
        its offers leave the cache. Its machines are still listed, worked and destroyed."""
        if name in self.state.stopped_providers:
            return
        why = scrub(redact(reason))[:300]  # a provider's own text: as an error's (_err)
        self.state = self.state.model_copy(update={
            "stopped_providers": {**self.state.stopped_providers, name: why}})
        if self._offers is not None:
            self._offers = [o for o in self._offers if o.provider != name]
        self._note(now, f"provider {name} stopped for this run: {why}. Nothing more is rented "
                        f"on {provider_title(name)}; its machines are still watched and "
                        "destroyed")

    def _renew_leases(self, now: datetime) -> None:
        """Move each live machine's lease to ``now + traits.lease_s`` on a provider that has
        one (RunPod's ``stopAt``; Vast has none): the provider stops a machine whose lease runs
        out, the backstop for a loop that has gone. Scheduled ticks only -- a hand-off tick
        calls no provider -- and not for a machine being released or a run stopping: those
        keep the lease they have. A renewal that fails is logged, never fatal: the next tick
        tries again, inside the lease left. Called after the tick's state is persisted."""
        for key, m in sorted(self.state.machines.items()):
            if m.ended_at is not None or m.instance_id is None:
                continue
            if m.phase is MachinePhase.releasing:
                continue
            provider = self.providers.get(m.provider)
            lease = provider.traits.lease_s if provider is not None else None
            if provider is None or lease is None:
                continue
            try:
                ok = provider.renew(m.instance_id, now + timedelta(seconds=lease))
            except Exception as e:  # noqa: BLE001 — the lease left is the margin
                _log(f"renewing {key}'s lease on {provider_title(m.provider)} failed: {_err(e)}")
                continue
            if not ok:
                _log(f"renewing {key}'s lease on {provider_title(m.provider)} was not "
                     "confirmed: the next tick tries again")

    # -- what machines are told ----------------------------------------------------------------
    @property
    def _life_cap_s(self) -> float:
        """The longest a machine may live: ``max_run_s``, within its URLs' life."""
        return float(min(self.spec.max_run_s, R2_URL_MAX_S - URL_SLACK_S))

    @property
    def _url_ttl_s(self) -> int:
        """Every pre-signed URL outlives the machine that holds it (whose life is capped)."""
        return int(min(R2_URL_MAX_S, self._life_cap_s + URL_SLACK_S))

    def _worker_deadline(self, m: MachineRecord) -> datetime:
        """The deadline a machine is told: its slice's, never past its capped life."""
        cap = datetime.fromtimestamp(
            m.rented_at.timestamp() + self._life_cap_s, tz=timezone.utc
        )
        return min(m.deadline_at, cap)

    def _boot(self, provider: str, key: str, deadline: datetime) -> BootPayload:
        """What machine ``key`` boots with on ``provider`` (:func:`lab.fleet.boot.payload_for`).
        On a provider that fetches its script (Salad), ``fetch_url`` is a pre-signed GET of
        ``fs.boot_key(key)``, where :meth:`_rent` uploads the script before the create. Every
        URL outlives the machine's capped life."""
        ttl = self._url_ttl_s
        args = worker_args(
            machine_key=key,
            assign_url=self.fs.presign_get(self.fs.assign_key(key), ttl),
            status_url=self.fs.presign_put(self.fs.status_key(key), ttl),
            deadline_epoch=deadline.timestamp(),
            deadman_s=float(self.spec.deadman_s),
            run_id=self.run_id,
        )
        fetch = self.fs.presign_get(self.fs.boot_key(key), ttl) if fetches(provider) else None
        return payload_for(provider, worker_url=self.fs.presign_get(self.fs.worker_key(), ttl),
                           worker_args=args, fetch_url=fetch)

    def _task(self, task_id: str) -> FleetTask:
        return next(t for t in self.spec.tasks if t.task_id == task_id)

    def _assignment(
        self,
        m: MachineRecord,
        now: datetime,
        *,
        run: tuple[str, int] | None = None,
        release: bool = False,
    ) -> Assignment:
        """Machine ``m``'s instruction: ``release``, ``run`` (``run``: the task and attempt —
        the same object keys on every re-issue, freshly signed) or ``idle``. ``seq`` and
        ``loop_heartbeat_at`` move forward on every write: the worker's dead-man runs on the
        heartbeat, its watchdog on ``deadline_at``."""
        ttl = self._url_ttl_s
        task: FleetTask | None = None
        tar_url = json_url = None
        live: dict[str, Any] = {}
        if run is not None and not release:
            task = self._task(run[0])
            tar_url = self.fs.presign_put(self.fs.result_tar_key(*run), ttl)
            json_url = self.fs.presign_put(self.fs.result_json_key(*run), ttl)
            if self.live is not None:  # spec 3.9: the state's GET, this attempt's outbox PUT
                live = {
                    "live_state_url": self.fs.presign_get(self.fs.live_state_key(), ttl),
                    "live_outbox_put_url": self.fs.presign_put(
                        self.fs.live_outbox_key(*run), ttl),
                    "live_poll_s": self.spec.live_poll_s,
                }
        return Assignment(
            seq=int(now.timestamp() * 1000),
            action="release" if release else "run" if task is not None else "idle",
            task=task,
            attempt=run[1] if task is not None and run is not None else None,
            result_tar_put_url=tar_url,
            result_json_put_url=json_url,
            bundle_url=self.fs.presign_get(self.fs.bundle_key(), ttl),
            command=task_command(self.spec.command),
            uv_project=self.spec.uv_project,
            cycles_metric=self.spec.cycles_metric,
            task_timeout_s=self.spec.task_timeout_s,
            loop_heartbeat_at=self.now(),
            deadline_at=self._worker_deadline(m),
            **live,
        )

    def _in_flight(self, key: str) -> tuple[str, int] | None:
        runs = [
            (a.started_at, t.task_id, a.n)
            for t in self.state.tasks.values()
            for a in t.attempts
            if a.machine_key == key and a.outcome == "running"
        ]
        if not runs:
            return None
        _, tid, n = max(runs)
        return tid, n

    def _note_rates(self, statuses: Mapping[str, MachineStatus | None]) -> None:
        """Keep the in-task rate each status read this tick carries, with the attempt it
        names (a status without a rate leaves the last one in place)."""
        for key, s in statuses.items():
            if (s is not None and s.rate_cps is not None and s.task_id is not None
                    and s.attempt is not None):
                self._rates[key] = ((s.task_id, s.attempt), s.rate_cps)

    def _in_task_rates(self) -> dict[str, float]:
        """Optimise mode's provisional rates for ``decide``: each live machine's latest in-task
        rate, only while it names the attempt that machine is running now -- a rate of a task it
        has finished is not one of the task it runs. Empty in fixed mode."""
        if self.spec.mode is not FleetMode.optimize:
            return {}
        out: dict[str, float] = {}
        for key, (run, rate) in sorted(self._rates.items()):
            m = self.state.machines.get(key)
            if m is not None and m.ended_at is None and self._in_flight(key) == run:
                out[key] = rate
        return out

    def _write_assignments(
        self, now: datetime, *, only: set[str] | None = None, stop_at_failure: bool = False
    ) -> None:
        """Every live machine's assignment, every tick (those an Assign wrote this tick
        excepted): ``release`` once it is ending, else its running task, else ``idle``.
        ``only`` (a hand-off tick): just these machines'; ``stop_at_failure`` (a hand-off
        tick): one after another, and no more writes after one fails -- the scheduled tick
        rewrites them all. Otherwise the writes go :attr:`io_workers` at once (each was ~1.5 s
        live, one after another the largest part of a tick); a failed one is logged and the
        next tick writes it again."""
        todo: list[tuple[str, Assignment]] = []
        for key, m in sorted(self.state.machines.items()):
            if m.ended_at is not None or key in self._written:
                continue
            if only is not None and key not in only:
                continue
            release = m.phase is MachinePhase.releasing or self.state.stopped_reason is not None
            run = None if release else self._in_flight(key)
            todo.append((key, self._assignment(m, now, run=run, release=release)))
        if stop_at_failure:
            for key, a in todo:
                try:
                    self.fs.write_assignment(key, a)
                    self._written.add(key)
                except Exception as e:  # noqa: BLE001 — the scheduled tick writes it again
                    _log(f"writing {key}'s assignment failed: {_err(e)}")
                    return
            return

        def write(item: tuple[str, Assignment]) -> Exception | None:
            try:
                self.fs.write_assignment(*item)
            except Exception as e:  # noqa: BLE001 — the worker's dead-man covers a lasting gap
                return e
            return None

        for (key, _a), err in zip(todo, self._gather(write, todo), strict=True):
            if err is None:
                self._written.add(key)
            else:
                _log(f"writing {key}'s assignment failed: {_err(err)}")

    # -- persistence ---------------------------------------------------------------------------
    def _save_state_local(self) -> None:
        atomic_write_text(self.job_dir / STATE_FILE, self.state.model_dump_json())

    def _runtime(self, cur: JobManifest, now: datetime) -> FleetRuntime:
        tail = self.spec.billing_tail_s
        tasks = self.state.tasks.values()
        live = [m for m in self.state.machines.values() if m.ended_at is None]
        update: dict[str, Any] = {
            "tasks_total": len(self.spec.tasks),
            "tasks_verified": sum(t.state is TaskState.verified for t in tasks),
            "tasks_failed": sum(t.state is TaskState.failed for t in tasks),
            "cycles_verified": self.state.verified_cycles(),
            "spent_usd": self.state.spent_usd(now, billing_tail_s=tail),
            "committed_usd": self.state.committed_usd(now, billing_tail_s=tail),
            "machines_live": len(live),
            "machines_total": len(self.state.machines),
            "loop_pid": self.pid,
            "loop_heartbeat_at": now,
            "stopped_reason": self.state.stopped_reason,
            "projected_total_usd": (
                projected_total(self.dspec, self.state, now, in_task_rates=self._in_task_rates())
                if self.spec.mode is FleetMode.optimize else None
            ),
            # Per provider only for a run that names any but Vast alone: a Vast-only run's
            # manifest keeps the shape it always had (FleetRuntime leaves an empty one out).
            "providers": (
                {} if self.spec.providers == ["vast"]
                else self.state.by_provider(self.spec.providers, now, billing_tail_s=tail)
            ),
        }
        if self._live_snap is not None:  # a static run's manifest has no live block (3.8)
            update["live"] = self._live_snap.runtime
        return (cur.fleet or FleetRuntime()).model_copy(update=update)

    def _persist(self, now: datetime, *, mirror: bool = True) -> None:
        """State and decisions to disk and R2, and the manifest's ``fleet`` figures. A failed
        R2 write is reported and retried next tick (the whole local file is sent each time).
        ``mirror=False`` (a hand-off tick): the R2 copies wait for the next scheduled tick.
        The two R2 copies are written at once (:meth:`_gather`). The decisions file is read
        back inside the guarded write: a local read that fails is reported and retried like a
        failed upload, never a failed tick -- and never, inside :meth:`_finalize`, the end of
        its teardown rounds (review, fix round 1)."""
        self._save_state_local()
        path = self.job_dir / DECISIONS_FILE
        if self._decisions:
            with path.open("a") as f:
                for d in self._decisions:
                    f.write(d.to_line() + "\n")
            self._decisions = []
            self._decisions_dirty = True
        if mirror:
            state = self.state
            writes: list[tuple[str, Callable[[], None]]] = [
                ("state", lambda: self.fs.write_state(state))]
            if self._decisions_dirty:
                writes.append(("decisions", lambda: self.fs.r2.put_text(
                    self.fs.decisions_key(), path.read_text())))
            # spec 3.7: a live run's files, mirrored when they moved (callbacks on success)
            on_ok: dict[str, Callable[[], None]] = {}
            if self.live is not None and self._live_snap is not None:
                self._live_mirrors(self._live_snap, writes, on_ok)

            def write(item: tuple[str, Callable[[], None]]) -> Exception | None:
                try:
                    item[1]()
                except Exception as e:  # noqa: BLE001 — reported; the next tick sends it again
                    return e
                return None

            for (what, _w), err in zip(writes, self._gather(write, writes), strict=True):
                if err is not None:
                    _log(f"writing the {what} to R2 failed: {_err(err)}")
                elif what == "decisions":
                    self._decisions_dirty = False
                elif what in on_ok:
                    on_ok[what]()
        try:
            self.jobs.update_manifest(
                self.run_id, only_if_active=True,
                fields_from=lambda cur: {"fleet": self._runtime(cur, now)},
            )
        except Exception as e:  # noqa: BLE001
            _log(f"updating the manifest failed: {_err(e)}")

    def _live_mirrors(self, snap: _LiveSnap, writes: list[tuple[str, Callable[[], None]]],
                      on_ok: dict[str, Callable[[], None]]) -> None:
        """A scheduled tick's live R2 writes (spec 3.7; review, fix round 1): the log chunks
        that gained lines (:meth:`_live_log_chunks`) -- never the whole log -- and
        ``referee.json`` when the version moved and :data:`LIVE_REFEREE_MIRROR_S` have passed
        since its last write, or, at the end, whenever it changed."""
        live = self.live
        assert live is not None
        text = snap.referee_json
        due = (snap.version != self._live_referee_version and (
            self._live_referee_at is None
            or self.clock() - self._live_referee_at >= LIVE_REFEREE_MIRROR_S))
        if due or (self._live_closed and text != self._live_referee_mirrored):
            writes.append(("live referee", functools.partial(self.fs.write_live_referee, text)))

            def referee_ok(version: int = snap.version) -> None:
                self._live_referee_version, self._live_referee_mirrored = version, text
                self._live_referee_at = self.clock()

            on_ok["live referee"] = referee_ok
        for idx, start, end in self._live_log_chunks(snap.lines):
            what = f"live log chunk {idx}"
            body = "".join(f"{ln}\n" for ln in live.log_slice(start, end))
            writes.append((what, functools.partial(
                self.fs.r2.put_text, self.fs.live_log_chunk_key(idx), body)))

            def chunk_ok(idx: int = idx, end: int = end) -> None:
                self._log_mirrored[idx] = end

            on_ok[what] = chunk_ok

    # -- ending --------------------------------------------------------------------------------
    def _finalize(self, stop: _Stop | None, now: datetime, *, waited: bool = True) -> None:
        """Destroy every rental of the run on every provider, confirm it by listing them all,
        and record one verdict.

        ``waited``: the stopping tick already sent its destroys, so the first re-list waits
        :data:`TEARDOWN_SPACING_S` for the listings (Vast's lags) to catch up. A live run's
        pass thread is halted first and joined only after the teardown rounds
        (:meth:`_live_final`)."""
        self._halt_live_thread(join=False)
        if self.state.stopped_reason is None:
            reason = stop.reason if stop is not None else "stopped"
            self.state = apply_action(self.dspec, self.state, StopAll(reason), now)
            self._record(now, "stop_all", None, reason)
        outcomes: dict[Id, str] = {}
        remaining: list[Id] | None = None
        errors: list[str] = []
        # providers left out of the last listing read that were never rented on in this run:
        # they hold nothing of it, so they do not keep the verdict from being confirmed
        idle_unread: dict[str, str] = {}
        rounds = 0
        empty_reads = 0
        if not self._ever_rented():
            remaining = []
            via = LOOP_NOTHING_RENTED_VIA
        else:
            via = LOOP_TEARDOWN_VIA
            if waited:
                self.teardown_sleep(TEARDOWN_SPACING_S)
            while True:
                now = self.now()
                self._written = set()
                listed, unread = self._list()
                # R24 per provider: one that cannot be listed while it may hold a machine of
                # the run keeps the verdict from being confirmed; one never rented on holds
                # nothing of it
                blind = sorted(n for n in unread if self._rented_on(n))
                idle_unread = ({n: why for n, why in unread.items() if n not in blind}
                               if listed is not None else {})
                if listed is not None:
                    listed.sort(key=lambda i: id_sort_key(i.instance_id))
                    self.state = apply_observation(
                        self.state,
                        Observation(
                            statuses={}, results={}, verified={},
                            instances_alive={i.instance_id for i in listed},
                            instance_keys={i.instance_id: self._key_of(i.label) for i in listed},
                            unread_providers=frozenset(unread),
                        ),
                        self.dspec, now,
                    )
                    if blind:
                        errors.append("the listing on " + ", ".join(
                            provider_title(n) for n in blind) + " was unreadable")
                else:
                    errors.append("the listing was unreadable")
                ids = ([i.instance_id for i in listed]
                       if listed is not None and not blind else None)
                newest = max((m.rented_at for m in self.state.machines.values()), default=None)
                settled = newest is None or (now - newest).total_seconds() >= NEW_RENTAL_GRACE_S
                if ids is not None and not ids and settled:
                    # A machine whose destroy reply was lost is still open after one empty
                    # listing; the decision core closes it (billing tail counted) on the second
                    # readable listing without it -- so read once more before the verdict.
                    empty_reads += 1
                    still_open = any(m.ended_at is None for m in self.state.machines.values())
                    if not still_open or empty_reads >= UNLISTED_READS_TO_END:
                        remaining = []
                        break
                    self._persist(now)
                    self.teardown_sleep(TEARDOWN_SPACING_S)
                    continue
                if ids:
                    empty_reads = 0
                if rounds >= TEARDOWN_ROUNDS:
                    remaining = ids
                    break
                rounds += 1
                # what is listed, each on its own provider; with no readable listing, every
                # machine the state holds open -- and on a provider that could not be listed,
                # every machine the state holds open there
                targets: list[tuple[str, Id]] = []
                if listed is not None:
                    targets = [(i.provider, i.instance_id) for i in listed]
                    extra = [(m.provider, m.instance_id) for m in self.state.machines.values()
                             if m.ended_at is None and m.instance_id is not None
                             and m.provider in unread]
                    targets += sorted(extra, key=lambda t: id_sort_key(t[1]))
                else:
                    for m in self.state.machines.values():
                        if m.ended_at is None and m.instance_id is not None:
                            targets.append((m.provider, m.instance_id))
                    targets.sort(key=lambda t: id_sort_key(t[1]))
                for provider, iid in targets:
                    outcome = self._destroy(provider, iid)
                    outcomes[iid] = outcome
                    holder = next(
                        (m for m in self.state.machines.values() if m.instance_id == iid), None
                    )
                    if holder is not None and holder.ended_at is None:
                        self.state = apply_action(
                            self.dspec, self.state,
                            Destroy(holder.key, reason="teardown round"), now,
                            destroy_outcome=outcome,
                        )
                    self._record(
                        now, "destroy", holder.key if holder else f"instance {iid}",
                        f"teardown round {rounds}/{TEARDOWN_ROUNDS}: instance {iid} still "
                        f"listed -> destroy {outcome}",
                        _id_numbers("instance_id", iid),
                    )
                self._write_assignments(now)
                self._persist(now)
                self.teardown_sleep(TEARDOWN_SPACING_S)
        verdict = teardown_verdict(outcomes, remaining)
        detail: dict[str, Any] = {
            "status": verdict,
            "via": via,
            "rounds": rounds,
            "outcomes": {str(k): v for k, v in sorted(outcomes.items(),
                                                       key=lambda kv: id_sort_key(kv[0]))},
            "remaining": remaining,
        }
        if errors:
            detail["errors"] = errors[-3:]
        if idle_unread:
            detail["unlisted_never_rented"] = {
                n: f"could not be listed ({why[:200]}), but was never rented on in this run: "
                   "it holds nothing of it" for n, why in sorted(idle_unread.items())}
        self._keep_verified()
        stop = self._live_final(stop)
        self._record_end(stop, verdict, detail)
        self._clean_staging()
        self._remember_rates()

    def _remember_rates(self) -> None:
        """Task 15, both modes: record this run's measured per-model rates for the next run of
        its workload (lab.fleet.priors), once its state and manifest are final and written.
        Advisory: whatever it does, the run's status, end reason, teardown and times are
        already recorded and are not touched."""
        why: list[str] = []
        try:
            ok = record_run(self.spec, self.state, self.now(), why=why)
        except Exception as e:  # noqa: BLE001 — record_run never raises; a stand-in might
            _log(f"fleet priors: this run's rates were not recorded ({_err(e)})")
            return
        reason = why[-1] if why else "no reason given"
        _log(f"fleet priors: {reason}" if ok
             else f"fleet priors: this run's rates were not recorded: {reason}")

    def _clean_staging(self) -> None:
        """Remove the run's staging, except verified outputs whose move into ``tasks/`` kept
        failing: those are the only local copy, and are reported instead."""
        staging = self.job_dir / ".staging"
        keep = {f.parent for f in self._verified_dirs.values() if f.parent.parent == staging}
        if not staging.is_dir():
            return
        for child in staging.iterdir():
            if child not in keep:
                shutil.rmtree(child, ignore_errors=True)
        for files in self._verified_dirs.values():
            _log(f"a verified output could not be moved into {TASKS_DIR}/: it is kept in {files}")
        if not keep:
            shutil.rmtree(staging, ignore_errors=True)

    def _record_end(self, stop: _Stop | None, verdict: str, detail: dict[str, Any]) -> None:
        now = self.now()
        total = len(self.spec.tasks)
        verified = sum(
            self.state.tasks[t.task_id].state is TaskState.verified
            for t in self.spec.tasks if t.task_id in self.state.tasks
        )
        why = self.state.stopped_reason or (stop.reason if stop else "stopped")
        live_end = self._live_end(stop, verified, total) if self.live is not None else None
        if live_end is not None:
            status, end_reason = live_end
        elif verified == total:
            status, end_reason = JobState.succeeded, f"all {total} tasks verified"
        elif stop is not None and stop.status is not None:
            status, end_reason = stop.status, f"{stop.reason}: {verified}/{total} tasks verified"
        else:
            head = _headline(why)
            status = JobState.failed
            end_reason = f"{head}: {verified}/{total} tasks verified" + (
                f" ({why})" if head != why else ""
            )
        self._persist(now)
        if stop is not None and stop.status is None:
            _log(f"run already ended elsewhere; teardown {verdict}: {detail}")
            return
        try:
            self.jobs.update_manifest(
                self.run_id,
                only_if_active=True,
                fields_from=lambda cur: {"fleet": self._runtime(cur, now)},
                status=status,
                ended_at=now,
                end_reason=end_reason[:300],
                teardown_status=verdict,
                teardown_detail=detail,
            )
        except Exception as e:  # noqa: BLE001
            _log(f"recording the run's end failed: {_err(e)}")
        if verdict != TEARDOWN_CONFIRMED:
            where = ", ".join(provider_title(n) for n in self.spec.providers)
            _log(f"teardown {verdict}: machines may still be billing — verify on {where} and "
                 f"run `lab reconcile` ({detail})")
        _log(f"run {self.run_id} {status.value}: {end_reason}; teardown {verdict}")

    def _refuse(self, reason: str, now: datetime) -> None:
        """Startup refused after the state was loaded: end the run without renting."""
        if self._ever_rented():
            self._finalize(_Stop(JobState.failed, reason), now, waited=False)
        else:
            self._end_unstarted(reason, rented=False)

    def _end_unstarted(self, reason: str, *, rented: bool) -> None:
        """End a run the loop never rented for (``rented``: it may have, and cannot tell). With
        nothing rented the ``end_reason`` leads with :data:`NEVER_STARTED_PREFIX` (R27): the run
        measured nothing, and the evaluation harness reads it so."""
        verdict = "unknown" if rented else TEARDOWN_CONFIRMED
        detail = {"status": verdict,
                  "via": LOOP_UNNAMED_VIA if rented else LOOP_NOTHING_RENTED_VIA}
        end_reason = reason if rented else f"{NEVER_STARTED_PREFIX}: {reason}"
        try:
            self.jobs.update_manifest(
                self.run_id, only_if_active=True, status=JobState.failed,
                ended_at=self.now(), end_reason=scrub(redact(end_reason))[:300],
                teardown_status=verdict, teardown_detail=detail,
            )
        except Exception as e:  # noqa: BLE001
            _log(f"recording the refusal failed: {_err(e)}")


def run_loop(
    run_id: str,
    *,
    home: Path,
    repo: Path,
    store: FleetStore,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    providers: ProviderSet | None = None,
    vast: VastFleet | None = None,
    max_ticks: int | None = None,
    wall: Callable[[], float] = time.time,
    memo: DeadHostMemo | None = None,
    teardown_sleep: Callable[[float], None] | None = None,
    verify_wait_s: float | None = None,
    undecided_max_s: float = UNDECIDED_MAX_S,
    no_offer_timeout_s: float = NO_OFFER_TIMEOUT_S,
    result_poll_s: float | None = RESULT_POLL_S,
    poll_store: FleetStore | None = None,
    io_workers: int = 1,
    live_store: FleetStore | None = None,
    live_timer: LiveTimer | None = None,
    host_memo: DeadHostMemo | None = None,
) -> None:
    """Run fleet run ``run_id`` to its end (see the module docstring).

    ``providers``: the provider clients by name (every one the run's spec names must be there);
    ``vast=`` is the same as ``providers={"vast": vast}``. Exactly one of the two.
    ``clock`` is an elapsed-time clock (:func:`elapsed_clock` in production), ``wall`` the wall
    clock read once at start. ``max_ticks`` (tests) returns after that many ticks *without*
    ending the run. ``memo`` defaults to the job store's ``DeadHostMemo``. ``teardown_sleep``
    (default ``sleep``) spaces the teardown rounds: the process passes one a signal cannot cut
    short, since a signal is exactly what starts a teardown. ``verify_wait_s`` (default
    ``min(60 s, lease/5)``) is how long a tick waits for result checks in flight;
    ``undecided_max_s`` and ``no_offer_timeout_s`` bound a result that cannot be decided and a
    run that can rent nothing (R26). ``result_poll_s`` (default :data:`RESULT_POLL_S`; ``None``
    turns hand-off ticks off) is how often results are polled between ticks (R38);
    ``poll_store`` (default ``store``) is the store those polls read through -- in production
    one whose client has short limits (:func:`_poll_r2_store`). ``io_workers`` is how many R2
    calls a tick makes at once: :func:`main` passes :data:`R2_IO_WORKERS` (or
    :data:`IO_WORKERS_ENV`'s value); the default, 1, is
    one call after another, which is what a simulation that advances one shared clock inside
    each call models (its calls would race on that clock and add up). ``live_store`` (default
    ``poll_store``) is a live run's pass thread's own client, ``live_timer`` (default real time,
    :class:`LiveTimer`) how its threads wait. ``host_memo`` (default: the user-global one,
    :func:`lab.fleet.hostmemo.open_memo`) is the cross-run slow-host and gone-offer memo."""
    FleetLoop(
        run_id, home=home, repo=repo, providers=providers, vast=vast, store=store, clock=clock,
        sleep=sleep, wall=wall, memo=memo, max_ticks=max_ticks, teardown_sleep=teardown_sleep,
        verify_wait_s=verify_wait_s, undecided_max_s=undecided_max_s,
        no_offer_timeout_s=no_offer_timeout_s, result_poll_s=result_poll_s,
        poll_store=poll_store, io_workers=io_workers, live_store=live_store,
        live_timer=live_timer, host_memo=host_memo,
    ).run()


# ------------------------------------------------------------------------------- the process


def _loop_vast_client() -> Any:
    """The SDK client for the loop: built through ``skypilot._get_vast_client`` (the seam the
    test suite guards), one attempt per request (a retried create can be answered "offer gone"
    by the rental its first attempt made, which would read as a refusal), a bounded timeout."""
    from lab.backends import skypilot

    client = skypilot._get_vast_client()
    http = getattr(client, "client", None)
    if http is not None:
        if hasattr(http, "retry"):
            http.retry = 1
        if hasattr(http, "timeout"):
            http.timeout = VAST_CALL_TIMEOUT_S
    return client


def loop_vast_fleet(*, interruptible: bool = False, unverified: bool = False) -> VastFleet:
    """The loop's Vast provider -- and ``build_providers``' default for ``"vast"``: the client of
    :func:`_loop_vast_client` (one attempt per request), every call bounded by
    :data:`VAST_CALL_BOUND_S`; bidding on interruptible offers when the run's spec says so
    (``vast_interruptible``), and searching unverified hosts too (``vast_unverified``). Its
    calls are spaced machine-wide through the pace file (:func:`lab.fleet.vast.vast_pace_path`),
    so loops side by side keep Vast's 2 s between them too."""
    return VastFleet(BoundedClient(_loop_vast_client(), VAST_CALL_BOUND_S),
                     interruptible=interruptible, unverified=unverified,
                     pace=PaceFile(vast_pace_path(), log=_log))


def _bounded_r2_store(connect_s: int, read_s: int, attempts: int,
                      io_workers: int = R2_IO_WORKERS) -> R2Store | None:
    """The run's R2 store, every call bounded by these limits, its connection pool sized for
    ``io_workers`` calls at once plus the result checks. ``None`` when R2 is not
    configured."""
    from botocore.config import Config  # type: ignore[import-untyped]

    from lab import storage

    if not storage.r2_enabled():
        return None
    return storage.R2Store.from_env(config=Config(
        connect_timeout=connect_s,
        read_timeout=read_s,
        retries={"total_max_attempts": attempts, "mode": "standard"},
        # a tick's concurrent calls and the result checks share the client's pool
        max_pool_connections=io_workers + MAX_CHECKS + 2,
    ))


def _loop_r2_store(io_workers: int = R2_IO_WORKERS) -> R2Store | None:
    """The run's R2 store with every call bounded (connect 10 s, read 30 s, 2 retries): a slow
    bucket must not stretch a tick past the lease. ``None`` when R2 is not configured."""
    return _bounded_r2_store(R2_CONNECT_TIMEOUT_S, R2_READ_TIMEOUT_S, R2_ATTEMPTS, io_workers)


def _poll_r2_store(io_workers: int = R2_IO_WORKERS) -> R2Store | None:
    """The R2 store of the result poll and a hand-off tick's status reads (R38): connect 3 s,
    read 5 s, one attempt. They are opportunistic, so a hung read must not hold the loop past
    a scheduled tick."""
    return _bounded_r2_store(POLL_R2_CONNECT_TIMEOUT_S, POLL_R2_READ_TIMEOUT_S, POLL_R2_ATTEMPTS,
                             io_workers)


def _client_spec(home: Path, run_id: str, r2: R2Store) -> FleetSpec | None:
    """The run's spec as the process reads it to build its clients -- the local copy, else
    the bucket's -- or ``None`` when neither can be read (the loop's own read then says why)."""
    fs = FleetStore(r2, run_id)
    reads: tuple[Callable[[], str | None], ...] = (
        lambda: (JobStore(home).job_dir(run_id) / SPEC_FILE).read_text(),
        lambda: fs.r2.get_text(fs.spec_key()),
    )
    for read in reads:
        try:
            text = read()
            if text is not None:
                return FleetSpec.model_validate_json(text)
        except Exception:  # noqa: BLE001 — the loop's own read of the spec says why
            continue
    return None


def _spec_providers(home: Path, run_id: str, r2: R2Store) -> tuple[list[str], str]:
    """The providers the run's spec names, and the priority it rents Salad at -- read as the
    loop reads its spec: the local copy, else the bucket's. A spec that cannot be read here
    names Vast alone: the loop then refuses to start on it, as it always did."""
    spec = _client_spec(home, run_id, r2)
    return (list(spec.providers), spec.salad_priority) if spec is not None else (["vast"], "batch")


def _on_signal(signum: int, frame: FrameType | None) -> None:
    _SIGNALS.append(signal.Signals(signum).name)


def _sleep_unless_signalled(seconds: float) -> None:
    end = time.monotonic() + seconds
    while not _SIGNALS:
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(1.0, left))


class SettingError(ValueError):
    """A loop setting from the environment that cannot be used; the text names the variable."""


def io_workers_from_env(environ: Mapping[str, str] | None = None) -> int:
    """:data:`IO_WORKERS_ENV` as a number of R2 calls at once: :data:`R2_IO_WORKERS` when unset
    or blank, else a whole number from 1 to :data:`IO_WORKERS_MAX`; anything else raises
    :class:`SettingError` naming the variable."""
    env = os.environ if environ is None else environ
    raw = (env.get(IO_WORKERS_ENV) or "").strip()
    if not raw:
        return R2_IO_WORKERS
    n = int(raw) if raw.isascii() and raw.isdigit() else None
    if n is None or not 1 <= n <= IO_WORKERS_MAX:
        raise SettingError(f"{IO_WORKERS_ENV} must be a whole number from 1 to "
                           f"{IO_WORKERS_MAX}, not {raw[:40]!r}")
    return n


def main(argv: list[str] | None = None) -> int:
    """``python -m lab.fleet.loop <run_id>``: the job store from ``$LAB_FLEET_HOME`` (else
    ``./runs``), the repo = the cwd. ``$LAB_FLEET_IO_WORKERS`` (:func:`io_workers_from_env`)
    sets how many R2 calls it makes at once."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m lab.fleet.loop <run_id>", file=sys.stderr)
        return 2
    run_id = args[0]
    home = Path(os.environ.get(HOME_ENV) or Path.cwd() / "runs")
    repo = Path.cwd()
    _SIGNALS.clear()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _on_signal)
    from lab.env import load_lab_env

    try:
        load_lab_env(repo)  # first: the repo's .env may set the loop's own settings too
        io_workers = io_workers_from_env()
        r2 = _loop_r2_store(io_workers)
        if r2 is None:
            raise RuntimeError("R2 is not configured (LAB_R2_ENDPOINT and credentials)")
        poll_r2 = _poll_r2_store(io_workers)
        live_r2 = _poll_r2_store(io_workers)  # a live run's pass thread: its own client and pool
        # A spec that cannot be read here names Vast alone: the loop then refuses to start on
        # it. R19: Salad on the run's pinned org and project (a conflict with SALAD_ORG/
        # SALAD_PROJECT raises here: the run never starts); none pinned, the loop refuses it.
        spec = _client_spec(home, run_id, r2)
        providers = build_providers(
            list(spec.providers) if spec is not None else ["vast"],
            salad_priority=spec.salad_priority if spec is not None else "batch",
            salad_org=spec.salad_org if spec is not None else None,
            salad_project=spec.salad_project if spec is not None else None,
            vast_interruptible=spec.vast_interruptible if spec is not None else False,
            vast_unverified=spec.vast_unverified if spec is not None else False)
    except Exception as e:  # noqa: BLE001 — nothing rented yet: end the run, say why
        _log(f"fleet loop could not start: {_err(e)}")
        loop = FleetLoop(
            run_id, home=home, repo=repo, providers={}, store=None,  # type: ignore[arg-type]
            clock=elapsed_clock, sleep=time.sleep, wall=time.time, memo=None, max_ticks=None,
        )
        why = (str(e) if isinstance(e, SettingError)
               else f"its clients could not be built: {_err(e)}")
        loop._end_unstarted(why, rented=(loop.job_dir / STATE_FILE).exists())
        return 1
    try:
        run_loop(
            run_id, home=home, repo=repo, providers=providers, store=FleetStore(r2, run_id),
            poll_store=FleetStore(poll_r2, run_id) if poll_r2 is not None else None,
            live_store=FleetStore(live_r2, run_id) if live_r2 is not None else None,
            clock=elapsed_clock, sleep=_sleep_unless_signalled, wall=time.time,
            teardown_sleep=time.sleep, io_workers=io_workers,
        )
    except (Exception, KeyboardInterrupt) as e:  # never let Python print it raw: no redaction
        # the run stays active, so the backend's own cleanup ends it ("fleet loop died")
        _log(f"fleet loop crashed: {_err(e)}\n" + traceback.format_exc())
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
