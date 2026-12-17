"""Pure fleet decisions: what to rent, hand out, extend, release or destroy, under a hard budget.

No IO and no clock. Each tick the loop reads the world, folds it in with
:func:`apply_observation`, asks :func:`decide`, carries out each action and records what happened
with :func:`apply_action`. Every function returns a new state and leaves its input untouched, and
the same inputs always give the same actions in the same order.

**Money (rulings R10, R39).** A live machine commits its ``slice_usd``, which pays for its run
up to ``deadline_at`` *plus* Vast's billing tail (up to 366 s measured after a rental is
deleted; ``spec.billing_tail_s`` reserves 600, ruling R37). An ended machine commits what it
cost, tail included. Until a listing shows a machine's billed price, all of it -- slice,
extensions, spend and tail -- is priced at the offer x ``UNSEEN_DPH_FACTOR`` (1.10, R39; every
direct rental observed so far billed exactly its offer). Once the listing shows the billed
price, the deadline is derived from the slice at that price (ruling R4): a box billing above
the price it was sized at ends sooner instead of overspending, and one billing its offer gets
the 10% back as run time. Slices are only ever cut from the uncommitted budget (one running
total per tick, extends before rents), so no Rent or Extend takes ``committed_usd(now)`` past
the budget. Only evidence that money was already spent past a slice can: an observed overrun,
or a machine taken for gone that is listed again -- and then the run stops.

**The one path past the cap (R39).** A machine billing more than 1.10x its offer whose price
the loop has not seen overspends by ``(billed - 1.10 x offer) x (its life + tail)``, with
nothing to observe and so no stop. Its price stays unseen while listings are unreadable or the
loop is away, and also while readable listings show the machine in a row with no usable
``dph_total`` (missing, unparseable or 0; the loop logs that once per machine). It is bounded:
the first row that does carry the price ends it (any excess from then on is observed evidence
under R10); two readable listings in a row that miss the machine end it; and the machine lives
at most to its deadline, set at the 1.10x price -- the loop destroys a listed machine ahead of
it, and a machine whose worker runs is deleted by that worker there.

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
takes a task first, and adds two kinds of Release; every rule above holds as in fixed mode, and
its Rents take their slices from the same running uncommitted total. Rates and projections come
from :mod:`lab.fleet.predict`; every Rent and Release carries the figures it used in ``numbers``
(for ``Decision.numbers``), including ``regime_code`` (0 budget-bound, 1 cap-bound). Each
tick, with work pending and offers readable:

* **Opening spread** (nothing rented yet, R31/R33): ``explore_models`` models spanning the
  price range of the eligible offers, the best-priced offer of each. Its floor is the cheapest
  model per hour, rented at any budget the run can afford (R10) as a *normal* rent -- the
  baseline's own choice, never exploration. The others are the most expensive model whose
  first slice fits the per-model share ``explore_frac x budget / (explore_models + 2)`` and the
  models nearest to prices evenly spaced between; they are exploration, use at most
  ``(explore_models - 1) / (explore_models + 2)`` of the allowance (room for two more models),
  and commit no more than ``budget x (1 - reserve_frac)``.
* **Warm start** (R34): besides the spread, the cheapest model is rented up to ``open_n =
  min(max_machines // 2, floor(0.25 x budget / its first slice))`` machines in all (the
  spread's floor counted), cheapest offer first: optimise never opens slower than the fixed
  fleet it is compared with. These are normal rents, not exploration.
* **Rent by the binding constraint** (R30): offers of measured models, each only while the
  projected total *with* it (its boot included) stays within ``budget x (1 - reserve_frac)``,
  the remaining work at the planned fleet's rate takes longer than twice the median boot, and
  fewer than ``max_machines`` are live (and no more than the pending tasks booting machines will
  not take). Filling those slots best $ per cycle first: if the money runs out first, the tick
  is **budget-bound** and ranks by $ per cycle (an offer within ``VALUE_TIE_FRAC`` of the best
  that is faster goes first); if the slots run out first with headroom left, it is
  **cap-bound** and ranks by predicted speed.
* **Dead launches priced** (R32, amended): an addition costs its median boot plus
  ``p / (1 - p)`` boot windows (allowance + destroy lead: what a dead launch bills) at its
  price, ``p`` its model's dead-launch rate this run smoothed toward the measured 0.42; at equal
  rank the model whose launches live goes first. A provisional (in-task) rate is planned at
  0.8 x its reading until it is verified (R35, :data:`lab.fleet.predict.PROVISIONAL_DISCOUNT`).
* **Diversify until there is evidence** (R36): while fewer than two models have a verified rate
  and a machine of the opening (the machines rented at the run's first rental time) is still
  inside its boot window -- not ready, not ended, younger than the window -- no model takes
  more than half of the free slots: those free now plus those rented since the opening, so the
  half holds across ticks. It lapses when the opening's machines are ready or dead, so it lasts
  at most one boot window.
* **Exploration**: one model at a time (no machine rented to measure a model is still without
  a rate; the baseline's is not one), of a model no fleet machine runs, cheapest per hour
  first, only while the first slices of every exploration rental (the spread's included,
  ``MachineRecord.explore_usd``) stay within ``explore_frac x budget``, and only when the
  projection with its whole slice still fits.
* **Release worst value**: when the projected total exceeds the budget, machines are dropped
  from the plan worst forward $ per cycle first, for as long as each drop lowers the projection
  and until it fits; never the last ready machine with a rate (a booting one works only once it
  is ready, and may be a dead launch). An idle one is released now (no task is lost). A busy one
  is never interrupted: it is left out of this tick's plan but keeps its task (and its extends),
  and nothing marks it -- at the first tick it is idle it is judged afresh, released if the
  projection still exceeds the budget and it is still the worst, otherwise handed the next task
  like any other.
* **Upgrade** (R30, cap-bound): at the ``max_machines`` cap with headroom, the slowest measured
  machine is released for an offer predicted ``UPGRADE_SPEEDUP`` x faster when the projection
  with the swap fits and the work left is longer than twice the median boot plus one task on
  the offer. Only when it is idle and nothing in the fleet is booting (one swap in flight); the
  offer is rented once the released machine is gone, so ``max_machines`` is never exceeded.
* **Hand-out**: the fastest idle machines take pending tasks first, so the slow ones are the
  ones left without a task (and released) near the end.
* **Never stalled**: with no working machine and tasks pending, one machine is rented whatever
  the projection says (best predicted value, else the cheapest offer: a normal rent, as R33) --
  like a fixed fleet, the run works until the budget itself stops it rather than waiting at $0
  forever.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal

from lab.fleet.model import DESTROY_LEAD_TICKS as DESTROY_LEAD_TICKS
from lab.fleet.model import UNSEEN_DPH_FACTOR as UNSEEN_DPH_FACTOR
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
    unseen_dph,
)
from lab.fleet.predict import (
    BASIS_CODE,
    DeadRate,
    Member,
    Prediction,
    Predictor,
    Projection,
    dead_launch_rates,
    gpu_key,
    machine_usd_per_cycle,
    median_boot_s,
    p_dead,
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
# out of the 600 s tail reserve (R37), leaving ~550 s against the 366 s measured maximum tail,
# so it is not under-counted. A smaller allowance would charge every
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
# Optimise mode (rulings R30-R32). What limits the fleet this tick, as ``Decision.numbers``
# carries it (floats only): the money ("budget-bound": rank by $ per cycle) or the machine
# slots ("cap-bound": rank by speed).
REGIME_CODE: dict[str, float] = {"budget-bound": 0.0, "cap-bound": 1.0}
# Budget-bound, an offer within this fraction of the best predicted $ per cycle that is faster
# goes first.
VALUE_TIE_FRAC = 0.10
# At the cap, a machine is swapped out only for a candidate predicted at least this much faster.
UPGRADE_SPEEDUP = 1.5
# The opening spread leaves room for this many more unmeasured models in the allowance.
SPREAD_ROOM_MODELS = 2
# R34: the warm start may put this much of the budget into first slices of the cheapest model.
WARM_START_FRAC = 0.25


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
    # slice through rounding -- after a nanosecond's tolerance, so a slice priced at a factor
    # (R39) and divided by it again lands on the second it was sized for (at most ~1e-13 $).
    return rented_at + timedelta(microseconds=math.floor(run_s * 1e6 + 1e-3))


def slice_deadline(m: MachineRecord, billing_tail_s: float) -> datetime:
    """When ``m``'s slice runs out: ``rented_at + slice / dph - tail``, at the billed price once
    known, else the offer's times ``UNSEEN_DPH_FACTOR`` (rulings R4, R39). The tail is part of the slice, so the box must be gone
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
    """A new rental's slice for an offer at ``dph``: ``slice_s`` of run -- or its boot window, if
    longer, so a box that boots slowly is not cut off before its allowance -- plus the billing
    tail, priced at :func:`~lab.fleet.model.unseen_dph` (R39: no billed price is seen before
    the rent), capped by the uncommitted budget (a box not yet ready is topped up to its window
    later, as the budget allows); ``None`` when that cannot pay for the tail plus a minimum
    useful run."""
    price = unseen_dph(dph)
    run_s = max(spec.slice_s, _boot_window_s(spec))
    want = price * (run_s + spec.billing_tail_s) / 3600.0
    got = min(want, uncommitted)
    return got if got >= _min_slice_usd(price, spec) else None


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
        run_s = slice_usd / unseen_dph(o.dph_total) * 3600.0 - spec.billing_tail_s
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
    dead: Mapping[str, DeadRate] = field(default_factory=dict)
    tasks_left: int = 0
    window_s: float = 0.0  # a dead launch's boot window: allowance + destroy lead

    def projection(
        self, spec: FleetSpec, add: Sequence[Member] = (), extra: float = 0.0
    ) -> Projection:
        return project(
            spent_usd=self.spent, remaining_cycles=self.remaining,
            members=[*self.members, *add], billing_tail_s=spec.billing_tail_s,
            extra_usd=self.extra + extra,
        )

    def p_dead(self, gpu_name: str) -> float:
        return p_dead(self.dead, gpu_name)

    def boot_usd(self, o: Offer) -> float:
        """What adding ``o`` costs before it works (R32, amended): its median boot, plus
        ``p / (1 - p)`` dead launches -- each billing its whole boot window -- at its price."""
        p = self.p_dead(o.gpu_name)
        return o.dph_total * (self.boot_s + p / (1.0 - p) * self.window_s) / 3600.0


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
    left = [
        t for t in spec.tasks
        if t.task_id not in state.tasks or state.tasks[t.task_id].state not in done
    ]
    return _Plan(
        spent=state.spent_usd(now, billing_tail_s=tail), remaining=sum(t.cycles for t in left),
        members=tuple(members), extra=out_usd, boot_s=median_boot_s(state),
        dead=dead_launch_rates(state, now, boot_allowance_s=spec.boot_allowance_s),
        tasks_left=len(left), window_s=float(_boot_window_s(spec)),
    )


def projected_total(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    *,
    in_task_rates: Mapping[str, float] | None = None,
) -> float | None:
    """The run's projected total as optimise mode plans it at ``now``, before this tick's
    decisions: what is spent, the remaining work at the working fleet's rates, every working
    machine's billing tail, the slice left of machines with no rate, and the lead and tail of
    machines being released. ``None`` while work remains and no machine has a rate (unknown,
    never zero); once every task is settled and every machine ended, what was spent. For
    ``FleetRuntime.projected_total_usd``."""
    pred = Predictor.from_state(state, now, in_task_rates=in_task_rates or {})
    live = [state.machines[k] for k in sorted(state.machines)
            if state.machines[k].ended_at is None]
    plan = _plan(
        spec, state, now, pred,
        fleet=[m for m in live if m.phase is not MachinePhase.releasing],
        leaving=[m for m in live if m.phase is MachinePhase.releasing],
    )
    return plan.projection(spec).total_usd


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
    per cycle first (ready ones with a rate; never the last ready one with a rate), while each
    drop lowers the projection and until it fits. Idle ones are released; a busy one keeps its
    task (counted at its rate) and is judged afresh at its first idle tick -- released only if
    this rule picks it again then. Returns the releases and the plan without every dropped
    machine."""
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
        # Never the last *ready* machine with a rate: a booting one is rated through its model
        # but works only once ready, and may be a dead launch (review fix 1).
        if sum(1 for x in plan.members if x.cps and x.key in state.machines
               and state.machines[x.key].ready_at is not None) <= 1:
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
                    regime_code=REGIME_CODE["budget-bound"],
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


def _upgrade(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    pred: Predictor,
    plan: _Plan,
    *,
    live: Sequence[MachineRecord],
    fleet: Sequence[MachineRecord],
    idle: Set[str],
    pending: int,
    offers: Sequence[Offer],
) -> tuple[Release | None, _Plan]:
    """R30's upgrade: at the ``max_machines`` cap with headroom, release the slowest machine
    (measured) for a candidate predicted at least ``UPGRADE_SPEEDUP`` faster, when the
    projection with the swap (the candidate's priced boot in) stays within ``budget x (1 -
    reserve_frac)`` and the work left is longer than twice the median boot plus one task on
    the candidate. Only an idle one is released (it is never interrupted: a busy slowest
    waits for its next idle tick), and only while nothing in the fleet is booting -- one swap
    in flight at a time. The offer is rented when the released machine is gone and its slot
    frees (cap-bound: fastest first), so ``max_machines`` is never exceeded. Returns the
    release and the plan without the released machine."""
    limit = spec.budget_usd * (1.0 - spec.reserve_frac)
    tail = spec.billing_tail_s
    if len(live) < spec.max_machines or any(m.ready_at is None for m in fleet):
        return None, plan
    proj = plan.projection(spec)
    if proj.total_usd is None or proj.total_usd > limit or proj.finish_s is None:
        return None, plan
    measured = [
        (r.cps, m.key, m) for m in fleet
        if m.instance_id is not None and (r := pred.own(m)) is not None
        and r.basis == "measured"
    ]
    if not measured or plan.tasks_left <= 0:
        return None, plan
    cps0, _, slow = min(measured)
    # never mid-task; and a task must be left for the replacement once the other idle take theirs
    if slow.key not in idle or pending - (len(idle) - 1) < 1:
        return None, plan
    mem = next((x for x in plan.members if x.key == slow.key), None)
    if mem is None:
        return None, plan
    out_plan = replace(
        plan,
        members=tuple(x for x in plan.members if x.key != slow.key),
        extra=plan.extra + min(_held_usd(slow, now, tail),
                               slow.dph * (_lead_s(spec) + tail) / 3600.0),
    )
    task_cycles = plan.remaining / plan.tasks_left
    cands = [
        _Cand(o, p, plan.p_dead(o.gpu_name), plan.boot_usd(o))
        for o in _eligible_offers(spec, state, offers)
        if (p := pred.predict(o)).cps is not None and p.cps >= UPGRADE_SPEEDUP * cps0
    ]
    for c in _speed_order(cands):
        o = c.offer
        task_s = task_cycles / c.cps
        if proj.finish_s <= 2.0 * plan.boot_s + task_s:
            continue
        trial = out_plan.projection(
            spec, [Member(f"offer {o.offer_id}", o.dph_total / 3600.0, c.cps)], c.boot_usd)
        if trial.total_usd is None or trial.total_usd > limit:
            continue
        release = Release(
            slow.key,
            reason=(
                f"upgrade (cap-bound): {slow.key} ({slow.gpu_name}, {cps0:.4g} cycles/s measured) "
                f"is the slowest of {len(live)} machines at the max_machines cap; offer "
                f"{o.offer_id} ({o.gpu_name}, ${o.dph_total:.3f}/h) is predicted at "
                f"{c.cps:.4g} cycles/s ({c.cps / cps0:.2f}x >= {UPGRADE_SPEEDUP}x; dead launches "
                f"p={c.p_dead:.2f}). With the swap the projected total is "
                f"${trial.total_usd:.4f} <= ${limit:.4f}, and {proj.finish_s:.0f}s of work is "
                f"left (> 2 x {plan.boot_s:.0f}s median boot + {task_s:.0f}s for one task on "
                f"it). It has no task running: released; its slot is rented when it is gone"
            ),
            numbers={**_finite(
                regime_code=REGIME_CODE["cap-bound"], released_cps=cps0,
                usd_per_cycle=mem.usd_per_s / cps0, basis_code=BASIS_CODE["measured"],
                candidate_offer_id=float(o.offer_id), candidate_dph=o.dph_total,
                candidate_cps=c.cps, speedup=c.cps / cps0, candidate_task_s=task_s,
                p_dead=c.p_dead, boot_usd=c.boot_usd, median_boot_s=plan.boot_s,
                work_time_before_s=proj.finish_s, remaining_work_time_s=trial.finish_s,
                projection_before_usd=proj.total_usd, projected_total_usd=trial.total_usd,
                budget_usd=spec.budget_usd, limit_usd=limit,
                remaining_cycles=plan.remaining,
            )},
        )
        return release, out_plan
    return None, plan


def _headroom_regime(spec: FleetSpec, plan: _Plan) -> str:
    """The regime when no rent is weighed this tick: cap-bound while the projection has
    headroom under ``budget x (1 - reserve_frac)``, budget-bound otherwise (or unknown)."""
    total = plan.projection(spec).total_usd
    limit = spec.budget_usd * (1.0 - spec.reserve_frac)
    return "cap-bound" if total is not None and total <= limit else "budget-bound"


@dataclass(frozen=True)
class _Cand:
    """A measured offer: its prediction, its model's dead-launch rate and its priced boot."""

    offer: Offer
    pred: Prediction
    p_dead: float
    boot_usd: float

    @property
    def upc(self) -> float:
        return self.pred.usd_per_cycle or math.inf

    @property
    def cps(self) -> float:
        return self.pred.cps or 0.0


def _value_order(cands: Sequence[_Cand]) -> list[_Cand]:
    """Budget-bound ranking: best predicted $ per cycle first -- except that offers within
    ``VALUE_TIE_FRAC`` of the best go first, fastest first. Ties: model dead-launch rate, price,
    offer id."""
    if not cands:
        return []
    best = min(c.upc for c in cands)

    def key(c: _Cand) -> tuple[int, float, float, float, float, int]:
        near = c.upc <= best * (1.0 + VALUE_TIE_FRAC)
        return (0 if near else 1, -c.cps if near else c.upc, c.upc, c.p_dead,
                c.offer.dph_total, c.offer.offer_id)

    return sorted(cands, key=key)


def _speed_order(cands: Sequence[_Cand]) -> list[_Cand]:
    """Cap-bound ranking: fastest predicted first. Ties: $ per cycle, model dead-launch rate,
    price, offer id."""
    return sorted(cands, key=lambda c: (-c.cps, c.upc, c.p_dead, c.offer.dph_total,
                                        c.offer.offer_id))


@dataclass
class _Fill:
    """A dry run of renting candidates in one order: what is taken (with the projection before
    and after each), what that leaves planned, and whether the money cut it short."""

    picks: list[tuple[_Cand, float, Projection, Projection]] = field(default_factory=list)
    added: list[Member] = field(default_factory=list)
    extra: float = 0.0
    committed: float = 0.0
    money_cut: bool = False


def _fill(
    spec: FleetSpec,
    plan: _Plan,
    order: Sequence[_Cand],
    *,
    count: int,
    committed: float,
    hosts: Set[int],
    proj: Projection,
    diversify: _Diversify | None = None,
) -> tuple[_Fill, Projection]:
    """Take candidates in ``order`` while fewer than ``count`` are taken and the work left is
    longer than twice the median boot: each needs its slice from the uncommitted budget (R10)
    and the projection with it (its priced boot included) within ``budget x (1 -
    reserve_frac)``, and (R36) its model room under ``diversify``. ``money_cut``: one was
    refused for money."""
    budget = spec.budget_usd
    limit = budget * (1.0 - spec.reserve_frac)
    out = _Fill(committed=committed)
    used = set(hosts)
    taken: dict[str, int] = {}
    for c in order:
        if len(out.picks) >= count or _near_end(plan, proj):
            break
        o = c.offer
        if o.machine_id in used:
            continue
        g = gpu_key(o.gpu_name)
        if diversify is not None and taken.get(g, 0) >= diversify.room(g):
            continue
        s = rent_slice_usd(o.dph_total, spec, budget - out.committed)
        if s is None:
            out.money_cut = True
            continue
        add = Member(f"offer {o.offer_id}", o.dph_total / 3600.0, c.cps)
        trial = plan.projection(spec, [*out.added, add], out.extra + c.boot_usd)
        if trial.total_usd is None or trial.total_usd > limit:
            out.money_cut = True
            continue
        out.picks.append((c, s, proj, trial))
        out.added.append(add)
        out.extra += c.boot_usd
        out.committed += s
        used.add(o.machine_id)
        taken[g] = taken.get(g, 0) + 1
        proj = trial
    return out, proj


@dataclass(frozen=True)
class _Diversify:
    """R36 while it holds: ``half`` of the free slots (free now, or rented since the opening)
    and how many of them each model (``gpu_key``) has taken already."""

    half: int
    since: Mapping[str, int]

    def room(self, model: str) -> int:
        return self.half - self.since.get(model, 0)


def _diversify(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    pred: Predictor,
    fleet: Sequence[MachineRecord],
    count: int,
) -> _Diversify | None:
    """R36's limit this tick, or ``None`` once it has lapsed: two models have a verified rate,
    or no machine of the opening (those rented at the run's first rental time) is still inside
    its boot window (not ready, not ended, younger than the window). The opening is found by
    time because :mod:`lab.fleet.loop` records every action of a tick at that tick's one
    ``now``: the first tick's rents share the earliest ``rented_at``."""
    if pred.measured_models() >= 2 or not state.machines:
        return None
    opened = min(m.rented_at for m in state.machines.values())
    window = _boot_window_s(spec)
    if not any(
        m.rented_at == opened and m.ended_at is None and m.ready_at is None
        and _secs(now, m.rented_at) < window
        for m in state.machines.values()
    ):
        return None
    since: dict[str, int] = {}
    for m in fleet:
        if m.rented_at > opened:
            since[gpu_key(m.gpu_name)] = since.get(gpu_key(m.gpu_name), 0) + 1
    return _Diversify(half=(count + sum(since.values())) // 2, since=since)


def _near_end(plan: _Plan, p: Projection) -> bool:
    """The work left at the planned fleet's rate takes no longer than twice the median boot: a
    machine rented now would hardly work before the end."""
    return p.finish_s is not None and p.finish_s <= 2.0 * plan.boot_s


def _spread_picks(
    fit: Sequence[tuple[str, Offer, float]], k: int
) -> list[tuple[str, Offer, float]]:
    """``k`` of ``fit`` (models with their best offer, cheapest first) spanning its price range
    (R31): the cheapest, the most expensive, and the rest nearest to prices evenly spaced between
    (ties: the cheaper, then the model)."""
    if k <= 0 or not fit:
        return []
    k = min(k, len(fit))
    lo, hi = fit[0][1].dph_total, fit[-1][1].dph_total
    chosen = [0] if k == 1 else [0, len(fit) - 1]
    for i in range(1, k - 1):
        target = lo + i * (hi - lo) / (k - 1)
        j = min((j for j in range(len(fit)) if j not in chosen),
                key=lambda j: (abs(fit[j][1].dph_total - target), fit[j][1].dph_total,
                               fit[j][0]))
        chosen.append(j)
    return [fit[j] for j in sorted(chosen)]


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
    now: datetime,
) -> tuple[list[Rent], str]:
    """Optimise mode's rents this tick (see the module docstring) and the regime they were
    ranked in: the opening spread, else rents ranked by the binding constraint, then at most
    one exploration; with no working machine and nothing chosen, one rent whatever the
    projection says. Slices come from ``uncommitted`` (R10)."""
    regime = _headroom_regime(spec, plan)
    if count <= 0:
        return [], regime
    budget = spec.budget_usd
    limit = budget * (1.0 - spec.reserve_frac)
    committed = budget - uncommitted
    tally = sum(m.explore_usd for m in state.machines.values())
    cap = spec.explore_frac * budget
    eligible = _eligible_offers(spec, state, offers)
    rents: list[Rent] = []
    hosts: set[int] = set()

    def take(o: Offer, slice_usd: float, reason: str, explore: bool, p: Prediction,
             before: Projection | None, after: Projection | None, boot_usd: float | None,
             **more: float | None) -> None:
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
                median_boot_s=plan.boot_s, p_dead=plan.p_dead(o.gpu_name),
                explore_usd=tally, explore_cap_usd=cap, **more,
            ),
        ))

    def fits(o: Offer) -> float | None:
        return rent_slice_usd(o.dph_total, spec, budget - committed)

    if not state.machines:
        # The opening spread (R31): explore_models models spanning the price range. Its floor
        # (R33) is the cheapest model's best offer -- the baseline's own choice, a normal rent
        # at any budget the run can afford -- and the others are the models whose first slice
        # fits a share of the allowance small enough to leave room for SPREAD_ROOM_MODELS more.
        share = cap / (spec.explore_models + SPREAD_ROOM_MODELS)
        best: dict[str, Offer] = {}
        for o in eligible:  # cheapest first: a model's first offer is its best-priced
            best.setdefault(gpu_key(o.gpu_name), o)
        models = list(best.items())
        fit = [(g, o, 0.0) for g, o in models[:1]] + [
            (g, o, s) for g, o in models[1:]
            if (s := fits(o)) is not None and s <= share + 1e-12
        ]
        picks = _spread_picks(fit, min(spec.explore_models, count))
        lo = picks[0][1].dph_total if picks else 0.0
        hi = picks[-1][1].dph_total if picks else 0.0
        for i, (g, o, _s) in enumerate(picks, start=1):
            s = fits(o)
            if o.machine_id in hosts or s is None:
                continue
            if i == 1 and g == models[0][0]:
                take(o, s, (
                    f"baseline: offer {o.offer_id} (host {o.machine_id}), the best-priced "
                    f"{o.gpu_name} at ${o.dph_total:.3f}/h, the cheapest model per hour -- what "
                    "a fixed fleet would rent, so a normal rent outside the allowance for trying "
                    "new models"
                ), False, pred.predict(o), None, None, None)
                continue
            if s > share + 1e-12 or committed + s > limit + 1e-12:
                continue
            take(o, s, (
                f"opening spread: offer {o.offer_id} (host {o.machine_id}), the best-priced "
                f"{o.gpu_name} at ${o.dph_total:.3f}/h, model {i} of {len(picks)} spread over "
                f"${lo:.3f}-${hi:.3f}/h (models whose first slice fits the ${share:.4f} share, "
                f"{spec.explore_frac:.0%} of the budget over {spec.explore_models}+"
                f"{SPREAD_ROOM_MODELS}); unmeasured, so this measures it"
            ), True, pred.predict(o), None, None, None,
                spread_share_usd=share, spread_cap_usd=share * spec.explore_models)
        if models:
            # R34, warm start: never open slower than the fixed fleet compared with -- the
            # cheapest model up to open_n machines in all (the floor above counted), as many
            # as half the slots and a quarter of the budget in first slices of its best offer.
            g0, o0 = models[0]
            first_usd = unseen_dph(o0.dph_total) * (max(spec.slice_s, _boot_window_s(spec))
                                                    + spec.billing_tail_s) / 3600.0
            open_n = min(spec.max_machines // 2,
                         math.floor(WARM_START_FRAC * budget / first_usd + 1e-9))
            have = sum(gpu_key(r.offer.gpu_name) == g0 for r in rents)
            for o in eligible:
                if len(rents) >= count or have >= open_n:
                    break
                if gpu_key(o.gpu_name) != g0 or o.machine_id in hosts:
                    continue
                s = fits(o)
                if s is None:
                    break  # cheapest first: no later offer fits either
                have += 1
                take(o, s, (
                    f"warm start: offer {o.offer_id} (host {o.machine_id}, {o.gpu_name}) at "
                    f"${o.dph_total:.3f}/h, the cheapest model per hour, machine {have} of "
                    f"{open_n} = min({spec.max_machines} slots // 2, {WARM_START_FRAC:.0%} of "
                    f"the budget over its ${first_usd:.4f} first slice) -- what a fixed fleet "
                    "would rent, so a normal rent"
                ), False, pred.predict(o), None, None, None, warm_start_n=float(open_n))
    else:
        proj = plan.projection(spec)
        cands = [
            _Cand(o, p, plan.p_dead(o.gpu_name), plan.boot_usd(o))
            for o in eligible
            if (p := pred.predict(o)).usd_per_cycle is not None and p.cps is not None
        ]
        div = _diversify(spec, state, now, pred, fleet, count)
        by_value, value_proj = _fill(spec, plan, _value_order(cands), count=count,
                                     committed=committed, hosts=hosts, proj=proj,
                                     diversify=div)
        if cands and not _near_end(plan, proj):
            # R30: the money runs out before the slots -> rank by $ per cycle; the slots run out
            # first, headroom left -> rank by speed (each still within the limit).
            short = by_value.money_cut and len(by_value.picks) < count
            regime = "budget-bound" if short else "cap-bound"
        chosen, proj = (
            (by_value, value_proj)
            if regime == "budget-bound"
            else _fill(spec, plan, _speed_order(cands), count=count, committed=committed,
                       hosts=hosts, proj=proj, diversify=div)
        )
        for c, s, before, after in chosen.picks:
            o, p = c.offer, c.pred
            upc, cps = c.upc, c.cps
            why = (
                f"budget-bound, best predicted value: offer {o.offer_id} (host {o.machine_id}, "
                f"{o.gpu_name}) at ${o.dph_total:.3f}/h, ${upc * 1e9:.4g} per 1e9 cycles at "
                f"{cps:.4g} cycles/s"
                if regime == "budget-bound" else
                f"cap-bound, fastest predicted: offer {o.offer_id} (host {o.machine_id}, "
                f"{o.gpu_name}) at ${o.dph_total:.3f}/h, {cps:.4g} cycles/s at "
                f"${upc * 1e9:.4g} per 1e9 cycles"
            )
            take(o, s, (
                f"{why} ({p.basis}, n={p.n}; dead launches p={c.p_dead:.2f}); projected total "
                f"${after.total_usd or 0.0:.4f} with it <= ${limit:.4f} (budget less "
                f"{spec.reserve_frac:.0%} reserve); {plan.remaining:.4g} cycles left, "
                + (f"{before.finish_s:.0f}s at the fleet's rate (> 2 x {plan.boot_s:.0f}s "
                   "median boot)" if before.finish_s is not None else "no fleet rate yet")
                + (f"; at most {div.half} of the free slots per model until two models are "
                   "verified (R36)" if div is not None else "")
            ), False, p, before, after, c.boot_usd,
                diversify_half_slots=float(div.half) if div is not None else None)
        added, extra = chosen.added, chosen.extra

        # One model explored at a time: a machine rented to measure a model (explore_usd > 0)
        # that has not measured it yet. The baseline's rent (R33) is not one. A model with a
        # machine in the fleet is being measured already.
        exploring = any(m.explore_usd > 0 and pred.model(m.gpu_name) is None for m in fleet)
        in_fleet = {gpu_key(m.gpu_name) for m in fleet}
        if not exploring and len(rents) < count and not _near_end(plan, proj):
            for o in eligible:
                if pred.model(o.gpu_name) is not None or o.machine_id in hosts:
                    continue
                if gpu_key(o.gpu_name) in in_fleet:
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
            # With nothing measured that fits, it is the cheapest offer: the baseline's choice,
            # a normal rent like the spread's floor (R33).
            what = (f"the best predicted value (${(p.usd_per_cycle or 0) * 1e9:.4g} per 1e9 "
                    f"cycles, {p.basis}, n={p.n})" if p.usd_per_cycle is not None
                    else "the cheapest offer per hour, the baseline's choice")
            take(o, s, (
                f"the fleet is empty and {pending} tasks are pending: offer {o.offer_id} (host "
                f"{o.machine_id}, {o.gpu_name}) at ${o.dph_total:.3f}/h, {what}, whatever the "
                "projection says -- the run works until the budget stops it, never waits at $0"
            ), False, p, None, None, None)
            break
    return rents, regime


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
        if not value_out and offers is not None and not out and not any(
            m.phase is MachinePhase.releasing for m in live
        ):
            swap, plan = _upgrade(
                spec, state, now, pred, plan, live=live,
                fleet=[m for m in live if m.phase is not MachinePhase.releasing],
                idle={m.key for m in idle}, pending=len(pending), offers=offers,
            )
            value_out += [swap] if swap is not None else []
        dropped = {r.machine_key for r in value_out}
        # A machine released for value (or an upgrade) needs no more slice: its extend is
        # taken back.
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
    regime: str | None = None
    if offers is not None and queue:
        ending = {d.machine_key for d in destroys} | {r.machine_key for r in releases}
        fleet = [m for m in live if m.key not in ending and m.phase is not MachinePhase.releasing]
        booting = [m for m in fleet if m.ready_at is None]
        if optimize and pred is not None and plan is not None:
            rents, regime = _optimize_rentals(
                spec, state, offers, pred=pred, plan=plan, fleet=fleet,
                count=min(len(queue) - len(booting), spec.max_machines - len(live)),
                uncommitted=budget - committed, pending=len(queue), now=now,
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

    if optimize and plan is not None:
        # Every optimise Rent and Release says which regime it was decided in (R30); the
        # value and upgrade releases carry their own.
        code = REGIME_CODE[regime or _headroom_regime(spec, plan)]
        rents = [r if "regime_code" in r.numbers
                 else replace(r, numbers={**r.numbers, "regime_code": code}) for r in rents]
        releases = [r if "regime_code" in r.numbers
                    else replace(r, numbers={**r.numbers, "regime_code": code}) for r in releases]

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
            deadline_at=_deadline(now, action.slice_usd, unseen_dph(o.dph_total), tail),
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
