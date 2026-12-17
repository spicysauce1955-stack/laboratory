"""Pure fleet decisions: what to rent, hand out, extend, release or destroy, under a hard budget.

No IO and no clock. Each tick the loop reads the world, folds it in with
:func:`apply_observation`, asks :func:`decide`, carries out each action and records what happened
with :func:`apply_action`. Every function returns a new state and leaves its input untouched, and
the same inputs always give the same actions in the same order.

**Money (ruling R10).** A live machine commits its ``slice_usd``, which pays for its run up to
``deadline_at`` *plus* Vast's billing tail (1-4.3 min measured after a rental is deleted;
``spec.billing_tail_s`` reserves 5). An ended machine commits what it cost, tail included. Slices
are only ever cut from the uncommitted budget (one running total per tick, extends before
rents), so no Rent or Extend takes ``committed_usd(now)`` past the budget. Only evidence that
money was already spent past a slice can: an observed overrun, or a machine taken for gone that
is listed again -- and then the run stops. The deadline is derived from the slice at the *billed* price once the
listing shows it (ruling R4): a box billing above its offer ends sooner instead of overspending.

**Ending is observed, never assumed (Review Focus #2).** A machine is ended only when two
readable listings in a row do not show its instance (one can be a partial listing), or one does
after a destroy the API confirmed. A destroy or release that has not been confirmed that way
leaves it live: its slice stays committed and the destroy is retried every tick. An ended
machine whose instance is listed again is live again and is destroyed. Its end time is taken as
``min(seen gone, deadline)``, because the worker's own watchdog ends the rental at the deadline
-- unless it was ever seen alive past that deadline (``overran_at``): then the watchdog has failed,
it commits what it would cost if deleted now for as long as it is not seen gone, and it ends
where it was seen gone.

**Silence.** A ready machine whose status has not changed for longer than the lease -- timed on
the loop's own clock from when it last saw the status change, never from the worker's
timestamps -- is silent: never extended or handed a task, and, when status reads work for some
machine this tick (so it is not a store-wide outage), destroyed and struck. Without that its
slice ends it. Attempt leases are timed the same way. Time the loop itself was away (asleep,
restarted, one slow tick: anything beyond ``LOOP_GAP_ALLOWANCE_TICKS`` between two
observations) never counts as silence or against a lease; those clocks move forward by it
instead. Deadlines and slices are never moved by a gap.

**Booting.** A machine that has never sent a ready status lives at most to the end of its boot
window: ``boot_allowance_s`` plus the destroy lead, wall time from its rental, which no loop gap
moves. Its first slice covers the window when the budget allows, and it is extended only up to
the window's end (a slice the budget cut short, or a billed price above the offer -- topped up by
as little as one second of its price, since that shortfall can be under a tick's worth), so a
box that boots slowly is not cut off before its allowance. A dead launch is paid for its window
when the loop ticks on time. It has no worker and so no watchdog: only the loop's destroy ends
it, and a loop slower than the destroy lead can leave it alive up to one interval minus the lead
past its window -- seen alive past its deadline, that is an observed overrun (R10), counted as
such. At its allowance in wall time, one whose slice ends inside the window is a dead launch and
is struck; one destroyed earlier because its slice (cut short by the budget) ran out is not
struck, since it never had its allowance. Its boot clock counts a loop gap in full until it is
``BOOT_GAP_GRACE_TICKS`` ticks short of the allowance and the rest as silence does: inside a
first slice longer than the window, the loop still gets a couple of reads after a gap (a failed
first read survives).

**Unknown creates.** A create call whose outcome is unknown keeps its slice committed under its
key until the loop's label sweep adopts the instance (:func:`adopt_instance`), two listings show
nothing it could be, or its deadline passes -- then it ends with its whole slice spent, and a
later find still goes through :func:`adopt_instance`.

**Optimise mode** (``FleetMode.optimize``) changes only what is rented, which idle machine
takes a task first, and adds one kind of Release; every rule above holds as in fixed mode, and
its Rents take their slices from the same running uncommitted total. Rates and projections come
from :mod:`lab.fleet.predict`; every Rent and value Release carries the figures it used in
``numbers`` (for ``Decision.numbers``). Each tick, with work pending and offers readable:

* **Opening spread** (nothing rented yet): the best-priced offer of each of the
  ``explore_models`` cheapest-per-hour GPU models (only ``spec.accelerators`` when given),
  while what is committed stays within ``budget x (1 - reserve_frac)``.
* **Rent by value**: offers of measured models, best predicted $ per cycle first, while the
  projected total *with* the offer (its boot included) stays within ``budget x (1 -
  reserve_frac)``, the remaining work at the planned fleet's rate takes longer than twice the
  median boot, and fewer than ``max_machines`` are live (and no more than the pending tasks
  booting machines will not take).
* **Exploration**: one unmeasured model at a time (none in the fleet is unmeasured), cheapest
  per hour first, only while the first slices of every exploration rental (the spread's
  included, ``MachineRecord.explore_usd``) stay within ``explore_frac x budget``, and only when
  the projection with its whole slice still fits.
* **Release worst value**: when the projected total exceeds the budget, machines are dropped
  from the plan worst forward $ per cycle first, for as long as each drop lowers the projection
  and until it fits; never the last machine with a rate. An idle one is released now (no task is
  lost); a busy one finishes its task first -- it is never handed another, and is released at
  the first tick it is idle and still the worst.
* **Hand-out**: the fastest idle machines take pending tasks first, so the slow ones are the
  ones left without a task (and released) near the end.
* **Never stalled**: with no working machine and tasks pending, one machine is rented whatever
  the projection says (best predicted value, else the cheapest offer) -- like a fixed fleet, the
  run works until the budget itself stops it rather than waiting at $0 forever.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal

from lab.fleet.model import DESTROY_LEAD_TICKS as DESTROY_LEAD_TICKS
from lab.fleet.model import (
    Attempt,
    FleetMode,
    FleetSpec,
    FleetState,
    MachinePhase,
    MachineRecord,
    MachineStatus,
    ResultRecord,
    TaskRecord,
    TaskState,
)
from lab.fleet.predict import (
    BASIS_CODE,
    Member,
    Prediction,
    Predictor,
    Projection,
    gpu_key,
    machine_usd_per_cycle,
    median_boot_s,
    project,
)
from lab.fleet.vast import Offer

# A rental shorter than this (after the billing tail) buys mostly boot: ~40 s warm, ~300 s cold.
# It also keeps a 1.6x billed-over-offer surprise from putting a fresh box's deadline before the
# first listing that reveals the billed price.
MIN_RUN_S = 300
# A deleted instance stays listed ~10-13 s (spike), so only a box listed more than this past its
# deadline is an observed overrun. The price is a blind window: listings come a tick apart, so a
# box whose watchdog and destroys all failed can live up to LISTING_LAG_S + tick_s - Vast's lag
# (~50 s at tick_s=30) past its deadline and still be charged only to the deadline. That comes
# out of the 300 s tail reserve, leaving ~250 s against the 258 s measured maximum tail: at
# worst ~8 s of its dph under-counted, once per such box. A smaller allowance would charge every
# box a watchdog ended on time to when it was seen gone (and stop full-budget runs on it).
LISTING_LAG_S = 30
# A just-created instance missing from the listing is not yet evidence that it is gone.
NEW_RENTAL_GRACE_S = 60
# A machine that fails or loses this many different tasks in a row (failures of tasks that also
# failed elsewhere excepted) is the host's fault.
HOST_FAILURE_LIMIT = 2
# Readable listings in a row without an instance before it is taken for gone (one can be partial).
UNLISTED_READS_TO_END = 2
# Time between two observations beyond this many ticks is the loop's absence (asleep, restarted,
# one slow tick): it is never counted as a machine's silence or an attempt's lease (boot time:
# see BOOT_GAP_GRACE_TICKS). Not a reset -- a loop slow on every tick still counts this much.
LOOP_GAP_ALLOWANCE_TICKS = 2
# DESTROY_LEAD_TICKS (lab.fleet.model, re-exported above): a box is destroyed this many ticks
# ahead of its deadline, so it is gone by it. A box not yet ready may live to its boot allowance
# plus this lead (its boot window) and no longer.
# After a loop gap a box not yet ready is left at least this many ticks of reads before its boot
# allowance runs out (one failed first read after the gap, and one to spare) -- never more. At
# most DESTROY_LEAD_TICKS: a box held this short of its allowance whose slice then runs out is
# still struck as a dead launch.
BOOT_GAP_GRACE_TICKS = 2


# -- actions -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rent:
    """Rent ``offer`` with ``slice_usd`` of the budget. ``explore``: optimise mode rents it to
    measure a model nothing has measured (its slice counts against the exploration allowance).
    ``numbers``: the figures the choice used, for ``Decision.numbers``."""

    offer: Offer
    slice_usd: float
    reason: str
    explore: bool = False
    numbers: Mapping[str, float] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class Release:
    """Tell the worker to end its own rental. ``strike`` asks the loop to strike the host's
    ``machine_id`` in ``DeadHostMemo`` (set once, on the first end request for a fault).
    ``numbers``: the figures a value release used, for ``Decision.numbers``."""

    machine_key: str
    reason: str
    strike: bool = False
    numbers: Mapping[str, float] = field(default_factory=dict, hash=False)


@dataclass(frozen=True)
class Destroy:
    """Destroy the rental by instance id now (dead launch, wrong answers, slice running out,
    an unconfirmed release or destroy, or a stopped run)."""

    machine_key: str
    reason: str
    strike: bool = False


@dataclass(frozen=True)
class Assign:
    """Hand ``task_id`` to an idle machine as attempt ``attempt`` (always a new number: the worker
    ignores a repeat of the same (task, attempt))."""

    machine_key: str
    task_id: str
    attempt: int
    reason: str


@dataclass(frozen=True)
class Extend:
    machine_key: str
    add_usd: float
    reason: str


@dataclass(frozen=True)
class StopAll:
    reason: str


Action = Rent | Release | Destroy | Assign | Extend | StopAll


@dataclass(frozen=True)
class Observation:
    """What the loop read this tick. A missing key or ``None`` value means "no news" (not there
    yet, or unreadable); ``instances_alive=None`` means the Vast listing was unreadable.
    ``billed_dph`` maps machine key to the ``dph_total`` the listing shows for its instance; the
    state keeps the highest reading, so a lower one never re-prices the past.
    ``instance_keys`` maps a listed instance to the machine key its label names (any other
    string for another run's label or none). With it, an instance this state cannot place stands
    only for the unknown rental its label names; one missing from the map, or no map (``None``,
    labels not read), could be any of them."""

    statuses: Mapping[str, MachineStatus | None]
    results: Mapping[tuple[str, int], ResultRecord | None]
    verified: Mapping[tuple[str, int], bool]
    instances_alive: Set[int] | None
    billed_dph: Mapping[str, float] = field(default_factory=dict)
    instance_keys: Mapping[int, str] | None = None


# -- small pure helpers --------------------------------------------------------------------------


def initial_state(spec: FleetSpec) -> FleetState:
    """A run's state before anything is rented: every task pending."""
    return FleetState(
        spec_digest=spec.digest(),
        tasks={
            t.task_id: TaskRecord(task_id=t.task_id, state=TaskState.pending) for t in spec.tasks
        },
    )


def _deadline(rented_at: datetime, slice_usd: float, dph: float, billing_tail_s: float) -> datetime:
    run_s = slice_usd / dph * 3600.0 - billing_tail_s
    # Floored to the microsecond, so a machine ended at its deadline never costs more than its
    # slice through rounding.
    return rented_at + timedelta(microseconds=math.floor(run_s * 1e6))


def slice_deadline(m: MachineRecord, billing_tail_s: float) -> datetime:
    """When ``m``'s slice runs out: ``rented_at + slice / dph - tail``, at the billed price once
    known, else the offer's (ruling R4). The tail is part of the slice, so the box must be gone
    by this time for its whole bill to fit the slice."""
    return _deadline(m.rented_at, m.slice_usd, m.dph, billing_tail_s)


def _lead_s(spec: FleetSpec) -> int:
    """Destroy this far ahead of a deadline, so the box is gone by it."""
    return DESTROY_LEAD_TICKS * spec.tick_s


def _boot_window_s(spec: FleetSpec) -> int:
    """How long after its rental a box not yet ready may live: its boot allowance, plus the lead
    a dead-launch destroy needs to land by then."""
    return spec.boot_allowance_s + _lead_s(spec)


def _min_slice_usd(dph: float, spec: FleetSpec) -> float:
    return dph * (spec.billing_tail_s + min(MIN_RUN_S, spec.slice_s)) / 3600.0


def rent_slice_usd(dph: float, spec: FleetSpec, uncommitted: float) -> float | None:
    """A new rental's slice: ``slice_s`` of run -- or its boot window, if longer, so a box that
    boots slowly is not cut off before its allowance -- plus the billing tail at ``dph``, capped
    by the uncommitted budget (a box not yet ready is topped up to its window later, as the budget
    allows); ``None`` when that cannot pay for the tail plus a minimum useful run."""
    run_s = max(spec.slice_s, _boot_window_s(spec))
    want = dph * (run_s + spec.billing_tail_s) / 3600.0
    got = min(want, uncommitted)
    return got if got >= _min_slice_usd(dph, spec) else None


def _secs(a: datetime, b: datetime) -> float:
    return (a - b).total_seconds()


def _attempts_on(st: FleetState, key: str) -> list[tuple[str, Attempt]]:
    return [(t.task_id, a) for t in st.tasks.values() for a in t.attempts if a.machine_key == key]


def _in_flight(a: Attempt) -> bool:
    """Running and no result uploaded yet: the machine is busy with it."""
    return a.outcome == "running" and a.ended_at is None


def _settle(task: TaskRecord, max_attempts: int) -> None:
    outcomes = [a.outcome for a in task.attempts]
    if "ok" in outcomes:
        task.state = TaskState.verified
    elif "running" in outcomes:
        task.state = TaskState.assigned
    elif len(task.attempts) >= max_attempts:
        task.state = TaskState.failed
    else:
        task.state = TaskState.pending


def _failed_on(st: FleetState) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for t in st.tasks.values():
        for a in t.attempts:
            if a.outcome == "failed":
                out.setdefault(t.task_id, set()).add(a.machine_key)
    return out


def _host_streak(st: FleetState, key: str, failed_on: dict[str, set[str]]) -> list[str]:
    """The distinct tasks ``key`` failed or lost in a row, oldest first. A failure of a task that
    also failed on another machine is skipped (the task's fault, not the host's); a lost attempt
    (lease expired, box gone) always counts -- losing tasks is what a broken host does."""
    events = sorted(
        (a.ended_at or a.started_at, tid, a.n, a.outcome)
        for tid, a in _attempts_on(st, key)
        if a.outcome in ("ok", "failed", "lost")
    )
    streak: list[str] = []
    for _, tid, _, outcome in events:
        if outcome == "ok":
            streak = []
        elif outcome == "failed" and failed_on.get(tid, set()) - {key}:
            continue
        elif tid not in streak:
            streak.append(tid)
    return streak


def _lose(a: Attempt, now: datetime) -> None:
    a.outcome = "lost"
    a.ended_at = a.ended_at or now


def _end(st: FleetState, m: MachineRecord, now: datetime, reason: str) -> None:
    """Take ``m`` for gone, as seen at ``now``. It is taken to have ended at its deadline (its
    watchdog's doing) or at ``now`` if sooner; at ``now`` once it has been seen alive past its
    deadline, since then nothing bounded it until it was seen gone. A listing up to
    ``LISTING_LAG_S`` after the deadline is Vast's lag, not life, so it moves nothing here."""
    if m.overran_at is not None:
        end = now
    else:
        end = max(m.rented_at, min(now, m.deadline_at))
    m.ended_at = end
    m.phase = MachinePhase.ended
    m.end_reason = m.end_reason or reason
    for _, a in _attempts_on(st, m.key):
        if _in_flight(a):
            _lose(a, now)


def _revive(m: MachineRecord, reason: str) -> None:
    """An ended machine shown alive again: live (its commitment back) and on its way out. Any
    earlier destroy verdict is void -- it did not end it."""
    m.ended_at = None
    m.phase = MachinePhase.releasing
    m.end_reason = reason
    m.unlisted_reads = 0
    m.destroy_outcome = None


# -- observation ---------------------------------------------------------------------------------


def apply_observation(
    state: FleetState, obs: Observation, spec: FleetSpec, now: datetime
) -> FleetState:
    """Fold one tick's reads into the state: results (ok/failed/wrong), wrong machines' unverified
    results redone, machines ended (only on a readable listing), overruns counted, phases from
    status, leases expired (lost), tasks settled, and each machine's derived numbers."""
    tail = spec.billing_tail_s
    st = state.model_copy(deep=True)
    cycles_of = {t.task_id: t.cycles for t in spec.tasks}

    # 0. the loop's own absence: time since its last observation beyond a normal tick moves every
    # silence and lease clock forward by as much, so only time it was ticking counts. Each moves
    # from no later than that last observation: a time set before the clock stepped back is
    # ahead of it, and moving it by the step's forward correction would count the step twice.
    prev = st.observed_at or now
    gap = max(0.0, _secs(now, prev) - LOOP_GAP_ALLOWANCE_TICKS * spec.tick_s)
    st.observed_at = now
    if gap > 0:
        shift = timedelta(seconds=gap)
        # The boot clock counts the gap in full up to BOOT_GAP_GRACE_TICKS short of the
        # allowance, and beyond that like silence: a gap postpones a dead launch a few ticks.
        boot_hold = spec.boot_allowance_s - BOOT_GAP_GRACE_TICKS * spec.tick_s
        for m in st.machines.values():
            if m.ended_at is not None:
                continue
            if m.heard_at is not None:
                m.heard_at = min(m.heard_at, prev) + shift
            if m.ready_at is None:
                booted = _secs(now, m.rented_at) - m.loop_gap_s
                m.loop_gap_s += booted - max(booted - gap, min(booted, boot_hold))
        for task in st.tasks.values():
            for a in task.attempts:
                if _in_flight(a):
                    a.heard_at = min(a.heard_at or a.started_at, prev) + shift

    # 1. results of attempts still running
    for task in st.tasks.values():
        for a in task.attempts:
            if a.outcome != "running":
                continue
            rkey = (task.task_id, a.n)
            r = obs.results.get(rkey)
            if r is None or (r.task_id, r.attempt, r.machine_key) != (*rkey, a.machine_key):
                continue
            a.ended_at = min(max(r.ended_at, a.started_at), now)
            a.exit_code = r.exit_code
            a.cycles = r.cycles if r.cycles is not None else cycles_of.get(task.task_id)
            verdict = obs.verified.get(rkey)
            if r.exit_code != 0:
                a.outcome = "failed"
            elif r.self_check == "failed" or verdict is False:
                a.outcome = "wrong"
            elif verdict is True:
                a.outcome = "ok"
            # else: uploaded, verification pending -- stays running with ended_at set

    # 2. a machine that returned a wrong answer: its other unverified results are redone
    condemned = {
        a.machine_key for t in st.tasks.values() for a in t.attempts if a.outcome == "wrong"
    }
    for task in st.tasks.values():
        for a in task.attempts:
            if a.outcome == "running" and a.machine_key in condemned:
                _lose(a, now)

    # 3. machines: billed price, listing (ended, revived, overrun), status, lease
    alive = obs.instances_alive
    known = {m.instance_id for m in st.machines.values() if m.instance_id is not None}
    unplaced = set(alive) - known if alive is not None else set()
    keys_of = obs.instance_keys
    for key in sorted(st.machines):
        m = st.machines[key]
        listed = None if alive is None or m.instance_id is None else m.instance_id in alive
        if m.ended_at is not None:
            if listed is not True:
                continue
            _revive(m, "reappeared in the listing after it was taken for gone")
        reading = obs.billed_dph.get(key)
        if reading is not None and reading > (m.billed_dph or 0.0):
            m.billed_dph = reading  # the highest reading: a lower one never re-prices the past
        m.deadline_at = slice_deadline(m, tail)
        s = obs.statuses.get(key)
        if s is not None and s.machine_key != key:
            s = None
        # Silence is measured on the loop's clock: when it last saw the status *change*. The
        # worker's timestamps are only compared with themselves -- its clock may be off by more
        # than a lease, and a first read (a new machine, a restarted loop) is never silence.
        changed = False
        if s is not None:
            m.status_read_at = now
            changed = m.heard_at is None or (s.heartbeat_at, s.seq_seen) != (
                m.last_heartbeat_at, m.last_seq_seen)
            if changed:
                m.heard_at = now
            m.last_heartbeat_at, m.last_seq_seen = s.heartbeat_at, s.seq_seen

        settled = _secs(now, m.rented_at) >= NEW_RENTAL_GRACE_S
        if listed is True:
            m.last_listed_at = now
            m.unlisted_reads = 0
            if m.overran_at is None and _secs(now, m.deadline_at) > LISTING_LAG_S:
                m.overran_at = now  # alive past its deadline: its watchdog did not end it
        elif listed is False and settled:
            m.unlisted_reads += 1
            if m.unlisted_reads >= UNLISTED_READS_TO_END or m.destroy_outcome == "confirmed":
                _end(st, m, now, f"instance no longer listed ({m.unlisted_reads} readable "
                     "listing(s) without it)")
                continue
        elif m.instance_id is None:
            # A create whose outcome is unknown: its instance can only be one this state cannot
            # place (and, labels read, one labelled for it), so a listing showing none counts
            # against it -- and its status proves it.
            could_be = any(
                keys_of is None or i not in keys_of or keys_of[i] == key for i in unplaced
            )
            if s is not None or could_be:
                m.unlisted_reads = 0
            elif alive is not None and settled:
                m.unlisted_reads += 1
                if m.unlisted_reads >= UNLISTED_READS_TO_END:
                    _end(st, m, now, "create outcome unknown and no unplaced instance in "
                         f"{m.unlisted_reads} readable listings: never created")
                    continue
            if now >= m.deadline_at:
                # Never held past its slice: any instance it made was told this deadline, so its
                # watchdog ends it there. The whole slice stays spent; a later find still goes
                # through adopt_instance, which revives it to be destroyed.
                _end(st, m, now, "create outcome unknown and not adopted by its deadline")
                continue

        if s is not None:
            for tid, a in _attempts_on(st, key):
                if not _in_flight(a):
                    continue
                if changed and (s.task_id, s.attempt) == (tid, a.n):
                    a.heard_at = now
                heard = max(a.started_at, a.heard_at or a.started_at)
                if _secs(now, heard) > spec.lease_s:
                    _lose(a, now)
        busy = any(_in_flight(a) for _, a in _attempts_on(st, key))
        if m.phase is not MachinePhase.releasing and s is not None:
            if s.phase == "ending":
                m.phase = MachinePhase.releasing
                m.end_reason = m.end_reason or "worker is ending its own rental"
            elif s.phase in ("idle", "running", "uploading"):
                if m.ready_at is None:
                    m.ready_at = now
                m.phase = (
                    MachinePhase.running if busy or s.phase != "idle" else MachinePhase.idle
                )
            elif not busy:  # booting / syncing (also a worker restarted by onstart)
                m.phase = MachinePhase.booting
        if busy and m.phase in (MachinePhase.idle, MachinePhase.booting, MachinePhase.requested):
            m.phase = MachinePhase.running

    # 4. tasks, then each machine's derived numbers
    for task in st.tasks.values():
        _settle(task, spec.max_attempts)
    failed_on = _failed_on(st)
    for key, m in st.machines.items():
        m.consecutive_task_failures = len(_host_streak(st, key, failed_on))
        m.cycles_verified = sum(
            a.cycles or 0.0 for _, a in _attempts_on(st, key) if a.outcome == "ok"
        )
    return st


# -- decisions -----------------------------------------------------------------------------------


def _eligible_offers(
    spec: FleetSpec, state: FleetState, offers: Sequence[Offer]
) -> list[Offer]:
    """Offers this run may rent, cheapest first (ties by offer id): the wanted model(s), single
    GPU, never an offer or a host this run has already rented (a host that ended here -- dead,
    wrong or released -- is not taken again within the run)."""
    models: set[str] | None
    if spec.mode is FleetMode.fixed:
        models = {gpu_key(spec.accelerators[0])} if spec.accelerators else set()
    else:
        models = {gpu_key(a) for a in spec.accelerators} if spec.accelerators else None
    used_offers = {m.offer_id for m in state.machines.values()}
    used_hosts = {m.vast_machine_id for m in state.machines.values()}
    out = [
        o
        for o in offers
        if o.num_gpus == 1
        and (models is None or gpu_key(o.gpu_name) in models)
        and o.offer_id not in used_offers
        and o.machine_id not in used_hosts
    ]
    return sorted(out, key=lambda o: (o.dph_total, o.offer_id))


def choose_rentals(
    spec: FleetSpec,
    state: FleetState,
    offers: Sequence[Offer],
    now: datetime,
    *,
    count: int,
    uncommitted: float,
) -> list[Rent]:
    """Fixed mode's rents this tick: at most ``count`` of the cheapest offers of
    ``spec.accelerators[0]`` whose slices fit ``uncommitted``. Optimise mode chooses by predicted
    $ per cycle in :func:`decide` (it needs the tick's plan) and gets nothing here."""
    if count <= 0 or spec.mode is not FleetMode.fixed or not spec.accelerators:
        return []
    model = spec.accelerators[0]
    rents: list[Rent] = []
    hosts: set[int] = set()
    for o in _eligible_offers(spec, state, offers):
        if len(rents) >= count:
            break
        if o.machine_id in hosts:  # two offers on one box: rent it once
            continue
        slice_usd = rent_slice_usd(o.dph_total, spec, uncommitted)
        if slice_usd is None:
            break  # cheapest first: no later offer fits either
        run_s = slice_usd / o.dph_total * 3600.0 - spec.billing_tail_s
        rents.append(Rent(
            offer=o,
            slice_usd=slice_usd,
            reason=(
                f"fixed fleet of {model}: cheapest eligible offer {o.offer_id} (host "
                f"{o.machine_id}) at ${o.dph_total:.3f}/h; slice ${slice_usd:.4f} = {run_s:.0f}s "
                f"run + {spec.billing_tail_s}s billing tail, ${uncommitted:.4f} was uncommitted"
            ),
        ))
        uncommitted -= slice_usd
        hosts.add(o.machine_id)
    return rents


def _stop_reason(
    spec: FleetSpec,
    state: FleetState,
    offers: Sequence[Offer] | None,
    now: datetime,
    live: list[MachineRecord],
    pending: list[str],
    committed: float,
) -> str | None:
    tail = spec.billing_tail_s
    budget = spec.budget_usd
    states = [
        state.tasks[t.task_id].state if t.task_id in state.tasks else TaskState.pending
        for t in spec.tasks
    ]
    if all(s in (TaskState.verified, TaskState.failed) for s in states):
        ok = sum(s is TaskState.verified for s in states)
        return f"all {len(states)} tasks terminal: {ok} verified, {len(states) - ok} failed"
    # One definition of spent and committed: the model's (ended machines with their billing
    # tail, live ones up to now -- a box no listing has shown gone is taken to be billing).
    spent = state.spent_usd(now, billing_tail_s=tail)
    if spent >= budget:
        return (
            f"spent ${spent:.4f} (ended machines with their billing tail, live ones to now) "
            f"reached the ${budget:.2f} budget"
        )
    if committed > budget + 1e-9:
        return (
            f"committed ${committed:.4f} exceeds the ${budget:.2f} budget (a machine outlived "
            "its slice, or one taken for gone is listed again): stop before it grows"
        )
    if not live and pending:
        left = budget - committed
        if left <= 0:
            return f"budget exhausted: ${committed:.4f} of ${budget:.2f} spent, tasks unfinished"
        if offers is not None:
            eligible = _eligible_offers(spec, state, offers)
            if eligible and rent_slice_usd(eligible[0].dph_total, spec, left) is None:
                return (
                    f"budget exhausted: ${left:.4f} left cannot pay a {MIN_RUN_S}s run plus the "
                    f"{tail}s billing tail at the cheapest eligible offer "
                    f"(${eligible[0].dph_total:.3f}/h); {len(pending)} tasks unfinished"
                )
    return None


# -- optimise mode -------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Plan:
    """What optimise mode plans with this tick: the working fleet as projection members, what
    is spent, the cycles left, and what machines on their way out may still cost."""

    spent: float
    remaining: float
    members: tuple[Member, ...]
    extra: float
    boot_s: float

    def projection(
        self, spec: FleetSpec, add: Sequence[Member] = (), extra: float = 0.0
    ) -> Projection:
        return project(
            spent_usd=self.spent, remaining_cycles=self.remaining,
            members=[*self.members, *add], billing_tail_s=spec.billing_tail_s,
            extra_usd=self.extra + extra,
        )


def _held_usd(m: MachineRecord, now: datetime, tail: float) -> float:
    """What ``m`` holds of the budget beyond what it has spent (its slice left, tail included)."""
    return max(
        0.0,
        m.committed_usd(now, billing_tail_s=tail) - m.spent_usd(now, billing_tail_s=tail),
    )


def _plan(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    pred: Predictor,
    fleet: Sequence[MachineRecord],
    leaving: Sequence[MachineRecord],
) -> _Plan:
    """The plan before anything is decided: ``fleet`` works on (a machine with no rate holds its
    slice left), ``leaving`` costs at most its destroy lead and billing tail."""
    tail = spec.billing_tail_s
    members = []
    for m in fleet:
        r = pred.rate_for(m)
        members.append(
            Member(m.key, m.dph / 3600.0, r.cps) if r is not None
            else Member(m.key, m.dph / 3600.0, None, _held_usd(m, now, tail))
        )
    out_usd = sum(
        min(_held_usd(m, now, tail), m.dph * (_lead_s(spec) + tail) / 3600.0) for m in leaving
    )
    done = (TaskState.verified, TaskState.failed)
    remaining = sum(
        t.cycles for t in spec.tasks
        if t.task_id not in state.tasks or state.tasks[t.task_id].state not in done
    )
    return _Plan(
        spent=state.spent_usd(now, billing_tail_s=tail), remaining=remaining,
        members=tuple(members), extra=out_usd, boot_s=median_boot_s(state),
    )


def _finite(**kw: float | None) -> dict[str, float]:
    """``Decision.numbers`` carries finite floats only: unknown figures are left out."""
    return {k: float(v) for k, v in kw.items() if v is not None and math.isfinite(v)}


def _value_releases(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    pred: Predictor,
    plan: _Plan,
    idle: Set[str],
) -> tuple[list[Release], _Plan]:
    """When the projected total exceeds the budget: drop machines from the plan worst forward $
    per cycle first (ready ones with a rate; never the last one with a rate), while each drop
    lowers the projection and until it fits. Idle ones are released; a busy one stays to finish
    its task (counted at its rate) and is released when it is idle. Returns the releases and
    the plan without every dropped machine."""
    budget = spec.budget_usd
    tail = spec.billing_tail_s
    proj = plan.projection(spec)
    if proj.total_usd is None or proj.total_usd <= budget:
        return [], plan
    cycles_of = {t.task_id: t.cycles for t in spec.tasks}
    running = {
        a.machine_key: t.task_id for t in state.tasks.values() for a in t.attempts
        if _in_flight(a)
    }
    rated = {x.key: x for x in plan.members if x.cps is not None and x.cps > 0}
    order = sorted(
        (state.machines[k] for k in rated
         if state.machines[k].ready_at is not None and state.machines[k].instance_id is not None),
        key=lambda m: (-(rated[m.key].usd_per_s / (rated[m.key].cps or 1.0)), m.key),
    )
    out: list[Release] = []
    for m in order:
        if proj.total_usd is None or proj.total_usd <= budget:
            break
        if sum(1 for x in plan.members if x.cps) <= 1:
            break
        mem = rated[m.key]
        cps = mem.cps or 1.0
        own = running.get(m.key)
        finishing = cycles_of.get(own, 0.0) if own is not None else 0.0
        trial_plan = replace(
            plan,
            members=tuple(x for x in plan.members if x.key != m.key),
            remaining=max(0.0, plan.remaining - finishing),
            extra=plan.extra + finishing / cps * mem.usd_per_s
            + mem.usd_per_s * (_lead_s(spec) + tail),
        )
        trial = trial_plan.projection(spec)
        if trial.total_usd is None or trial.total_usd >= proj.total_usd:
            # Dropping it does not lower the projection (a busy one's task, or its tail, costs
            # more than its share saves): stop -- the rest are better value, and fewer releases
            # is the cautious side.
            break
        if m.key in idle:
            r = pred.rate_for(m)
            whole = machine_usd_per_cycle(m, now, billing_tail_s=tail)
            upc = mem.usd_per_s / cps
            out.append(Release(
                m.key,
                reason=(
                    f"worst value: {m.key} ({m.gpu_name}, ${m.dph:.3f}/h, {cps:.4g} cycles/s "
                    f"{r.basis if r else ''}) costs ${upc * 1e9:.4g} per 1e9 cycles; the "
                    f"projected total ${proj.total_usd:.4f} exceeds the ${budget:.2f} budget and "
                    f"is ${trial.total_usd:.4f} without it. It has no task running: released"
                ),
                numbers=_finite(
                    usd_per_cycle=upc, cps=cps,
                    basis_code=BASIS_CODE[r.basis] if r else None,
                    whole_usd_per_cycle=whole,
                    projection_before_usd=proj.total_usd,
                    projected_total_usd=trial.total_usd, budget_usd=budget,
                    remaining_cycles=trial_plan.remaining,
                    remaining_work_time_s=trial.finish_s,
                ),
            ))
        plan, proj = trial_plan, trial
    return out, plan


def _optimize_rentals(
    spec: FleetSpec,
    state: FleetState,
    offers: Sequence[Offer],
    *,
    pred: Predictor,
    plan: _Plan,
    fleet: Sequence[MachineRecord],
    count: int,
    uncommitted: float,
    pending: int,
) -> list[Rent]:
    """Optimise mode's rents this tick (see the module docstring): the opening spread, else
    rents by predicted value, then at most one exploration; with no working machine and nothing
    chosen, one rent whatever the projection says. Slices come from ``uncommitted`` (R10)."""
    if count <= 0:
        return []
    budget = spec.budget_usd
    limit = budget * (1.0 - spec.reserve_frac)
    committed = budget - uncommitted
    tally = sum(m.explore_usd for m in state.machines.values())
    cap = spec.explore_frac * budget
    eligible = _eligible_offers(spec, state, offers)
    rents: list[Rent] = []
    hosts: set[int] = set()

    def take(o: Offer, slice_usd: float, reason: str, explore: bool, p: Prediction,
             before: Projection | None, after: Projection | None, boot_usd: float | None) -> None:
        nonlocal committed, tally
        committed += slice_usd
        tally += slice_usd if explore else 0.0
        hosts.add(o.machine_id)
        rents.append(Rent(
            offer=o, slice_usd=slice_usd, explore=explore,
            reason=f"{reason}; slice ${slice_usd:.4f}, committed ${committed:.4f} of "
            f"${budget:.2f}",
            numbers=_finite(
                dph=o.dph_total, slice_usd=slice_usd, budget_usd=budget, limit_usd=limit,
                committed_usd=committed, basis_code=BASIS_CODE[p.basis],
                prediction_n=float(p.n), predicted_usd_per_cycle=p.usd_per_cycle,
                predicted_cps=p.cps,
                projection_before_usd=before.total_usd if before else None,
                projected_total_usd=after.total_usd if after else None,
                remaining_cycles=plan.remaining,
                remaining_work_time_s=after.finish_s if after else None,
                fleet_cps=after.fleet_cps if after else None, boot_usd=boot_usd,
                median_boot_s=plan.boot_s, explore_usd=tally, explore_cap_usd=cap,
            ),
        ))

    def fits(o: Offer) -> float | None:
        return rent_slice_usd(o.dph_total, spec, budget - committed)

    if not state.machines:
        # The opening spread: the best-priced offer of each of the explore_models cheapest
        # models, committing no more than the reserve leaves.
        models: list[str] = []
        for o in eligible:
            g = gpu_key(o.gpu_name)
            if len(rents) >= count:
                break
            if o.machine_id in hosts or g in models:
                continue
            models.append(g)
            if len(models) > spec.explore_models:
                break
            s = fits(o)
            if s is None or committed + s > limit + 1e-12:
                continue
            take(o, s, (
                f"opening spread: offer {o.offer_id} (host {o.machine_id}), the best-priced "
                f"{o.gpu_name} at ${o.dph_total:.3f}/h, model {len(models)} of the "
                f"{spec.explore_models} cheapest per hour; unmeasured, so this measures it"
            ), True, pred.predict(o), None, None, None)
    else:
        added: list[Member] = []  # this tick's rents, in the plan from now on
        extra = 0.0
        proj = plan.projection(spec)

        def near_end(p: Projection) -> bool:
            return p.finish_s is not None and p.finish_s <= 2.0 * plan.boot_s

        ranked = sorted(
            ((pred.predict(o), o) for o in eligible),
            key=lambda po: (po[0].usd_per_cycle or math.inf, -(po[0].cps or 0.0),
                            po[1].dph_total, po[1].offer_id),
        )
        for p, o in ranked:
            if len(rents) >= count or near_end(proj):
                break
            if p.usd_per_cycle is None or p.cps is None or o.machine_id in hosts:
                continue
            s = fits(o)
            if s is None:
                continue
            boot = o.dph_total * plan.boot_s / 3600.0
            add = Member(f"offer {o.offer_id}", o.dph_total / 3600.0, p.cps)
            trial = plan.projection(spec, [*added, add], extra + boot)
            if trial.total_usd is None or trial.total_usd > limit:
                continue
            take(o, s, (
                f"best predicted value: offer {o.offer_id} (host {o.machine_id}, {o.gpu_name}) "
                f"at ${o.dph_total:.3f}/h, ${p.usd_per_cycle * 1e9:.4g} per 1e9 cycles at "
                f"{p.cps:.4g} cycles/s ({p.basis}, n={p.n}); projected total "
                f"${trial.total_usd:.4f} with it <= ${limit:.4f} (budget less "
                f"{spec.reserve_frac:.0%} reserve); {plan.remaining:.4g} cycles left, "
                + (f"{proj.finish_s:.0f}s at the fleet's rate (> 2 x {plan.boot_s:.0f}s "
                   "median boot)" if proj.finish_s is not None else "no fleet rate yet")
            ), False, p, proj, trial, boot)
            added.append(add)
            extra += boot
            proj = trial

        exploring = any(pred.model(m.gpu_name) is None for m in fleet)
        if not exploring and len(rents) < count and not near_end(proj):
            for o in eligible:
                if pred.model(o.gpu_name) is not None or o.machine_id in hosts:
                    continue
                s = fits(o)
                if s is None or tally + s > cap + 1e-12:
                    continue
                trial = plan.projection(spec, [*added, Member("explore", 0.0, None, s)], extra)
                ok = (trial.total_usd <= limit if trial.total_usd is not None
                      else committed + s <= limit + 1e-12)
                if not ok:
                    continue
                take(o, s, (
                    f"exploration of unmeasured model {o.gpu_name}: offer {o.offer_id} (host "
                    f"{o.machine_id}) at ${o.dph_total:.3f}/h, the cheapest unmeasured per hour; "
                    f"exploration slices ${tally + s:.4f} of the ${cap:.4f} allowance "
                    f"({spec.explore_frac:.0%} of the budget)"
                ), True, pred.predict(o), proj, trial, None)
                break  # one at a time

    if not rents and not fleet and pending:
        # Nothing chosen and nothing working: never wait at $0 with work left.
        ranked = sorted(
            ((pred.predict(o), o) for o in eligible),
            key=lambda po: (po[0].usd_per_cycle is None, po[0].usd_per_cycle or 0.0,
                            po[1].dph_total, po[1].offer_id),
        )
        for p, o in ranked:
            s = fits(o)
            if s is None:
                continue
            what = (f"the best predicted value (${(p.usd_per_cycle or 0) * 1e9:.4g} per 1e9 "
                    f"cycles, {p.basis}, n={p.n})" if p.usd_per_cycle is not None
                    else "the cheapest per hour of an unmeasured model")
            take(o, s, (
                f"the fleet is empty and {pending} tasks are pending: offer {o.offer_id} (host "
                f"{o.machine_id}, {o.gpu_name}) at ${o.dph_total:.3f}/h, {what}, whatever the "
                "projection says -- the run works until the budget stops it, never waits at $0"
            ), p.usd_per_cycle is None, p, None, None, None)
            break
    return rents


def decide(
    spec: FleetSpec,
    state: FleetState,
    offers: Sequence[Offer] | None,
    now: datetime,
    *,
    in_task_rates: Mapping[str, float] | None = None,
) -> list[Action]:
    """This tick's actions, in a fixed order: StopAll, destroys, releases, extends, assigns, rents
    (machines by key, offers by price then id). ``offers=None`` means Vast is unreadable: nothing
    is rented, but nothing that ends a machine is held back.

    ``in_task_rates`` (optimise mode only): machine key -> the in-task rate its latest status
    carried (``MachineStatus.rate_cps``), the provisional rate before its first verified task;
    anything that is not a positive finite number is ignored."""
    tail = spec.billing_tail_s
    budget = spec.budget_usd
    lead = _lead_s(spec)  # destroy this far ahead of a deadline, so the box is gone by it
    live = [state.machines[k] for k in sorted(state.machines) if state.machines[k].ended_at is None]
    # A rental whose create outcome is unknown has no instance id: nothing can be sent to it
    # until the label sweep adopts it (adopt_instance), but it holds its slice and its place.
    placed = [m for m in live if m.instance_id is not None]
    committed = state.committed_usd(now, billing_tail_s=tail)
    # Status reads work this tick for some machine: silence is then the machine's, not the store's.
    store_ok = any(
        m.status_read_at is not None and _secs(now, m.status_read_at) < spec.tick_s for m in live
    )

    def task_state(tid: str) -> TaskState:
        rec = state.tasks.get(tid)
        return rec.state if rec is not None else TaskState.pending

    pending = [t.task_id for t in spec.tasks if task_state(t.task_id) is TaskState.pending]

    stopped = state.stopped_reason
    actions: list[Action] = []
    if stopped is None:
        stopped = _stop_reason(spec, state, offers, now, live, pending, committed)
        if stopped is not None:
            actions.append(StopAll(reason=stopped))
    if stopped is not None:
        actions += [
            Destroy(m.key, reason=f"run stopped ({stopped}): destroy every live machine")
            for m in placed
        ]
        return actions

    failed_on = _failed_on(state)
    busy = {m.key: any(_in_flight(a) for _, a in _attempts_on(state, m.key)) for m in placed}
    wrong = {
        a.machine_key: (t.task_id, a.n)
        for t in state.tasks.values()
        for a in t.attempts
        if a.outcome == "wrong"
    }
    destroys: list[Destroy] = []
    releases: list[Release] = []
    extends: list[Extend] = []
    idle: list[MachineRecord] = []
    for m in placed:
        k = m.key
        age = _secs(now, m.rented_at)
        quiet = _secs(now, m.heard_at) if m.heard_at is not None else 0.0
        silent = m.ready_at is not None and quiet > spec.lease_s
        if k in wrong:
            tid, n = wrong[k]
            destroys.append(Destroy(
                k,
                reason=(
                    f"{k} returned a wrong result for {tid} attempt {n}: destroy it and never "
                    f"rent host {m.vast_machine_id} again"
                ),
                strike=m.destroy_outcome is None,
            ))
            continue
        if m.phase is MachinePhase.releasing:
            destroys.append(Destroy(
                k,
                reason=(
                    f"{k} is ending ({m.end_reason or 'release requested'}) but is not confirmed "
                    "gone (still listed, or the listing is unreadable): destroy by id"
                ),
            ))
            continue
        booted_for = age - m.loop_gap_s  # a loop gap postpones this by a few ticks at most
        never_ready = m.ready_at is None
        deadline = slice_deadline(m, tail)
        # A box not yet ready lives at most to the end of its boot window, wall time from its
        # rental (no loop gap moves it). At its allowance, one whose slice ends inside the window
        # cannot wait for another tick -- on a slow loop the next comes after the window -- so it
        # is judged now.
        boot_limit = m.rented_at + timedelta(seconds=_boot_window_s(spec))
        closing = age >= spec.boot_allowance_s and deadline <= boot_limit
        if never_ready and (booted_for >= spec.boot_allowance_s or closing):
            destroys.append(Destroy(
                k,
                reason=(
                    f"dead launch: {k} sent no ready status within the {spec.boot_allowance_s}s "
                    f"boot allowance ({age:.0f}s since rental, {booted_for:.0f}s on its boot "
                    "clock)"
                ),
                strike=True,
            ))
            continue
        if silent and store_ok:
            destroys.append(Destroy(
                k,
                reason=(
                    f"{k} is silent: its status has not changed (no new heartbeat) for "
                    f"{quiet:.0f}s (> the {spec.lease_s}s lease) while other status reads work "
                    "-- its worker is dead or stuck"
                ),
                strike=m.destroy_outcome is None,
            ))
            continue
        if m.consecutive_task_failures >= HOST_FAILURE_LIMIT:
            streak = _host_streak(state, k, failed_on)
            releases.append(Release(
                k,
                reason=(
                    f"{k} failed or lost {len(streak)} different tasks in a row "
                    f"({', '.join(streak)}) that did not fail elsewhere: the host's fault"
                ),
                strike=True,
            ))
            continue
        remaining = _secs(deadline, now)
        # A box that was ready and went back to booting (its worker restarted) is never a dead
        # launch; not extending it is what bounds a restart loop. A silent one while no status
        # is readable anywhere (a store outage, or its worker is dead) is neither destroyed for
        # it nor fed: its slice ends it. One never ready is extended only to its boot window's end.
        rebooting = m.ready_at is not None and m.phase is MachinePhase.booting
        stalled = rebooting or silent
        why = (
            "no work is left for it" if not (busy[k] or pending)
            else (
                f"it has sent no ready status ({booted_for:.0f}s of its "
                f"{spec.boot_allowance_s}s boot allowance) and is extended only to the end of its "
                f"boot window, {_boot_window_s(spec)}s after rental, as the budget allows "
                f"(${budget - committed:.4f} uncommitted)"
            ) if never_ready
            else "its worker went back to booting after being ready" if rebooting
            else f"no new heartbeat for {quiet:.0f}s and no machine's status is readable"
            if silent
            else f"the budget cannot extend it (${budget - committed:.4f} uncommitted)"
        )
        if (busy[k] or pending) and not stalled and remaining < spec.slice_s / 2:
            if never_ready:
                # Straight to its boot window's end and never past it: the slice whose deadline
                # is that end, at the price it bills (computed whole, so rounding can't overshoot).
                window_usd = m.dph * (_boot_window_s(spec) + tail) / 3600.0
                add = min(max(0.0, window_usd - m.slice_usd), budget - committed)
                # A billed price a little over the offer leaves it short of its window by less
                # than a tick's worth: a second's worth is enough to be worth topping up.
                min_add = m.dph * 1.0 / 3600.0
            else:
                add = min(m.dph * spec.slice_s / 3600.0, budget - committed)
                min_add = m.dph * spec.tick_s / 3600.0
            extended = _deadline(m.rented_at, m.slice_usd + add, m.dph, tail)
            if add >= min_add and _secs(extended, now) < lead:
                # Even the most the budget allows leaves it past due or inside the destroy lead (a
                # billed price learned late, a spent budget): it is destroyed either way, so no
                # money is reserved for it.
                left = _secs(extended, now)
                why = (
                    f"+${add:.4f} would still leave it {-left:.0f}s past due" if left < 0
                    else f"+${add:.4f} would leave only {left:.0f}s to its new deadline, inside "
                    f"the {lead}s destroy lead"
                )
            elif add >= min_add:
                committed += add
                deadline = extended
                extends.append(Extend(
                    k,
                    add_usd=add,
                    reason=(
                        f"{k} has {remaining:.0f}s of slice left (< {spec.slice_s / 2:.0f}s) and "
                        f"work to do: +${add:.4f} = {add / m.dph * 3600:.0f}s at "
                        f"${m.dph:.3f}/h; committed ${committed:.4f} of ${budget:.2f}"
                        + (" (not ready yet: to the end of its boot window at most)"
                           if never_ready else "")
                    ),
                ))
                remaining = _secs(deadline, now)
        if remaining < lead:
            # Never ready and at its boot allowance in wall time (its window could not be
            # covered in full): a dead launch. One the budget cut short before its allowance is
            # not proven dead and is not struck. (Wall age at the allowance implies its boot
            # clock is within a destroy lead of it, since a gap holds that clock at most
            # BOOT_GAP_GRACE_TICKS <= DESTROY_LEAD_TICKS short.)
            dead = never_ready and age >= spec.boot_allowance_s
            destroys.append(Destroy(
                k,
                reason=(
                    f"{k}'s slice runs out in {remaining:.0f}s at ${m.dph:.3f}/h and is not "
                    f"extended: {why}"
                    + (f"; a dead launch: never rent host {m.vast_machine_id} again" if dead
                       else "")
                ),
                strike=dead,
            ))
            continue
        # Not one a listing just left out either: its host may be gone (two misses end it).
        if m.phase is MachinePhase.idle and not busy[k] and not stalled and not m.unlisted_reads:
            idle.append(m)

    optimize = spec.mode is FleetMode.optimize
    pred: Predictor | None = None
    plan: _Plan | None = None
    if optimize:
        pred = Predictor.from_state(state, now, in_task_rates=in_task_rates or {})
        out = {d.machine_key for d in destroys} | {r.machine_key for r in releases}
        plan = _plan(
            spec, state, now, pred,
            fleet=[m for m in live if m.key not in out and m.phase is not MachinePhase.releasing],
            leaving=[m for m in live if m.key in out or m.phase is MachinePhase.releasing],
        )
        value_out, plan = _value_releases(spec, state, now, pred, plan, {m.key for m in idle})
        dropped = {r.machine_key for r in value_out}
        # A machine released for value needs no more slice: its extend is taken back.
        committed -= sum(e.add_usd for e in extends if e.machine_key in dropped)
        extends = [e for e in extends if e.machine_key not in dropped]
        releases += value_out
        speed = {m.key: (r.cps if (r := pred.rate_for(m)) is not None else 0.0) for m in idle}
        idle = sorted((m for m in idle if m.key not in dropped),
                      key=lambda m: (-speed[m.key], m.key))

    # Hand out: each idle machine (optimise mode: fastest first) takes the first pending task
    # (spec order) that has not already failed on it, else the first pending task. Never a busy
    # machine: a newer assignment naming another task kills the running one.
    queue = list(pending)
    assigns: list[Assign] = []
    for m in idle:
        if not queue:
            releases.append(Release(m.key, reason=f"{m.key} is idle and no task is pending"))
            continue
        tried_here = {
            tid for tid, a in _attempts_on(state, m.key) if a.outcome in ("failed", "lost")
        }
        tid = next((t for t in queue if t not in tried_here), queue[0])
        queue.remove(tid)
        rec = state.tasks.get(tid)
        n = max((a.n for a in rec.attempts), default=0) + 1 if rec is not None else 1
        assigns.append(Assign(
            m.key, tid, n,
            reason=f"{m.key} is idle: {tid} attempt {n} of at most {spec.max_attempts}",
        ))

    rents: list[Rent] = []
    if offers is not None and queue:
        ending = {d.machine_key for d in destroys} | {r.machine_key for r in releases}
        fleet = [m for m in live if m.key not in ending and m.phase is not MachinePhase.releasing]
        booting = [m for m in fleet if m.ready_at is None]
        if optimize and pred is not None and plan is not None:
            rents = _optimize_rentals(
                spec, state, offers, pred=pred, plan=plan, fleet=fleet,
                count=min(len(queue) - len(booting), spec.max_machines - len(live)),
                uncommitted=budget - committed, pending=len(queue),
            )
        else:
            target = spec.machines if spec.machines is not None else 1
            count = min(
                target - len(fleet),
                len(queue) - len(booting),
                spec.max_machines - len(live),
            )
            rents = choose_rentals(
                spec, state, offers, now, count=count, uncommitted=budget - committed
            )

    destroys.sort(key=lambda a: a.machine_key)
    releases.sort(key=lambda a: a.machine_key)
    return [*actions, *destroys, *releases, *extends, *assigns, *rents]


# -- applying what was done ----------------------------------------------------------------------


def apply_action(
    spec: FleetSpec,
    state: FleetState,
    action: Action,
    now: datetime,
    *,
    instance_id: int | None = None,
    rent_unknown: bool = False,
    destroy_outcome: Literal["confirmed", "failed", "unknown"] | None = None,
) -> FleetState:
    """Record that the loop carried out ``action`` at ``now``.

    ``Rent``: the machine takes key ``m<NN>`` from ``next_machine_index`` (the suffix of its
    label), which advances either way. With ``instance_id`` it is a booting machine. Without
    one, ``rent_unknown=True`` means the create call's outcome is unknown (timed out, raised, an
    unreadable reply): an instance may exist and bill, so the machine is recorded with no id,
    its slice committed and its deadline at the offer price, until :func:`adopt_instance` or two
    listings resolve it. Without either, Vast definitively created nothing and nothing is
    recorded. ``Destroy``: ``destroy_outcome`` is the API's verdict (missing reads as
    ``unknown``); the machine is *not* ended by it, only by later listings without it.
    """
    tail = spec.billing_tail_s
    if isinstance(action, StopAll):
        return state.model_copy(update={"stopped_reason": state.stopped_reason or action.reason})
    if isinstance(action, Rent):
        index = state.next_machine_index
        st = state.model_copy(update={"next_machine_index": index + 1})
        if instance_id is None and not rent_unknown:
            return st
        key = f"m{index:02d}"
        if key in st.machines:
            raise ValueError(f"machine key {key} already in use")
        o = action.offer
        m = MachineRecord(
            key=key, instance_id=instance_id, offer_id=o.offer_id, vast_machine_id=o.machine_id,
            gpu_name=o.gpu_name, offer_dph=o.dph_total, rented_at=now,
            slice_usd=action.slice_usd, explore_usd=action.slice_usd if action.explore else 0.0,
            deadline_at=_deadline(now, action.slice_usd, o.dph_total, tail),
            phase=MachinePhase.booting if instance_id is not None else MachinePhase.requested,
        )
        return st.model_copy(update={"machines": {**st.machines, key: m}})

    m = state.machines[action.machine_key]
    if isinstance(action, Assign):
        task = state.tasks.get(action.task_id) or TaskRecord(
            task_id=action.task_id, state=TaskState.pending
        )
        if any(a.n == action.attempt for a in task.attempts):
            raise ValueError(f"{action.task_id} attempt {action.attempt} already exists")
        attempt = Attempt(
            n=action.attempt, machine_key=m.key, started_at=now, outcome="running"
        )
        task = task.model_copy(
            update={"state": TaskState.assigned, "attempts": [*task.attempts, attempt]}
        )
        m = m.model_copy(update={"phase": MachinePhase.running})
        return state.model_copy(update={
            "tasks": {**state.tasks, task.task_id: task},
            "machines": {**state.machines, m.key: m},
        })
    if m.ended_at is not None:
        return state  # already gone: nothing to extend or end
    if isinstance(action, Extend):
        m = m.model_copy(update={"slice_usd": m.slice_usd + action.add_usd})
        m = m.model_copy(update={"deadline_at": slice_deadline(m, tail)})
        if m.overran_at is not None and m.deadline_at > now:
            # Within its slice again (a late billed price had put it past its deadline): its
            # watchdog is judged afresh at the new deadline.
            m = m.model_copy(update={"overran_at": None})
    elif isinstance(action, Release):
        m = m.model_copy(update={
            "phase": MachinePhase.releasing, "end_reason": m.end_reason or action.reason,
        })
    else:  # Destroy
        m = m.model_copy(update={
            "phase": MachinePhase.releasing,
            "end_reason": m.end_reason or action.reason,
            "destroy_outcome": destroy_outcome or "unknown",
        })
    return state.model_copy(update={"machines": {**state.machines, m.key: m}})


def adopt_instance(
    spec: FleetSpec, state: FleetState, machine_key: str, instance_id: int, now: datetime
) -> FleetState:
    """The loop's label sweep found ``instance_id`` carrying ``machine_key``'s label: the
    instance an unknown-outcome create (``apply_action(..., rent_unknown=True)``) made.

    A machine still waiting is given its id and boots on as usual. One already released (two
    listings showed nothing it could be) is live again, with its slice committed again, and is
    destroyed: the money it held was freed and may be spent, so it is not put to work. Adopting
    the id a machine already has changes nothing; any other id on a machine that has one is
    refused -- two instances under one label is the sweep's finding to report, not to merge.
    """
    m = state.machines[machine_key]
    if m.instance_id == instance_id:
        return state
    if m.instance_id is not None:
        raise ValueError(
            f"{machine_key} already has instance {m.instance_id}; refusing to adopt {instance_id}"
        )
    if any(o.instance_id == instance_id for o in state.machines.values()):
        raise ValueError(f"instance {instance_id} already belongs to another machine")
    m = m.model_copy(update={"instance_id": instance_id, "unlisted_reads": 0})
    if m.ended_at is not None:
        _revive(m, "adopted after its unknown create was taken for never made")
    else:
        m.phase = MachinePhase.booting if m.phase is MachinePhase.requested else m.phase
    m.deadline_at = slice_deadline(m, spec.billing_tail_s)
    return state.model_copy(update={"machines": {**state.machines, machine_key: m}})
