"""Pure fleet decisions (Task 5): fixed mode, hand-out, leases, failure attribution, budget slices.

Nothing here touches Vast, R2 or a clock: ``now`` is passed in, offers are hand-built ``Offer``s
and the world is a seeded simulation.
"""

from __future__ import annotations

import json
import math
import random
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest

from lab.fleet.decide import (
    BOOT_GAP_GRACE_TICKS,
    DESTROY_LEAD_TICKS,
    MODEL_PRICE_MULT,
    Assign,
    Destroy,
    Extend,
    Observation,
    Release,
    Rent,
    Skip,
    StopAll,
    _eligible_split,
    apply_action,
    adopt_instance,
    apply_observation,
    decide,
    initial_state,
    slice_deadline,
)
from lab.fleet.predict import gpu_key, machine_rate_cps, median_boot_s
from lab.fleet.model import (
    FleetMode,
    FleetSpec,
    FleetState,
    FleetTask,
    MachinePhase,
    MachineStatus,
    ResultRecord,
    TaskState,
    unseen_dph,
)
from lab.fleet.providers.base import ProviderTraits
from lab.fleet.vast import Offer

from fleet_pin import canon_actions, digest, load_pin

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
RUN = "20261217-120000-a1b2c3"


def _spec(n_tasks: int = 3, **kw: object) -> FleetSpec:
    base: dict[str, object] = dict(
        run_id=RUN, project="laboratory", command="python experiments/x.py",
        tasks=[FleetTask(task_id=f"t{i}", overrides=[f"seed={i}"], seed=i, cycles=100.0)
               for i in range(n_tasks)],
        budget_usd=8.0, mode=FleetMode.fixed, accelerators=["RTX_4090"], machines=2, image="img",
    )
    base.update(kw)
    return FleetSpec(**base)  # type: ignore[arg-type]


def _offer(oid: int, dph: float, gpu: str = "RTX 4090", machine_id: int | None = None) -> Offer:
    return Offer(
        offer_id=oid, machine_id=machine_id if machine_id is not None else 10_000 + oid,
        gpu_name=gpu, num_gpus=1, dph_total=dph, reliability=0.99, cpu_cores=16.0,
        compute_cap=890, cuda_max_good=12.8, disk_gb=100.0, inet_down_cost_per_gb=0.001,
        geolocation="US", dlperf=50.0,
    )


def _full_slice(spec: FleetSpec, dph: float) -> float:
    """A rent's slice of ``slice_s`` at an offer of ``dph``: priced as unseen (R39)."""
    return unseen_dph(dph) * (spec.slice_s + spec.billing_tail_s) / 3600


def _rent(spec: FleetSpec, st: FleetState, offer: Offer, now: datetime, instance_id: int,
          slice_usd: float | None = None) -> tuple[FleetState, str]:
    """Rent through the real apply path; returns the new state and the machine key."""
    key = f"m{st.next_machine_index:02d}"
    s = slice_usd if slice_usd is not None else _full_slice(spec, offer.dph_total)
    st = apply_action(spec, st, Rent(offer=offer, slice_usd=s, reason="test"), now,
                      instance_id=instance_id)
    return st, key


def _status(key: str, phase: str, at: datetime, task: str | None = None,
            attempt: int | None = None, seq: int = 1) -> MachineStatus:
    return MachineStatus.model_validate(dict(
        machine_key=key, seq_seen=seq, phase=phase, task_id=task, attempt=attempt,
        cycles_done=None, rate_cps=None, last_log_line=None, heartbeat_at=at, error=None,
    ))


def _result(task: str, n: int, key: str, at: datetime, exit_code: int = 0,
            cycles: float | None = 100.0, start: datetime | None = None) -> ResultRecord:
    """A result ended at ``at``, started at ``start`` (default: 30 s before)."""
    return ResultRecord(
        task_id=task, attempt=n, machine_key=key, exit_code=exit_code, cycles=cycles,
        started_at=start or at - timedelta(seconds=30), ended_at=at, files={},
        self_check="none",
    )


def _obs(*, alive: set[int] | None, statuses: dict[str, MachineStatus | None] | None = None,
         results: dict[tuple[str, int], ResultRecord | None] | None = None,
         verified: dict[tuple[str, int], bool] | None = None,
         billed: dict[str, float] | None = None,
         keys: dict[int, str] | None = None) -> Observation:
    return Observation(statuses=statuses or {}, results=results or {}, verified=verified or {},
                       instances_alive=alive, billed_dph=billed or {}, instance_keys=keys)


def _committed(st: FleetState, spec: FleetSpec, now: datetime) -> float:
    return st.committed_usd(now, billing_tail_s=spec.billing_tail_s)


def _of(actions: list, cls: type) -> list:  # type: ignore[type-arg]
    return [a for a in actions if isinstance(a, cls)]


def _ready_fleet(
    spec: FleetSpec, n: int, dph: float = 0.5
) -> tuple[FleetState, list[str], datetime]:
    """n machines rented at T0 that reported idle at T0+60s (instance ids 5000..)."""
    st = initial_state(spec)
    keys = []
    for i in range(n):
        st, key = _rent(spec, st, _offer(100 + i, dph), T0, instance_id=5000 + i)
        keys.append(key)
    t1 = T0 + timedelta(seconds=60)
    st = apply_observation(st, _obs(alive={5000 + i for i in range(n)},
                                    statuses={k: _status(k, "idle", t1) for k in keys}), spec, t1)
    assert all(st.machines[k].phase is MachinePhase.idle for k in keys)
    return st, keys, t1


def _run_and_finish(spec: FleetSpec, st: FleetState, key: str, task: str, n: int, at: datetime,
                    *, alive: set[int], exit_code: int = 0, verified: bool | None = True,
                    others: dict[str, MachineStatus | None] | None = None) -> FleetState:
    """Assign ``task`` attempt ``n`` to ``key`` at ``at`` and observe its result 60 s later."""
    st = apply_action(spec, st, Assign(key, task, n, reason="test"), at)
    t = at + timedelta(seconds=60)
    statuses = {key: _status(key, "idle", t), **(others or {})}
    ver = {} if verified is None else {(task, n): verified}
    return apply_observation(
        st, _obs(alive=alive, statuses=statuses,
                 results={(task, n): _result(task, n, key, t, exit_code=exit_code)},
                 verified=ver),
        spec, t)


# --------------------------------------------------------------------------------------------
# Fixed mode: renting


def test_fixed_mode_rents_cheapest_offers_of_model_up_to_n() -> None:
    sp = _spec(n_tasks=5, machines=2)
    st = initial_state(sp)
    offers = [
        _offer(1, 0.20, gpu="RTX 3090"),   # cheaper, wrong model
        _offer(2, 0.55),
        _offer(3, 0.40),
        _offer(4, 0.41),
        _offer(5, 0.10, gpu="A100 SXM4"),  # cheapest, wrong model
    ]
    acts = decide(sp, st, offers, T0)
    rents = _of(acts, Rent)
    assert [r.offer.offer_id for r in rents] == [3, 4]
    for r in rents:
        # the slice pays for slice_s of run -- or the boot window (allowance + destroy lead) if
        # longer, as with the defaults (fix round 5) -- plus Vast's billing tail (R10)
        run_s = max(sp.slice_s, sp.boot_allowance_s + 2 * sp.tick_s)
        assert run_s == 1260
        # ... priced at the offer x 1.10 until a listing shows the billed price (R39)
        assert r.slice_usd == pytest.approx(
            unseen_dph(r.offer.dph_total) * (run_s + sp.billing_tail_s) / 3600)
        assert r.reason
    sp_long = _spec(n_tasks=5, machines=2, slice_s=3600)  # slice_s longer: slice_s it is
    (r, _) = _of(decide(sp_long, initial_state(sp_long), offers, T0), Rent)
    assert r.slice_usd == pytest.approx(_full_slice(sp_long, r.offer.dph_total))

    # One already rented (still booting): top up to 2, never the offer already taken.
    st2 = apply_action(sp, st, rents[0], T0, instance_id=7001)
    assert [r.offer.offer_id for r in _of(decide(sp, st2, offers, T0 + timedelta(seconds=30)),
                                          Rent)] == [4]
    # Fleet full: nothing more.
    st3 = apply_action(sp, st2, rents[1], T0, instance_id=7002)
    assert _of(decide(sp, st3, offers, T0 + timedelta(seconds=30)), Rent) == []

    # Never more machines than there is work for.
    sp1 = _spec(n_tasks=1, machines=3)
    assert len(_of(decide(sp1, initial_state(sp1), offers, T0), Rent)) == 1


def test_fixed_fleet_larger_than_max_machines_rents_all_of_it() -> None:
    """Live run ``20261221-172815-265d20`` asked for ``--machines 30`` with no ``--max-machines``
    and never held more than 20: fixed mode capped its live machines at ``max_machines`` (the
    default 20, an optimise-mode ceiling the confirm prompt never mentioned -- it said "fixed:
    30 x RTX5080"). A fixed fleet's size is ``--machines``: ``max_machines`` only ever adds
    headroom above it, never holds it below. A full fleet still rents nothing more, and a fleet
    within the cap decides as it always did (``test_fixed_mode_decisions_unchanged``)."""
    sp = _spec(n_tasks=100, machines=30, budget_usd=50.0)
    assert sp.max_machines == 20  # the default the live run had
    offers = [_offer(i, 0.20 + 0.001 * i) for i in range(1, 41)]
    st = initial_state(sp)
    rents = _of(decide(sp, st, offers, T0), Rent)
    assert [r.offer.offer_id for r in rents] == list(range(1, 31))  # the 30 cheapest
    for i, r in enumerate(rents):
        st = apply_action(sp, st, r, T0, instance_id=7000 + i)
    assert sum(m.ended_at is None for m in st.machines.values()) == 30
    assert _of(decide(sp, st, offers, T0 + timedelta(seconds=30)), Rent) == []  # full
    # a max_machines above --machines is headroom, as before: never more than --machines rented
    sp_wide = _spec(n_tasks=100, machines=30, budget_usd=50.0, max_machines=40)
    assert len(_of(decide(sp_wide, initial_state(sp_wide), offers, T0), Rent)) == 30


def test_no_rent_when_offers_none() -> None:
    sp = _spec(n_tasks=4, machines=3, boot_allowance_s=600, slice_s=3600)
    st = initial_state(sp)
    assert _of(decide(sp, st, None, T0), Rent) == []
    # Vast unreadable never blocks a destruction: a dead launch is still destroyed.
    st, key = _rent(sp, st, _offer(1, 0.5), T0, instance_id=9001)
    t = T0 + timedelta(seconds=600)
    st = apply_observation(st, _obs(alive=None), sp, t)
    acts = decide(sp, st, None, t)
    assert _of(acts, Rent) == []
    assert [d.machine_key for d in _of(acts, Destroy)] == [key]


def test_initial_slice_is_capped_by_uncommitted_budget_and_has_a_floor() -> None:
    dph = 0.60
    # Budget below a full slice: the slice is what is left.
    sp = _spec(n_tasks=2, machines=1, budget_usd=0.20)
    (r,) = _of(decide(sp, initial_state(sp), [_offer(1, dph)], T0), Rent)
    assert r.slice_usd == pytest.approx(0.20)
    # Less than the tail plus a minimum useful run (at the unseen price, R39): no rental at all.
    floor = unseen_dph(dph) * (sp.billing_tail_s + 300) / 3600
    assert floor < 0.20
    sp_tiny = _spec(n_tasks=2, machines=1, budget_usd=floor * 0.99)
    assert _of(decide(sp_tiny, initial_state(sp_tiny), [_offer(1, dph)], T0), Rent) == []


@pytest.mark.parametrize("mode", [FleetMode.fixed, FleetMode.optimize])
def test_refused_offer_never_chosen_again(mode: FleetMode) -> None:
    """Task 13-live, run 2: an offer Vast refused (410 Gone) at 06:04 was chosen again at 06:17
    and refused again. A refused create recorded no machine, and the offer was dropped only
    from the loop's cached search, which the next search replaced. Now a refusal is recorded
    in the state (``refused_offer_ids``) and the offer is never eligible again in the run, in
    either mode; an "outcome unknown" create is unchanged (a machine, adopted by label)."""
    kw: dict[str, object] = (
        {} if mode is FleetMode.fixed
        else dict(mode=mode, accelerators=None, machines=None, max_machines=2))
    sp = _spec(n_tasks=4, **kw)
    st0 = initial_state(sp)
    offers = [_offer(1, 0.20), _offer(2, 0.25), _offer(3, 0.30)]
    first = _of(decide(sp, st0, offers, T0), Rent)[0]
    assert first.offer.offer_id == 1
    st = apply_action(sp, st0, first, T0, offer_refused=True)  # Vast refused it: nothing created
    assert st.refused_offer_ids == [1]
    assert st.machines == {} and st.next_machine_index == 2
    # the next search lists offer 1 again: it is not rented, the next cheapest is
    t1 = T0 + timedelta(seconds=150)
    again = _of(decide(sp, st, offers, t1), Rent)
    assert again and again[0].offer.offer_id == 2
    assert 1 not in [r.offer.offer_id for r in again]
    assert _of(decide(sp, st, [_offer(1, 0.20)], t1), Rent) == []
    # the state round-trips the refusals
    assert FleetState.model_validate_json(st.model_dump_json()).refused_offer_ids == [1]
    # an unknown outcome is not a refusal: the machine is kept, the offer used (as before)
    st_u = apply_action(sp, st0, first, T0, rent_unknown=True)
    assert st_u.refused_offer_ids == [] and st_u.machines["m01"].instance_id is None
    # nothing created, but not the offer's refusal (a 429, or no status): not memoised, the
    # offer stays eligible -- and the money is as for any refusal: nothing recorded
    st_r = apply_action(sp, st0, first, T0, offer_refused=False)
    assert st_r.refused_offer_ids == [] and st_r.machines == {} and st_r.next_machine_index == 2
    assert _of(decide(sp, st_r, offers, t1), Rent)[0].offer.offer_id == 1


def test_a_rent_that_created_nothing_must_say_whether_the_offer_was_refused() -> None:
    """Final review minor 5: ``offer_refused`` has no default. A Rent recorded as having created
    nothing without it raises, so a future caller can neither strike an offer for the run by
    accident (the old default, True: fail closed) nor leave it eligible by accident; every
    other record is untouched by it."""
    sp = _spec(n_tasks=2)
    st0 = initial_state(sp)
    first = _of(decide(sp, st0, [_offer(1, 0.20)], T0), Rent)[0]
    with pytest.raises(ValueError, match="offer_refused"):
        apply_action(sp, st0, first, T0)
    assert apply_action(sp, st0, first, T0, instance_id=5000).machines["m01"].instance_id == 5000
    assert apply_action(sp, st0, first, T0, rent_unknown=True).machines["m01"].instance_id is None


def test_fixed_mode_has_no_model_price_guard() -> None:
    """Task 14 pre-review: the per-model price guard is optimise mode's. A fixed fleet still
    rents its model's offers in price order, one at 10x the cheapest included, and logs no
    skip."""
    sp = _spec(n_tasks=6, machines=3)
    offers = [_offer(1, 0.20), _offer(2, 0.25), _offer(3, 2.0)]
    acts = decide(sp, initial_state(sp), offers, T0)
    assert [r.offer.offer_id for r in _of(acts, Rent)] == [1, 2, 3]
    assert not _of(acts, Skip)


def test_old_state_without_refused_offers_loads() -> None:
    """A state saved before Task 14 has no ``refused_offer_ids``: it loads with none."""
    old = {"spec_digest": "x", "next_machine_index": 3, "machines": {}, "tasks": {},
           "stopped_reason": None, "observed_at": None}
    st = FleetState.model_validate(old)
    assert st.refused_offer_ids == []
    st2 = FleetState.model_validate_json(json.dumps(old))
    assert st2.refused_offer_ids == [] and st2.next_machine_index == 3


# --------------------------------------------------------------------------------------------
# Hand-out, leases, failure attribution


def test_lease_expiry_requeues_task() -> None:
    sp = _spec(n_tasks=1, machines=2, lease_s=300)
    st, (m1, m2), t1 = _ready_fleet(sp, 2)
    alive = {5000, 5001}
    assigns = _of(decide(sp, st, [], t1), Assign)
    assert [(a.machine_key, a.task_id, a.attempt) for a in assigns] == [(m1, "t0", 1)]
    st = apply_action(sp, st, assigns[0], t1)

    # Heartbeats about the attempt renew the lease.
    t2 = t1 + timedelta(seconds=200)
    st = apply_observation(st, _obs(alive=alive, statuses={
        m1: _status(m1, "running", t2, "t0", 1), m2: _status(m2, "idle", t2)}), sp, t2)
    assert st.tasks["t0"].attempts[-1].outcome == "running"
    # An unreadable status is no news: it never expires a lease (the loop ticking all along).
    t3 = t2 + timedelta(seconds=400)
    for now in [t2 + timedelta(seconds=30 * i) for i in range(1, 14)] + [t3]:
        st = apply_observation(st, _obs(alive=alive, statuses={
            m1: None, m2: _status(m2, "idle", now)}), sp, now)
    assert st.tasks["t0"].state is TaskState.assigned
    # A readable status whose last word on the attempt is older than the lease: lost.
    st = apply_observation(st, _obs(alive=alive, statuses={
        m1: _status(m1, "running", t2, "t0", 1), m2: _status(m2, "idle", t3)}), sp, t3)
    task = st.tasks["t0"]
    assert task.state is TaskState.pending
    assert task.attempts[0].outcome == "lost"

    acts = decide(sp, st, [], t3)
    # Retried with a fresh attempt number, on the idle machine, never on the busy/silent one.
    assert [(a.machine_key, a.task_id, a.attempt) for a in _of(acts, Assign)] == [(m2, "t0", 2)]
    assert all(a.reason for a in acts)


def test_task_failed_on_two_machines_is_tasks_fault() -> None:
    sp = _spec(n_tasks=2, machines=2, max_attempts=3)
    st, (m1, m2), t = _ready_fleet(sp, 2)
    alive = {5000, 5001}
    idle2 = {m2: _status(m2, "idle", t + timedelta(seconds=60))}
    st = _run_and_finish(sp, st, m1, "t0", 1, t, alive=alive, exit_code=1, others=idle2)
    # Until t0 fails elsewhere, m1 is suspected.
    assert st.machines[m1].consecutive_task_failures == 1

    t += timedelta(seconds=60)
    st = _run_and_finish(sp, st, m2, "t0", 2, t, alive=alive, exit_code=1)
    # t0 failed on two machines: the task's fault, neither host is blamed (retroactively too).
    assert st.machines[m1].consecutive_task_failures == 0
    assert st.machines[m2].consecutive_task_failures == 0
    assert st.tasks["t0"].state is TaskState.pending  # still has an attempt left

    t += timedelta(seconds=60)
    st = _run_and_finish(sp, st, m1, "t1", 1, t, alive=alive, exit_code=1)
    # m1 has now failed two different tasks in a row, but one of them is t0's own fault.
    assert st.machines[m1].consecutive_task_failures == 1
    t += timedelta(seconds=60)
    acts = decide(sp, st, [], t)
    assert _of(acts, Release) == [] and _of(acts, Destroy) == []

    # max_attempts: the third failure fails the task, and it is never handed out again.
    st = _run_and_finish(sp, st, m2, "t0", 3, t, alive=alive, exit_code=1)
    assert st.tasks["t0"].state is TaskState.failed
    assert st.machines[m2].consecutive_task_failures == 0
    acts = decide(sp, st, [], t + timedelta(seconds=60))
    assert all(a.task_id != "t0" for a in _of(acts, Assign))


def test_machine_failing_two_tasks_is_released() -> None:
    sp = _spec(n_tasks=3, machines=2)
    st, (m1, m2), t = _ready_fleet(sp, 2)
    alive = {5000, 5001}
    st = _run_and_finish(sp, st, m1, "t0", 1, t, alive=alive, exit_code=1)
    t += timedelta(seconds=60)
    st = _run_and_finish(sp, st, m1, "t1", 1, t, alive=alive, exit_code=1)
    t += timedelta(seconds=60)
    assert st.machines[m1].consecutive_task_failures == 2
    # The tasks are not blamed: both go back to the queue.
    assert st.tasks["t0"].state is TaskState.pending and st.tasks["t1"].state is TaskState.pending

    acts = decide(sp, st, [], t)
    rel = _of(acts, Release)
    assert [(r.machine_key, r.strike) for r in rel] == [(m1, True)]
    assert "t0" in rel[0].reason and "t1" in rel[0].reason
    assert all(a.machine_key != m1 for a in _of(acts, Assign))
    # m2 picks up the queue head (t0 never failed there).
    assert [(a.machine_key, a.task_id, a.attempt) for a in _of(acts, Assign)] == [(m2, "t0", 2)]

    # An ok in between resets the streak.
    sp2 = _spec(n_tasks=3, machines=1)
    st, (k,), t = _ready_fleet(sp2, 1)
    st = _run_and_finish(sp2, st, k, "t0", 1, t, alive={5000}, exit_code=1)
    st = _run_and_finish(sp2, st, k, "t1", 1, t + timedelta(seconds=60), alive={5000})
    st = _run_and_finish(sp2, st, k, "t2", 1, t + timedelta(seconds=120), alive={5000}, exit_code=1)
    assert st.machines[k].consecutive_task_failures == 1


def test_wrong_result_destroys_machine_and_requeues() -> None:
    sp = _spec(n_tasks=3, machines=2)
    st, (m1, m2), t = _ready_fleet(sp, 2)
    alive = {5000, 5001}
    # m1 uploads t0; its verification has not come back yet.
    st = _run_and_finish(sp, st, m1, "t0", 1, t, alive=alive, verified=None)
    a0 = st.tasks["t0"].attempts[0]
    assert a0.outcome == "running" and a0.ended_at is not None
    assert st.machines[m1].phase is MachinePhase.idle  # results uploaded: free for the next task
    # m1's next result fails verification.
    t += timedelta(seconds=60)
    st = _run_and_finish(sp, st, m1, "t1", 1, t, alive=alive, verified=False)
    assert st.tasks["t1"].attempts[0].outcome == "wrong"
    # Its other unverified result is redone, not trusted.
    assert st.tasks["t0"].attempts[0].outcome == "lost"
    assert st.tasks["t0"].state is TaskState.pending and st.tasks["t1"].state is TaskState.pending

    t += timedelta(seconds=60)
    acts = decide(sp, st, [], t)
    (d,) = _of(acts, Destroy)
    assert d.machine_key == m1 and d.strike is True and "wrong" in d.reason
    assert all(a.machine_key != m1 for a in _of(acts, Assign))
    assert [(a.machine_key, a.task_id, a.attempt) for a in _of(acts, Assign)] == [(m2, "t0", 2)]

    # A verification that arrives late for the redone attempt is not accepted.
    st = apply_observation(st, _obs(alive=alive, results={("t0", 1): _result("t0", 1, m1, t)},
                                    verified={("t0", 1): True}), sp, t)
    assert st.tasks["t0"].state is TaskState.pending

    # The destroy is retried every tick until the listing confirms it, struck only once.
    st = apply_action(sp, st, d, t, destroy_outcome="unknown")
    t += timedelta(seconds=30)
    st = apply_observation(st, _obs(alive=alive), sp, t)
    (d2,) = _of(decide(sp, st, [], t), Destroy)
    assert d2.machine_key == m1 and d2.strike is False


def test_dead_launch_destroyed_after_boot_allowance() -> None:
    sp = _spec(n_tasks=2, machines=1, boot_allowance_s=600, slice_s=3600)
    st = initial_state(sp)
    st, key = _rent(sp, st, _offer(1, 0.5), T0, instance_id=9001)
    t = T0 + timedelta(seconds=599)
    st_b = apply_observation(st, _obs(alive={9001}, statuses={key: _status(key, "syncing", t)}),
                             sp, t)
    assert _of(decide(sp, st_b, [], t), Destroy) == []
    t = T0 + timedelta(seconds=600)
    st_d = apply_observation(st_b, _obs(alive={9001}, statuses={key: None}), sp, t)
    (d,) = _of(decide(sp, st_d, [], t), Destroy)
    assert d.machine_key == key and d.strike is True and "boot" in d.reason
    # A machine that came up in time is not a dead launch.
    st_ok = apply_observation(st, _obs(alive={9001}, statuses={key: _status(key, "idle", t)}),
                              sp, t)
    assert _of(decide(sp, st_ok, [], t), Destroy) == []


def test_idle_machines_released_when_queue_empty() -> None:
    sp = _spec(n_tasks=1, machines=2)
    st, (m1, m2), t = _ready_fleet(sp, 2)
    acts = decide(sp, st, [], t)
    assert [(a.machine_key, a.task_id) for a in _of(acts, Assign)] == [(m1, "t0")]
    assert [(r.machine_key, r.strike) for r in _of(acts, Release)] == [(m2, False)]
    for a in acts:
        st = apply_action(sp, st, a, t)
    assert st.machines[m2].phase is MachinePhase.releasing
    # Released but still listed a tick later: escalate to a destroy by id. Still live meanwhile.
    t2 = t + timedelta(seconds=30)
    st = apply_observation(st, _obs(alive={5000, 5001}), sp, t2)
    assert st.machines[m2].ended_at is None
    assert [d.machine_key for d in _of(decide(sp, st, [], t2), Destroy)] == [m2]
    # Gone from two readable listings in a row (one could be a partial listing): ended.
    st = apply_observation(st, _obs(alive={5000}), sp, t2 + timedelta(seconds=30))
    assert st.machines[m2].ended_at is None
    st = apply_observation(st, _obs(alive={5000}), sp, t2 + timedelta(seconds=60))
    assert st.machines[m2].phase is MachinePhase.ended


# --------------------------------------------------------------------------------------------
# Money: destroys, stop, extend, billed price


def test_unconfirmed_destroy_keeps_machine_live_in_budget() -> None:
    sp = _spec(n_tasks=1, machines=1)
    st, (k,), t = _ready_fleet(sp, 1)
    slice_usd = st.machines[k].slice_usd
    st = apply_action(sp, st, Destroy(k, reason="test"), t, destroy_outcome="confirmed")
    # The API said "confirmed" but the listing is unreadable: not ended, slice still committed.
    t2 = t + timedelta(seconds=30)
    st = apply_observation(st, _obs(alive=None), sp, t2)
    assert st.machines[k].ended_at is None and st.machines[k].phase is MachinePhase.releasing
    assert _committed(st, sp, t2) == pytest.approx(slice_usd)
    # Still listed: still live, destroy retried.
    st = apply_observation(st, _obs(alive={5000}), sp, t2)
    assert st.machines[k].ended_at is None
    assert [d.machine_key for d in _of(decide(sp, st, [], t2), Destroy)] == [k]
    # A readable listing without it, after a confirmed destroy: ended, and it commits what it
    # cost, billing tail included. (After an unconfirmed one it takes two: see below.)
    t3 = t2 + timedelta(seconds=30)
    st = apply_observation(st, _obs(alive=set()), sp, t3)
    m = st.machines[k]
    assert m.phase is MachinePhase.ended and m.ended_at == t3
    assert _committed(st, sp, t3) == pytest.approx(
        m.dph * ((t3 - T0).total_seconds() + sp.billing_tail_s) / 3600)
    for verdict in ("failed", "unknown"):
        st2, (k2,), t = _ready_fleet(sp, 1)
        st2 = apply_action(sp, st2, Destroy(k2, reason="test"), t, destroy_outcome=verdict)
        st2 = apply_observation(st2, _obs(alive=set()), sp, t + timedelta(seconds=30))
        assert st2.machines[k2].ended_at is None, verdict  # could be a partial listing


def test_stop_all_at_budget() -> None:
    sp = _spec(n_tasks=2, machines=1, budget_usd=1.0)
    st = initial_state(sp)
    st, key = _rent(sp, st, _offer(1, 1.0), T0, instance_id=9001, slice_usd=1.0)
    # The box outlived its slice (its own watchdog failed) and the listing still shows it.
    t = T0 + timedelta(hours=2)
    st = apply_observation(st, _obs(alive={9001}, statuses={key: _status(key, "idle", t)}), sp, t)
    # The overrun is counted, never hidden.
    assert _committed(st, sp, t) > sp.budget_usd
    acts = decide(sp, st, [_offer(2, 0.10)], t)
    assert isinstance(acts[0], StopAll) and "budget" in acts[0].reason
    assert [d.machine_key for d in _of(acts, Destroy)] == [key]
    assert not _of(acts, Rent) and not _of(acts, Assign) and not _of(acts, Extend)
    # Once stopped: only destroys of what is still live, every tick.
    for a in acts:
        st = apply_action(sp, st, a, t, destroy_outcome="unknown")
    assert st.stopped_reason
    again = decide(sp, st, [_offer(2, 0.10)], t + timedelta(seconds=30))
    assert [type(a) for a in again] == [Destroy]


def test_stop_all_when_tasks_terminal_or_budget_exhausted() -> None:
    sp = _spec(n_tasks=1, machines=1)
    st, (k,), t = _ready_fleet(sp, 1)
    st = _run_and_finish(sp, st, k, "t0", 1, t, alive={5000})
    assert st.tasks["t0"].state is TaskState.verified
    acts = decide(sp, st, [_offer(9, 0.1)], t + timedelta(seconds=60))
    assert isinstance(acts[0], StopAll) and "terminal" in acts[0].reason
    assert [d.machine_key for d in _of(acts, Destroy)] == [k]

    # No machine left and what is left of the budget cannot buy a useful slice: stop.
    sp2 = _spec(n_tasks=2, machines=1, budget_usd=0.40)
    st2 = initial_state(sp2)
    st2, k2 = _rent(sp2, st2, _offer(1, 1.0), T0, instance_id=9001, slice_usd=0.38)
    st2 = apply_observation(st2, _obs(alive=set()), sp2, T0 + timedelta(seconds=870))
    st2 = apply_observation(st2, _obs(alive=set()), sp2, T0 + timedelta(seconds=900))
    assert st2.machines[k2].phase is MachinePhase.ended
    acts2 = decide(sp2, st2, [_offer(2, 1.0)], T0 + timedelta(seconds=900))
    assert [type(a) for a in acts2] == [StopAll] and "exhausted" in acts2[0].reason
    # With Vast unreadable nobody can tell: wait rather than stop.
    assert decide(sp2, st2, None, T0 + timedelta(seconds=900)) == []


def test_extend_never_exceeds_budget() -> None:
    sp = _spec(n_tasks=2, machines=1, budget_usd=0.30, slice_s=1200)
    st, (k,), t = _ready_fleet(sp, 1, dph=0.5)
    first = st.machines[k].slice_usd
    assert first == pytest.approx(unseen_dph(0.5) * (1200 + sp.billing_tail_s) / 3600)
    st = apply_action(sp, st, Assign(k, "t0", 1, reason="test"), t)
    # 500 s of slice left (< slice_s/2) with a task running: extend, by no more than is left.
    t = T0 + timedelta(seconds=700)
    st = apply_observation(st, _obs(alive={5000}, statuses={k: _status(k, "running", t, "t0", 1)}),
                           sp, t)
    (e,) = _of(decide(sp, st, [], t), Extend)
    assert e.machine_key == k and e.add_usd == pytest.approx(0.30 - first)
    st = apply_action(sp, st, e, t)
    assert _committed(st, sp, t) <= sp.budget_usd + 1e-12
    assert st.machines[k].deadline_at == slice_deadline(st.machines[k], sp.billing_tail_s)
    assert st.machines[k].deadline_at > T0 + timedelta(seconds=1200)

    # Fully committed: no further extension, and the box is destroyed before its slice runs out.
    t = st.machines[k].deadline_at - timedelta(seconds=30)
    st = apply_observation(st, _obs(alive={5000}, statuses={k: _status(k, "running", t, "t0", 1)}),
                           sp, t)
    acts = decide(sp, st, [], t)
    assert _of(acts, Extend) == []
    assert [d.machine_key for d in _of(acts, Destroy)] == [k]


def test_restarted_worker_stuck_booting_is_not_extended() -> None:
    """Ready once, then back to syncing (onstart restarted the worker): never a dead launch, so
    only its slice bounds it -- extending it while tasks wait would let a restart loop bill on."""
    sp = _spec(n_tasks=2, machines=1, slice_s=1200)
    st, (k,), _ = _ready_fleet(sp, 1)
    t = T0 + timedelta(seconds=700)  # 500 s of slice left, < slice_s / 2, tasks pending
    st = apply_observation(st, _obs(alive={5000}, statuses={k: _status(k, "syncing", t)}), sp, t)
    assert st.machines[k].phase is MachinePhase.booting and st.machines[k].ready_at is not None
    assert _of(decide(sp, st, [], t), Extend) == []
    near = st.machines[k].deadline_at - timedelta(seconds=30)
    (d,) = _of(decide(sp, st, [], near), Destroy)
    assert d.machine_key == k and "booting" in d.reason


def test_slice_deadline_uses_billed_dph() -> None:
    """Ruling R4 / Review Focus #4: offer $0.30, instance bills $0.45 -> deadline at $0.45.
    R39: until the listing shows it, the slice is sized and the deadline set at $0.33 (the
    offer x 1.10); a billed price equal to the offer then moves the deadline out."""
    sp = _spec(n_tasks=1, machines=1, slice_s=1200)
    tail = sp.billing_tail_s
    st = initial_state(sp)
    # $0.165: 1200 s of run + the tail at $0.33, the unseen price (R39)
    slice_usd = unseen_dph(0.30) * (1200 + tail) / 3600
    st, key = _rent(sp, st, _offer(1, 0.30), T0, instance_id=9001, slice_usd=slice_usd)
    at_unseen = T0 + timedelta(seconds=1200)
    assert abs((st.machines[key].deadline_at - at_unseen).total_seconds()) < 1e-3

    # Seen billing exactly its offer: the 10% held for an unseen price becomes run time.
    t = T0 + timedelta(seconds=30)
    st_eq = apply_observation(st, _obs(alive={9001}, statuses={key: _status(key, "idle", t)},
                                       billed={key: 0.30}), sp, t)
    assert abs((st_eq.machines[key].deadline_at - (T0 + timedelta(
        seconds=slice_usd / 0.30 * 3600 - tail))).total_seconds()) < 1e-3  # 1380 s
    assert st_eq.machines[key].slice_usd == pytest.approx(slice_usd)

    # The listing shows the instance billing $0.45 (its dph_total).
    st = apply_observation(st, _obs(alive={9001}, statuses={key: _status(key, "idle", t)},
                                    billed={key: 0.45}), sp, t)
    m = st.machines[key]
    expected = T0 + timedelta(seconds=slice_usd / 0.45 * 3600 - tail)  # 720 s, not 1200 s
    assert abs((m.deadline_at - expected).total_seconds()) < 1e-3
    assert slice_deadline(m, sp.billing_tail_s) == m.deadline_at
    assert m.slice_usd == pytest.approx(slice_usd)  # the money committed does not move
    # Ending at that deadline, it has cost exactly its slice at the billed price, tail included.
    gone = m.deadline_at + timedelta(seconds=20)
    st = apply_observation(st, _obs(alive=set()), sp, gone - timedelta(seconds=30))
    st = apply_observation(st, _obs(alive=set()), sp, gone)
    assert st.machines[key].ended_at is not None
    assert st.machines[key].committed_usd(gone, billing_tail_s=tail) == pytest.approx(slice_usd)
    # With no budget to extend, decide destroys it ahead of that deadline, judged at the billed
    # price: 40 s left at $0.45 (at the unseen $0.33 there would still be 520 s).
    sp2 = _spec(n_tasks=1, machines=1, slice_s=1200, budget_usd=slice_usd)
    st2 = initial_state(sp2)
    st2, k2 = _rent(sp2, st2, _offer(1, 0.30), T0, instance_id=9001, slice_usd=slice_usd)
    near = T0 + timedelta(seconds=680)
    assert _of(decide(sp2, st2, [], near), Destroy) == []
    st2.machines[k2] = st2.machines[k2].model_copy(update={"billed_dph": 0.45})
    assert [d.machine_key for d in _of(decide(sp2, st2, [], near), Destroy)] == [k2]


def test_decide_is_deterministic() -> None:
    sp = _spec(n_tasks=6, machines=3)
    st, _, t = _ready_fleet(sp, 2)
    offers = [_offer(i, 0.30 + (i % 3) * 0.05) for i in range(1, 9)]
    a1 = decide(sp, st, offers, t)
    a2 = decide(sp, st, list(reversed(offers)), t)
    assert a1 == a2
    # Equal prices tie-break by offer id.
    assert [r.offer.offer_id for r in _of(a1, Rent)] == [3]


# --------------------------------------------------------------------------------------------
# Fix round 1: silent machines, observed overruns, listings, unknown rentals, one spend


def _destroys_of(acts: list, key: str) -> list[Destroy]:  # type: ignore[type-arg]
    return [d for d in _of(acts, Destroy) if d.machine_key == key]


def test_silent_machine_frozen_running_is_destroyed_not_extended() -> None:
    """Critical 1, scenario 1: the worker died mid-task; its last status (running t0/1) stays
    readable and never changes, and the instance stays listed. Before the fix it was extended
    47 times over 15.9 h until all $8 were committed, with no task done."""
    sp = _spec(n_tasks=2, machines=1, budget_usd=8.0, lease_s=300)
    st, (k,), t = _ready_fleet(sp, 1)
    st = apply_action(sp, st, Assign(k, "t0", 1, reason="test"), t)
    frozen = _status(k, "running", t + timedelta(seconds=30), "t0", 1)  # its last word
    first: list = []  # type: ignore[type-arg]
    for i in range(1, 120):  # an hour of ticks; its destroys fail and it stays listed
        now = t + timedelta(seconds=30 * i)
        st = apply_observation(st, _obs(alive={5000}, statuses={k: frozen}), sp, now)
        acts = decide(sp, st, [_offer(77, 0.4)], now)
        assert not [e for e in _of(acts, Extend) if e.machine_key == k]
        if _destroys_of(acts, k) and not first:
            first = acts
            assert (now - frozen.heartbeat_at).total_seconds() <= sp.lease_s + 2 * sp.tick_s
        for a in acts:
            if isinstance(a, Destroy):
                st = apply_action(sp, st, a, now, destroy_outcome="failed")
            elif not isinstance(a, Rent):
                st = apply_action(sp, st, a, now)
    (d,) = _destroys_of(first, k)
    assert d.strike is True and "heartbeat" in d.reason
    assert [r.offer.offer_id for r in _of(first, Rent)] == [77]  # replaced at once
    assert st.tasks["t0"].state is TaskState.pending  # its attempt is lost, not stuck


def test_silent_machine_unreadable_status_is_stalled_not_extended() -> None:
    """Critical 1, scenario 2: the status object is unreadable every tick. With no status
    readable anywhere it could be a store-wide outage, so it is not destroyed for staleness --
    but it is not extended either, and its slice ends it."""
    sp = _spec(n_tasks=2, machines=1, budget_usd=8.0, lease_s=300)
    st, (k,), t = _ready_fleet(sp, 1)
    st = apply_action(sp, st, Assign(k, "t0", 1, reason="test"), t)
    first_slice = st.machines[k].slice_usd
    destroyed = None
    for i in range(1, 80):
        now = t + timedelta(seconds=30 * i)
        st = apply_observation(st, _obs(alive={5000}, statuses={k: None}), sp, now)
        acts = decide(sp, st, [], now)
        assert not _of(acts, Extend)
        if _destroys_of(acts, k):
            destroyed = (now, _destroys_of(acts, k)[0])
            break
    assert destroyed is not None
    now, d = destroyed
    assert d.strike is False and "not extended" in d.reason
    assert now < st.machines[k].deadline_at
    assert _committed(st, sp, now) == pytest.approx(first_slice)

    # With another machine's status readable, the store works: the silent one is destroyed
    # (and struck) once its last heartbeat is older than the lease.
    sp2 = _spec(n_tasks=3, machines=2, lease_s=300)
    st2, (m1, m2), t = _ready_fleet(sp2, 2)
    for i in range(1, 30):
        now = t + timedelta(seconds=30 * i)
        st2 = apply_observation(st2, _obs(alive={5000, 5001}, statuses={
            m1: None, m2: _status(m2, "idle", now)}), sp2, now)
        acts = decide(sp2, st2, [], now)
        if _destroys_of(acts, m1):
            break
    (d1,) = _destroys_of(acts, m1)
    assert d1.strike is True
    assert sp2.lease_s < (now - t).total_seconds() <= sp2.lease_s + 2 * sp2.tick_s
    assert all(a.machine_key != m1 for a in _of(acts, Assign))
    assert not _destroys_of(acts, m2)


def test_silent_machine_frozen_idle_does_not_burn_attempts() -> None:
    """Critical 1, scenario 3: the worker died right after reporting idle. Before the fix every
    task was handed to it three times and every task ended failed in 33 min."""
    sp = _spec(n_tasks=2, machines=1, lease_s=300)
    st, (k,), t = _ready_fleet(sp, 1)
    frozen = _status(k, "idle", t)
    acts: list = []  # type: ignore[type-arg]
    for i in range(0, 40):
        now = t + timedelta(seconds=30 * i)
        if i:
            st = apply_observation(st, _obs(alive={5000}, statuses={k: frozen}), sp, now)
        acts = decide(sp, st, [], now)
        for a in acts:
            st = apply_action(sp, st, a, now, destroy_outcome="unknown")
        if _destroys_of(acts, k):
            break
    (d,) = _destroys_of(acts, k)
    assert d.strike is True and "heartbeat" in d.reason
    on_k = [(tid, a.n) for tid, task in st.tasks.items() for a in task.attempts]
    assert len(on_k) <= 1  # at most one attempt was handed to the dead box
    assert all(task.state is not TaskState.failed for task in st.tasks.values())


def test_repeated_lost_attempts_blame_the_host() -> None:
    """A worker that heartbeats 'idle' but never picks up its assignments loses every task it is
    given: two different tasks lost in a row is the host's fault."""
    sp = _spec(n_tasks=3, machines=1, lease_s=300)
    st, (k,), t = _ready_fleet(sp, 1)
    rel: list[Release] = []
    for i in range(0, 60):
        now = t + timedelta(seconds=30 * i)
        if i:
            st = apply_observation(st, _obs(alive={5000}, statuses={k: _status(k, "idle", now)}),
                                   sp, now)
        acts = decide(sp, st, [], now)
        rel = [r for r in _of(acts, Release) if r.machine_key == k]
        if rel:
            break
        for a in acts:
            st = apply_action(sp, st, a, now)
    assert rel and rel[0].strike is True and "t0" in rel[0].reason and "t1" in rel[0].reason
    assert st.machines[k].consecutive_task_failures == 2
    assert [a.outcome for a in st.tasks["t0"].attempts] == ["lost"]
    assert all(task.state is TaskState.pending for task in st.tasks.values())


def test_observed_overrun_is_counted_until_seen_gone() -> None:
    """Important 1: once a box has been seen alive past its deadline its watchdog has failed, so
    its end is never assumed to be the deadline again."""
    sp = _spec(n_tasks=1, machines=1, budget_usd=8.0)
    st = initial_state(sp)
    tail = sp.billing_tail_s
    st, k = _rent(sp, st, _offer(1, 1.0), T0, instance_id=9001, slice_usd=1.0)
    t = T0 + timedelta(seconds=3400)  # billed as offered: deadline +3000 s
    st = apply_observation(st, _obs(alive={9001}, billed={k: 1.0}), sp, t)
    assert st.machines[k].overran_at == t
    assert _committed(st, sp, t) == pytest.approx(1.0 * (3400 + tail) / 3600)
    # An hour of unreadable listings: it may still be billing, so the commitment keeps growing.
    t2 = t + timedelta(hours=1)
    st = apply_observation(st, _obs(alive=None), sp, t2)
    assert _committed(st, sp, t2) == pytest.approx(1.0 * (3400 + 3600 + tail) / 3600)
    # Then gone from two readable listings: it ends no earlier than it was seen gone.
    st = apply_observation(st, _obs(alive=set()), sp, t2 + timedelta(seconds=30))
    st = apply_observation(st, _obs(alive=set()), sp, t2 + timedelta(seconds=60))
    m = st.machines[k]
    assert m.ended_at is not None and m.ended_at >= t2 + timedelta(seconds=30)
    assert _committed(st, sp, t2 + timedelta(seconds=60)) >= 1.0 * (7030 + tail) / 3600


def test_listing_lag_after_a_watchdog_end_is_not_an_overspend() -> None:
    """Fix round 2, N2 (case C): the budget is fully committed -- the normal end of every
    budget-bound run. m1's watchdog ends it at its deadline and Vast still lists it 10 s later.
    That is listing lag, not spend: no over-count, and m2 is not stopped mid-task."""
    sp = _spec(n_tasks=3, machines=2, budget_usd=1.0, slice_s=1200)
    st = initial_state(sp)
    st, a = _rent(sp, st, _offer(1, 1.0), T0, instance_id=9001, slice_usd=0.4)
    st, b = _rent(sp, st, _offer(2, 1.0), T0, instance_id=9002, slice_usd=0.6)
    t = T0 + timedelta(seconds=60)
    st = apply_observation(st, _obs(alive={9001, 9002}, statuses={
        a: _status(a, "idle", t), b: _status(b, "idle", t)}), sp, t)
    st = apply_action(sp, st, Assign(b, "t0", 1, reason="test"), t)
    dl = st.machines[a].deadline_at
    for sec, alive in ((10, {9001, 9002}), (40, {9002}), (70, {9002})):
        now = dl + timedelta(seconds=sec)
        st = apply_observation(st, _obs(alive=alive, statuses={
            b: _status(b, "running", now, "t0", 1)}), sp, now)
    assert st.machines[a].ended_at == dl
    assert _committed(st, sp, now) <= sp.budget_usd + 1e-9
    acts = decide(sp, st, [], now)
    assert not _of(acts, StopAll) and not _destroys_of(acts, b)


def test_extend_clears_an_overrun_its_new_deadline_covers() -> None:
    """Fix round 2, N2: a billed price learned late puts a healthy box past its new deadline (an
    observed overrun). Once an Extend moves the deadline past now, the box is within its slice
    again: when its watchdog ends it at that deadline, it is not charged to when it was seen
    gone."""
    sp = _spec(n_tasks=2, machines=1, slice_s=1200)
    st = initial_state(sp)
    st, k = _rent(sp, st, _offer(1, 0.30), T0, instance_id=9001, slice_usd=0.30 * 1500 / 3600)
    t = T0 + timedelta(seconds=1000)  # billed $0.45 seen now: its deadline was +700 s
    st = apply_observation(st, _obs(alive={9001}, statuses={k: _status(k, "idle", t)},
                                    billed={k: 0.45}), sp, t)
    assert st.machines[k].overran_at == t
    (e,) = _of(decide(sp, st, [], t), Extend)
    st = apply_action(sp, st, e, t)
    m = st.machines[k]
    assert m.overran_at is None and m.deadline_at > t
    gone = m.deadline_at
    for sec in (40, 70):
        st = apply_observation(st, _obs(alive=set()), sp, gone + timedelta(seconds=sec))
    assert st.machines[k].ended_at == gone
    assert _committed(st, sp, gone + timedelta(seconds=70)) == pytest.approx(m.slice_usd)


def test_unknown_rental_is_bounded_by_its_deadline() -> None:
    """Fix round 2, N1 (case A): a listing carrying an instance this state cannot place (another
    run's, or a create Vast made twice) must not hold an unknown rental forever. At its deadline
    it ends -- its whole slice stays spent, its place is freed -- and a later find still goes
    through adopt_instance, which destroys it. Before the fix: nothing for 10 h, then a stop at
    "spent $5" with nothing billed."""
    sp = _spec(n_tasks=3, machines=1, budget_usd=5.0)
    st = initial_state(sp)
    (r,) = _of(decide(sp, st, [_offer(1, 0.5)], T0), Rent)
    st = apply_action(sp, st, r, T0, rent_unknown=True)
    deadline = st.machines["m01"].deadline_at
    now = T0
    acts: list = []  # type: ignore[type-arg]
    while st.machines["m01"].ended_at is None:
        assert acts == []
        now += timedelta(seconds=30)
        assert now < deadline + timedelta(seconds=30)
        st = apply_observation(st, _obs(alive={999999}), sp, now)
        acts = decide(sp, st, [_offer(2, 0.5)], now)
    m = st.machines["m01"]
    assert m.ended_at == deadline and "deadline" in (m.end_reason or "")
    assert _committed(st, sp, now) == pytest.approx(r.slice_usd)  # no money freed early
    assert [x.offer.offer_id for x in _of(acts, Rent)] == [2]  # its place is
    found = adopt_instance(sp, st, "m01", 4242, now)
    assert found.machines["m01"].phase is MachinePhase.releasing
    assert "m01" in [d.machine_key for d in _of(decide(sp, found, [], now), Destroy)]

    # With labels read, resolution is per label: another run's instance is not this one...
    st2 = apply_action(sp, initial_state(sp), r, T0, rent_unknown=True)
    for sec in (90, 120):
        st2 = apply_observation(st2, _obs(alive={999999}, keys={999999: "x-other-run"}), sp,
                                T0 + timedelta(seconds=sec))
    assert st2.machines["m01"].ended_at == T0 + timedelta(seconds=120)
    # ...but one labelled for it is (the sweep is about to adopt it).
    st3 = apply_action(sp, initial_state(sp), r, T0, rent_unknown=True)
    for sec in (90, 120):
        st3 = apply_observation(st3, _obs(alive={999999}, keys={999999: "m01"}), sp,
                                T0 + timedelta(seconds=sec))
    assert st3.machines["m01"].ended_at is None


@pytest.mark.parametrize("skew_s", [-300, 0, 300])
def test_attempt_is_timed_by_the_boxs_own_duration(skew_s: int) -> None:
    """Final review minor 1: a result's timestamps are the box's clock, its attempt's start the
    loop's. An attempt that ran 600 s on a box whose clock is ``skew_s`` off the loop's ends
    600 s after its start, and the machine's rate is its cycles over that: its end against the
    loop's start read a box 300 s behind as twice as fast, and one 300 s ahead ended when the
    loop saw it."""
    sp = _spec(n_tasks=2, machines=1)
    st, (k,), start = _ready_fleet(sp, 1)  # ready at ``start``
    st = apply_action(sp, st, Assign(k, "t0", 1, reason="test"), start)
    seen = start + timedelta(seconds=630)
    off = timedelta(seconds=skew_s)  # the box's clock minus the loop's
    r = _result("t0", 1, k, start + timedelta(seconds=600) + off, start=start + off)
    st = apply_observation(st, _obs(
        alive={5000}, statuses={k: _status(k, "idle", seen + off)},
        results={("t0", 1): r}, verified={("t0", 1): True}), sp, seen)
    a = st.tasks["t0"].attempts[0]
    assert a.outcome == "ok" and a.ended_at == start + timedelta(seconds=600)
    assert machine_rate_cps(st.machines[k], st, seen) == pytest.approx(100 / 600)


def test_a_boot_first_seen_ready_after_a_loop_gap_is_censored_not_finished() -> None:
    """Final review minor 2: m01 is read booting on every tick to +120 s, the loop is away for
    20 min, and m01 is first seen ready after it: it came up at an unknown moment in the gap,
    so its boot is not a 1,320 s finished boot (which put the median boot at 690 s) but a
    lower bound of 120 s, its age at the last read that showed it booting -- counted as a
    machine still booting is. m02, seen ready on time at +60 s, is a finished boot."""
    sp = _spec(n_tasks=2, machines=2)
    st = initial_state(sp)
    st, k1 = _rent(sp, st, _offer(1, 0.5), T0, instance_id=5000)
    st, k2 = _rent(sp, st, _offer(2, 0.5), T0, instance_id=5001)
    for s_ in (30, 60, 90, 120):
        t = T0 + timedelta(seconds=s_)
        st = apply_observation(st, _obs(alive={5000, 5001}, statuses={
            k1: _status(k1, "booting", t, seq=s_),
            k2: _status(k2, "booting" if s_ < 60 else "idle", t, seq=s_)}), sp, t)
    assert st.machines[k2].ready_at == T0 + timedelta(seconds=60)
    assert st.machines[k2].boot_at_least_s is None and st.machines[k1].ready_at is None
    back = T0 + timedelta(seconds=120 + 1200)
    st = apply_observation(st, _obs(alive={5000, 5001}, statuses={
        k1: _status(k1, "idle", back, seq=200), k2: _status(k2, "idle", back, seq=200)}), sp, back)
    assert st.machines[k1].ready_at == back
    assert st.machines[k1].boot_at_least_s == pytest.approx(120)
    assert median_boot_s(st, back) == pytest.approx(90)  # median(60, 120): 120 > 60 joins


@pytest.mark.parametrize("skew_s", [-600, 200, 320, 600])
def test_silence_is_measured_on_the_loop_clock(skew_s: int) -> None:
    """Fix round 2, N3 (probe_skew): a healthy worker whose clock is off by more than the lease
    heartbeats every tick. Silence is judged by when the loop saw its status change, never by
    the worker's timestamps: it is not destroyed, struck or released, and loses no attempt --
    also not on the first read after the loop restarts from its saved state 20 min later."""
    sp = _spec(n_tasks=4, machines=2, lease_s=300)
    st = initial_state(sp)
    st, k1 = _rent(sp, st, _offer(1, 0.5), T0, instance_id=5000)
    st, k2 = _rent(sp, st, _offer(2, 0.5), T0, instance_id=5001)
    clock = {k1: -skew_s, k2: 0}
    doing: dict[str, tuple[str, int]] = {}

    def tick(st: FleetState, now: datetime) -> FleetState:
        sts = {
            k: _status(k, "running", now + timedelta(seconds=clock[k]), *doing[k]) if k in doing
            else _status(k, "idle", now + timedelta(seconds=clock[k]))
            for k in (k1, k2)
        }
        st = apply_observation(st, _obs(alive={5000, 5001}, statuses=sts), sp, now)
        acts = decide(sp, st, [], now)
        assert not [a for a in acts if isinstance(a, (Destroy, Release))], acts
        for a in acts:
            st = apply_action(sp, st, a, now)
            if isinstance(a, Assign):
                doing[a.machine_key] = (a.task_id, a.attempt)
        return st

    for i in range(2, 40):
        st = tick(st, T0 + timedelta(seconds=30 * i))
    st = FleetState.model_validate_json(st.model_dump_json())  # the loop restarts...
    for i in range(80, 90):  # ...20 min later
        st = tick(st, T0 + timedelta(seconds=30 * i))
    attempts = [a for t in st.tasks.values() for a in t.attempts]
    assert {a.machine_key for a in attempts} == {k1, k2}
    assert all(a.outcome == "running" for a in attempts)


def test_loop_gap_is_not_machine_silence() -> None:
    """Fix round 3 (probe R1): the loop is down 20 min (laptop asleep, restart from saved state)
    while both workers keep heartbeating. On its first tick back one status read fails and the
    other works: the gap is the loop's, not the box's -- it is not destroyed or struck. Silence
    is still detected, counted in ticks the loop was running."""
    sp = _spec(n_tasks=6, machines=2, lease_s=300)
    st, (k1, k2), t = _ready_fleet(sp, 2)
    now = t
    for i in range(1, 6):
        now = t + timedelta(seconds=30 * i)
        st = apply_observation(st, _obs(alive={5000, 5001}, statuses={
            k1: _status(k1, "idle", now), k2: _status(k2, "idle", now)}), sp, now)
    st = FleetState.model_validate_json(st.model_dump_json())
    back = now + timedelta(minutes=20)
    destroyed_at = None
    for i in range(0, 20):  # k1's reads keep failing from here on; k2's work
        now = back + timedelta(seconds=30 * i)
        st = apply_observation(st, _obs(alive={5000, 5001}, statuses={
            k1: None, k2: _status(k2, "idle", now)}), sp, now)
        if _destroys_of(decide(sp, st, [], now), k1):
            destroyed_at = now
            break
    assert destroyed_at is not None and destroyed_at > back
    assert (destroyed_at - back).total_seconds() <= sp.lease_s


def test_task_finished_during_a_loop_gap_is_not_lost() -> None:
    """Fix round 3 (probe R6): an 8-min loop gap while a task finishes; the first result read
    after it fails. The attempt's lease does not count the gap, so the result read next tick
    lands -- it is not taken for lost and redone."""
    sp = _spec(n_tasks=3, machines=1, lease_s=300)
    st, (k,), t = _ready_fleet(sp, 1)
    st = apply_action(sp, st, Assign(k, "t0", 1, reason="test"), t)
    now = t + timedelta(seconds=30)
    st = apply_observation(st, _obs(alive={5000}, statuses={
        k: _status(k, "running", now, "t0", 1)}), sp, now)
    st = FleetState.model_validate_json(st.model_dump_json())
    now2 = now + timedelta(minutes=8)
    st = apply_observation(st, _obs(alive={5000}, statuses={k: _status(k, "idle", now2)},
                                    results={("t0", 1): None}), sp, now2)
    assert st.tasks["t0"].attempts[0].outcome == "running"
    now3 = now2 + timedelta(seconds=30)
    st = apply_observation(st, _obs(alive={5000}, statuses={k: _status(k, "idle", now3)},
                                    results={("t0", 1): _result("t0", 1, k, now + timedelta(
                                        minutes=4))}, verified={("t0", 1): True}), sp, now3)
    assert st.tasks["t0"].state is TaskState.verified


def test_slow_loop_still_detects_a_silent_box() -> None:
    """Fix round 3: the gap allowance is not a reset. A loop that takes 5 min every tick counts
    two ticks' worth of each, so a box that really went silent is still destroyed."""
    sp = _spec(n_tasks=3, machines=2, lease_s=300)
    st, (k1, k2), t = _ready_fleet(sp, 2)
    frozen = _status(k1, "idle", t)
    hit = None
    for i in range(1, 12):
        now = t + timedelta(seconds=300 * i)
        st = apply_observation(st, _obs(alive={5000, 5001}, statuses={
            k1: frozen, k2: _status(k2, "idle", now)}), sp, now)
        acts = decide(sp, st, [], now)
        assert not _destroys_of(acts, k2)
        if _destroys_of(acts, k1):
            hit = i
            break
    counted = 2 * sp.tick_s
    assert hit is not None and hit <= sp.lease_s // counted + 1


def test_loop_gap_does_not_count_against_boot() -> None:
    """Fix round 3: the boot allowance is not spent by a loop gap either -- a box that booted
    while the loop was away and whose first status read after it fails is not a dead launch.
    (Fix round 4: a slice that outlasts the gap -- a never-ready box is never extended, so with
    the default 1200 s slice the gap would have ended its first slice instead.)"""
    sp = _spec(n_tasks=2, machines=1, boot_allowance_s=600, slice_s=3600)
    st = initial_state(sp)
    st, k = _rent(sp, st, _offer(1, 0.5), T0, instance_id=9001)
    st = apply_observation(st, _obs(alive={9001}), sp, T0 + timedelta(seconds=30))
    back = T0 + timedelta(minutes=30)
    st = apply_observation(st, _obs(alive={9001}, statuses={k: None}), sp, back)
    assert not _destroys_of(decide(sp, st, [], back), k)
    # Still no ready status after a boot allowance of ticks: a dead launch after all.
    now = back
    while not _destroys_of(decide(sp, st, [], now), k):
        now += timedelta(seconds=30)
        st = apply_observation(st, _obs(alive={9001}, statuses={k: None}), sp, now)
        assert now - back <= timedelta(seconds=sp.boot_allowance_s)
    (d,) = _destroys_of(decide(sp, st, [], now), k)
    assert d.strike and "dead launch" in d.reason


# --------------------------------------------------------------------------------------------
# Fix round 4: never-ready boxes, the boot clock's gap grace, the gap allowance, clock steps


def _run_box(
    sp: FleetSpec, times: list[datetime], *, ready_s: float | None = None, offer: float = 1.0,
    billed: float | None = None, slice_usd: float | None = None,
) -> tuple[datetime | None, Destroy | None, int, FleetState]:
    """One box rented at T0 -- through ``decide`` (its first-slice sizing), unless ``slice_usd``
    is given -- and observed at ``times`` with its Extends applied. ``ready_s=None``: it never
    sends a status (a dead launch); else it reports ``booting`` (a fresh heartbeat each tick)
    until ``ready_s`` after rental, then ``idle``. Returns when and how it was first destroyed,
    how many Extends it got, and the state at that point (or at the end)."""
    st = initial_state(sp)
    o = _offer(1, offer)
    if slice_usd is None:
        (r,) = _of(decide(sp, st, [o], T0), Rent)
    else:
        r = Rent(offer=o, slice_usd=slice_usd, reason="test")
    st = apply_action(sp, st, r, T0, instance_id=9001)
    k = "m01"
    extends = 0
    for i, now in enumerate(times, start=1):
        age = (now - T0).total_seconds()
        s = None if ready_s is None else _status(
            k, "idle" if age >= ready_s else "booting", now, seq=i)
        st = apply_observation(st, _obs(alive={9001}, statuses={k: s},
                                        billed={k: billed} if billed else {}), sp, now)
        acts = decide(sp, st, [], now)
        for a in _of(acts, Extend):
            extends += 1
            st = apply_action(sp, st, a, now)
        if d := _destroys_of(acts, k):
            return now, d[0], extends, st
    return None, None, extends, st


def _run_dead_launch(
    sp: FleetSpec, times: list[datetime], slice_usd: float | None = None
) -> tuple[datetime | None, Destroy | None, int]:
    """A $1/h box that never sends a status, observed at ``times``: when and how it is first
    destroyed, and how many Extends it got before that."""
    at, d, extends, _ = _run_box(sp, times, slice_usd=slice_usd)
    return at, d, extends


def _every(first_s: int, step_s: int, n: int = 200) -> list[datetime]:
    return [T0 + timedelta(seconds=first_s + step_s * i) for i in range(n)]


def test_never_ready_box_lives_to_its_boot_window_and_no_further() -> None:
    """Fix rounds 4-5: a box that never sent a ready status lives at most to the end of its boot
    window -- its allowance plus the destroy lead, wall time from rental -- however the loop
    ticks. A loop slow on every tick (300 s) or away for 30 min used to buy one Extends (4 and
    $1.33 at 300 s ticks; 42% of Vast launches are dead). Its first slice covers the window; one
    cut short is topped up to the window's end and no further (round 4 left it to end at its
    first slice instead, healthy slow boots included), and a slice the budget cannot top up ends
    it without a strike."""
    sp = _spec(n_tasks=4, machines=1, budget_usd=50.0)
    assert sp.slice_s == sp.boot_allowance_s == 1200
    window_end = T0 + timedelta(seconds=sp.boot_allowance_s + 2 * sp.tick_s)
    gap = [T0 + timedelta(seconds=30), *_every(1830, 30)]
    for times, by in ((_every(30, 30), 1200), (_every(300, 300), 1200), (gap, 1830)):
        at, d, extends, st = _run_box(sp, times)
        assert extends == 0 and st.machines["m01"].deadline_at <= window_end
        assert at is not None and at <= T0 + timedelta(seconds=by), (at, by)
        assert d is not None and d.strike and "dead launch" in d.reason
    # A 300 s first slice (the budget was short at rent time, then freed): topped up to the
    # window's end, not past it, then destroyed and struck at its allowance.
    short = 1.0 * (300 + sp.billing_tail_s) / 3600
    for times in (_every(30, 30), _every(300, 300)):
        at, d, extends, st = _run_box(sp, times, slice_usd=short)
        assert extends >= 1 and st.machines["m01"].deadline_at == window_end
        assert at == T0 + timedelta(seconds=sp.boot_allowance_s)
        assert d is not None and d.strike and "dead launch" in d.reason
    # A gap does not move the window: a 600 s first slice, the loop away from +30 to +1170.
    sp6 = _spec(n_tasks=4, machines=1, budget_usd=50.0, slice_s=600)
    at, d, extends, st = _run_box(
        sp6, [T0 + timedelta(seconds=30), *_every(1170, 30)], slice_usd=1.0 * 900 / 3600)
    assert extends == 1 and st.machines["m01"].deadline_at == window_end
    assert at == T0 + timedelta(seconds=1200) and d is not None and d.strike
    # The budget cannot top it up: its 300 s slice ends it, well short of its allowance.
    tight = _spec(n_tasks=4, machines=1, budget_usd=short)
    at, d, extends, _ = _run_box(tight, _every(30, 30), slice_usd=short)
    assert extends == 0 and at is not None and at <= T0 + timedelta(seconds=300)
    assert d is not None and not d.strike and "no ready status" in d.reason


SLOW_BOOTS = [  # (label, spec kwargs, offer $/h, billed $/h, first slice's run s, ready at +s)
    *[("defaults", {}, 1.0, None, None, t) for t in (300, 900, 1140, 1170, 1180, 1200)],
    *[("billed .45 on a .30 offer", {}, 0.30, 0.45, None, t) for t in (300, 600, 700, 900, 1100)],
    *[("billed 1.6x", {}, 1.0, 1.6, None, t) for t in (500, 600, 900)],
    *[("slice_s=600", {"slice_s": 600}, 1.0, None, None, t) for t in (300, 600, 900)],
    *[("300 s first slice", {}, 1.0, None, 300, t) for t in (200, 300, 400)],
]


@pytest.mark.parametrize(("label", "kw", "offer", "billed", "run_s", "ready_s"), SLOW_BOOTS,
                         ids=[f"{c[0]}-ready{c[5]}" for c in SLOW_BOOTS])
def test_healthy_slow_boot_is_never_cut_off_before_its_allowance(
    label: str, kw: dict[str, int], offer: float, billed: float | None, run_s: int | None,
    ready_s: int,
) -> None:
    """Fix round 5 (probe_slow_boot): a healthy box that is ready inside its boot allowance is
    never destroyed or struck before it is ready, the budget allowing -- whatever cut its first
    slice short of the allowance (a billed price above the offer, a short ``slice_s``, a short
    budget at rent time). Round 4 destroyed every one of these at its first slice."""
    sp = _spec(n_tasks=4, machines=1, budget_usd=50.0, **kw)
    slice_usd = None if run_s is None else offer * (run_s + sp.billing_tail_s) / 3600
    end = ready_s + 120
    at, d, _, st = _run_box(sp, _every(30, 30, n=end // 30), ready_s=ready_s, offer=offer,
                            billed=billed, slice_usd=slice_usd)
    assert d is None, (label, ready_s, at, d)
    assert st.machines["m01"].ready_at is not None


@pytest.mark.parametrize(("label", "kw", "offer", "billed", "run_s"), [
    ("defaults", {}, 1.0, None, None),
    ("billed .45 on a .30 offer", {}, 0.30, 0.45, None),
    ("billed 1.6x", {}, 1.0, 1.6, None),
    ("slice_s=600", {"slice_s": 600}, 1.0, None, None),
    ("300 s first slice", {}, 1.0, None, 300),
    ("allowance 600", {"boot_allowance_s": 600}, 1.0, None, None),
])
def test_dead_launch_is_struck_at_its_allowance_in_every_config(
    label: str, kw: dict[str, int], offer: float, billed: float | None, run_s: int | None,
) -> None:
    """Fix round 5: the same configurations with a box that never comes up: destroyed and
    struck as a dead launch at its allowance (round 4 ended these at their first slice, unstruck,
    so DeadHostMemo lost the evidence), and never paid past its boot window."""
    sp = _spec(n_tasks=4, machines=1, budget_usd=50.0, **kw)
    slice_usd = None if run_s is None else offer * (run_s + sp.billing_tail_s) / 3600
    at, d, _, st = _run_box(sp, _every(30, 30), offer=offer, billed=billed, slice_usd=slice_usd)
    assert at == T0 + timedelta(seconds=sp.boot_allowance_s), label
    assert d is not None and d.strike and "dead launch" in d.reason
    window = sp.boot_allowance_s + 2 * sp.tick_s
    assert st.machines["m01"].deadline_at <= T0 + timedelta(seconds=max(window, sp.slice_s))


def test_boot_grace_fits_inside_the_destroy_lead() -> None:
    """Fix round 5: after a gap a box not yet ready is held BOOT_GAP_GRACE_TICKS short of its
    allowance. One whose slice runs out held there is struck as a dead launch only because the
    grace is no larger than the destroy lead -- pinned here, and by its effect: a long first
    slice that ran out during a gap."""
    assert BOOT_GAP_GRACE_TICKS <= DESTROY_LEAD_TICKS
    sp = _spec(n_tasks=4, machines=1, budget_usd=50.0, slice_s=3600)
    at, d, extends = _run_dead_launch(sp, [T0 + timedelta(seconds=30), *_every(3700, 30)])
    assert at == T0 + timedelta(seconds=3700) and extends == 0
    assert d is not None and d.strike and "dead launch" in d.reason


def test_a_loop_gap_buys_a_booting_box_only_a_few_ticks() -> None:
    """Fix round 4: the boot clock counts a loop gap in full up to two ticks short of the boot
    allowance, and beyond that like silence. A box that booted while the loop was away survives
    a failed first read after the gap, but no gap hands the allowance back (it used to: a box
    rented before a 30-min gap had the whole allowance again after it). The slice outlasts the
    allowance here, so the boot clock alone ends the box."""
    sp = _spec(n_tasks=4, machines=1, budget_usd=50.0, slice_s=3600)
    back = T0 + timedelta(seconds=1830)
    at, d, extends = _run_dead_launch(sp, [T0 + timedelta(seconds=30), *_every(1830, 30)])
    assert at == back + timedelta(seconds=2 * sp.tick_s)  # two more reads, then a dead launch
    assert d is not None and d.strike and "dead launch" in d.reason and extends == 0
    # A loop slow on every tick: wall time up to the hold, then two ticks' worth per tick.
    at, d, _ = _run_dead_launch(sp, _every(300, 300))
    assert at == T0 + timedelta(seconds=sp.boot_allowance_s + 300)
    assert d is not None and d.strike and "dead launch" in d.reason


def test_loop_gap_allowance_is_two_ticks() -> None:
    """Fix round 4: of a 5-min interval between observations, two ticks count as silence and the
    rest is the loop's absence -- pinned exactly, and by its effect: a box whose first read
    after it fails is not destroyed as silent."""
    sp = _spec(n_tasks=4, machines=2, lease_s=300)
    st, (k1, k2), t = _ready_fleet(sp, 2)  # k1 last changed at t
    for i in (1, 2):
        now = t + timedelta(seconds=30 * i)
        st = apply_observation(st, _obs(alive={5000, 5001}, statuses={
            k1: _status(k1, "idle", t), k2: _status(k2, "idle", now)}), sp, now)
    back = t + timedelta(seconds=60 + 300)
    st = apply_observation(st, _obs(alive={5000, 5001}, statuses={
        k1: None, k2: _status(k2, "idle", back)}), sp, back)
    assert st.machines[k1].heard_at == t + timedelta(seconds=300 - 2 * sp.tick_s)
    assert not _destroys_of(decide(sp, st, [], back), k1)


def test_clock_stepped_back_then_forward_counts_the_correction_once() -> None:
    """Fix round 4 (probe C): the loop's clock steps back an hour, and 20 min later forward
    again. The forward step reads as a loop gap; silence and lease clocks move from no later
    than the last observation, so times set on the old, right clock (already ahead of it) are
    not moved a second time. A box frozen mid-task is found, and its task taken back, within a
    lease of the correction, never extended meanwhile (it used to take an extra hour)."""
    sp = _spec(n_tasks=6, machines=2, lease_s=300, slice_s=3600, budget_usd=50.0)
    st, (k1, k2), t = _ready_fleet(sp, 2)
    st = apply_action(sp, st, Assign(k1, "t0", 1, reason="test"), t)
    frozen = _status(k1, "running", t, "t0", 1)
    destroyed = lost = None
    for i in range(1, 80):
        true_now = t + timedelta(seconds=30 * i)
        now = true_now - timedelta(hours=1) if 60 <= 30 * i < 1200 else true_now
        st = apply_observation(st, _obs(alive={5000, 5001}, statuses={
            k1: frozen, k2: _status(k2, "idle", now, seq=1 + i)}), sp, now)
        acts = decide(sp, st, [], now)
        assert not _destroys_of(acts, k2)
        assert not [a for a in _of(acts, Extend) if a.machine_key == k1]
        if lost is None and st.tasks["t0"].attempts[0].outcome == "lost":
            lost = true_now
        if destroyed is None and _destroys_of(acts, k1):
            destroyed = true_now
    bound = t + timedelta(seconds=1200 + sp.lease_s + 2 * sp.tick_s)
    assert destroyed is not None and destroyed <= bound
    assert lost is not None and lost <= bound


def test_no_extend_reason_tells_past_due_from_inside_the_lead() -> None:
    """Fix round 4: when even the affordable extension leaves a box inside the destroy lead, the
    reason says how: past due, or not yet due but inside the lead (it used to print "would
    still leave it -45s past due" for a deadline 45 s ahead)."""
    sp = _spec(n_tasks=4, machines=1, slice_s=1200)
    st = initial_state(sp)
    st, k = _rent(sp, st, _offer(1, 1.0), T0, instance_id=9001)
    now = st.machines[k].deadline_at - timedelta(seconds=10)
    st = apply_observation(st, _obs(alive={9001}, statuses={k: _status(k, "idle", now)}), sp, now)
    tight = _spec(n_tasks=4, machines=1, slice_s=1200,  # 35 s at the unseen price (R39)
                  budget_usd=_committed(st, sp, now) + unseen_dph(1.0) * 35 / 3600)
    (d,) = _destroys_of(decide(tight, st, [], now), k)
    assert "would leave only 45s to its new deadline, inside the 60s destroy lead" in d.reason
    assert "past due" not in d.reason
    # A billed price learned late: past due by more than an extension buys.
    st = initial_state(sp)
    st, k = _rent(sp, st, _offer(1, 0.10), T0, instance_id=9001)
    t = T0 + timedelta(seconds=1300)
    st = apply_observation(st, _obs(alive={9001}, statuses={k: _status(k, "idle", t)},
                                    billed={k: 0.45}), sp, t)
    (d,) = _destroys_of(decide(sp, st, [], t), k)
    assert "past due" in d.reason and "leave it -" not in d.reason


def test_partial_instance_keys_never_free_money() -> None:
    """Fix round 3 (probe R4, ruling R20): a listed instance missing from ``instance_keys`` could
    be any unknown rental's -- a partial map must not release one as never created."""
    sp = _spec(n_tasks=3, machines=2, budget_usd=5.0)
    st = initial_state(sp)
    (r, _) = _of(decide(sp, st, [_offer(1, 0.5), _offer(2, 0.5)], T0), Rent)
    st = apply_action(sp, st, r, T0, rent_unknown=True)
    for keys in ({}, {111: "another-run"}):  # 424242 is in neither map
        s2 = st
        for sec in (90, 120):
            s2 = apply_observation(s2, _obs(alive={424242, 111} if keys else {424242},
                                            keys=keys), sp, T0 + timedelta(seconds=sec))
        assert s2.machines["m01"].ended_at is None, keys
        assert _committed(s2, sp, T0 + timedelta(seconds=120)) == pytest.approx(r.slice_usd)


def test_extend_that_cannot_cover_now_keeps_the_overrun() -> None:
    """Fix round 3 (probe R5): offer $0.10, billed $0.45 learned late -- the billed deadline is
    21 min past. No extension the budget allows brings it back, so decide destroys it without
    extending; and an Extend applied anyway that leaves the deadline past keeps the overrun."""
    sp = _spec(n_tasks=2, machines=1, slice_s=1200, budget_usd=8.0)
    st = initial_state(sp)
    st, k = _rent(sp, st, _offer(1, 0.10), T0, instance_id=9001)
    t = T0 + timedelta(seconds=1300)
    st = apply_observation(st, _obs(alive={9001}, statuses={k: _status(k, "idle", t)},
                                    billed={k: 0.45}), sp, t)
    assert st.machines[k].overran_at == t
    acts = decide(sp, st, [], t)
    assert [type(a) for a in acts if getattr(a, "machine_key", None) == k] == [Destroy]
    st2 = apply_action(sp, st, Extend(k, add_usd=0.15, reason="test"), t)
    assert st2.machines[k].deadline_at < t and st2.machines[k].overran_at == t


def test_a_changed_seq_seen_is_life() -> None:
    """Fix round 3: "changed" is heartbeat_at *or* seq_seen. A worker with a coarse clock that
    keeps acknowledging new assignment seqs is not silent."""
    sp = _spec(n_tasks=3, machines=2, lease_s=300)
    st, (k1, k2), t = _ready_fleet(sp, 2)
    for i in range(1, 30):
        now = t + timedelta(seconds=30 * i)
        st = apply_observation(st, _obs(alive={5000, 5001}, statuses={
            k1: _status(k1, "idle", t, seq=1 + i), k2: _status(k2, "idle", now)}), sp, now)
        assert not _destroys_of(decide(sp, st, [], now), k1)


def test_machine_missing_from_a_listing_is_not_assigned() -> None:
    """Fix round 2, N4 (case D): one readable listing without an idle box may mean its host is
    gone. It is not handed a task until a listing shows it again."""
    sp = _spec(n_tasks=3, machines=1)
    st, (k,), t = _ready_fleet(sp, 1)
    now = t + timedelta(seconds=30)
    st = apply_observation(st, _obs(alive=set(), statuses={k: _status(k, "idle", now)}), sp, now)
    assert st.machines[k].unlisted_reads == 1
    assert _of(decide(sp, st, [_offer(9, 0.3)], now), Assign) == []
    now += timedelta(seconds=30)
    st = apply_observation(st, _obs(alive={5000}, statuses={k: _status(k, "idle", now)}), sp, now)
    assert [a.machine_key for a in _of(decide(sp, st, [], now), Assign)] == [k]


def test_silent_machine_is_not_assigned_during_a_store_outage() -> None:
    """Fix round 2, N5 (a): with no status readable anywhere a silent idle machine is neither
    destroyed (it may be healthy) nor handed a task (it may be dead)."""
    sp = _spec(n_tasks=2, machines=1, lease_s=300)
    st, (k,), t = _ready_fleet(sp, 1)
    assert [a.machine_key for a in _of(decide(sp, st, [], t), Assign)] == [k]
    for i in range(1, sp.lease_s // 30 + 2):  # the loop ticks; no status read works
        now = t + timedelta(seconds=30 * i)
        st = apply_observation(st, _obs(alive={5000}, statuses={k: None}), sp, now)
    acts = decide(sp, st, [], now)
    assert not _of(acts, Assign) and not _of(acts, Destroy) and not _of(acts, Extend)


def test_revived_machine_forgets_its_old_destroy_verdict() -> None:
    """Fix round 2, N5 (b): a destroy reported confirmed that did not end the box is void once
    the box is listed again; ending it again takes two readable misses, not one."""
    sp = _spec(n_tasks=2, machines=1)
    st, (k,), t = _ready_fleet(sp, 1)
    st = apply_action(sp, st, Destroy(k, reason="test"), t, destroy_outcome="confirmed")
    st = apply_observation(st, _obs(alive=set()), sp, t + timedelta(seconds=30))
    assert st.machines[k].ended_at is not None  # confirmed + one miss
    st = apply_observation(st, _obs(alive={5000}), sp, t + timedelta(seconds=60))
    assert st.machines[k].ended_at is None and st.machines[k].destroy_outcome is None
    st = apply_observation(st, _obs(alive=set()), sp, t + timedelta(seconds=90))
    assert st.machines[k].ended_at is None  # one miss is not enough any more
    st = apply_observation(st, _obs(alive=set()), sp, t + timedelta(seconds=120))
    assert st.machines[k].ended_at is not None


def test_one_missing_listing_does_not_end_a_machine() -> None:
    """Important 2: one readable listing that omits a live box (a partial listing) is not
    enough; its commitment stays, and nothing replaces it."""
    sp = _spec(n_tasks=3, machines=1)
    st, (k,), t = _ready_fleet(sp, 1)
    slice0 = st.machines[k].slice_usd
    t += timedelta(seconds=30)
    st = apply_observation(st, _obs(alive=set(), statuses={k: _status(k, "idle", t)}), sp, t)
    assert st.machines[k].ended_at is None and _committed(st, sp, t) == pytest.approx(slice0)
    assert _of(decide(sp, st, [_offer(50, 0.5)], t), Rent) == []
    t += timedelta(seconds=30)
    st = apply_observation(st, _obs(alive={5000}, statuses={k: _status(k, "idle", t)}), sp, t)
    assert st.machines[k].unlisted_reads == 0
    assert _of(decide(sp, st, [_offer(50, 0.5)], t), Rent) == []


def test_reappearing_instance_is_live_again_and_destroyed() -> None:
    """Important 2: a box taken for gone that shows up again is live again -- its commitment is
    restored and it is destroyed. If its freed money was already re-rented, that is an overspend
    the run must stop on."""
    sp = _spec(n_tasks=3, machines=1, budget_usd=0.25)
    st = initial_state(sp)
    st, k = _rent(sp, st, _offer(1, 0.5), T0, instance_id=9001)
    slice0 = st.machines[k].slice_usd
    st = apply_observation(st, _obs(alive=set()), sp, T0 + timedelta(seconds=90))
    st = apply_observation(st, _obs(alive=set()), sp, T0 + timedelta(seconds=120))
    assert st.machines[k].phase is MachinePhase.ended
    now = T0 + timedelta(seconds=120)
    (r,) = _of(decide(sp, st, [_offer(2, 0.5)], now), Rent)  # the freed money buys a new box
    st = apply_action(sp, st, r, now, instance_id=9002)
    assert _committed(st, sp, now) <= sp.budget_usd + 1e-12
    now += timedelta(seconds=30)
    st = apply_observation(st, _obs(alive={9001, 9002}), sp, now)
    m = st.machines[k]
    assert m.ended_at is None and m.phase is MachinePhase.releasing
    assert m.committed_usd(now, billing_tail_s=sp.billing_tail_s) == pytest.approx(slice0)
    acts = decide(sp, st, [], now)
    assert isinstance(acts[0], StopAll) and "committed" in acts[0].reason
    assert k in [d.machine_key for d in _of(acts, Destroy)]


def test_extend_and_rent_share_the_uncommitted_budget() -> None:
    """Important 3: an Extend and a Rent in the same tick draw on one running total; the rent
    gets only what the extension left."""
    sp = _spec(n_tasks=3, machines=2, budget_usd=0.72, slice_s=1200)
    st, (m1, m2), t = _ready_fleet(sp, 2)
    st = apply_action(sp, st, Assign(m1, "t0", 1, reason="test"), t)
    for s in (90, 120):  # m2 died early
        now = T0 + timedelta(seconds=s)
        st = apply_observation(st, _obs(alive={5000}, statuses={
            m1: _status(m1, "running", now, "t0", 1)}), sp, now)
    assert st.machines[m2].phase is MachinePhase.ended
    now = T0 + timedelta(seconds=700)  # m1 has 500 s left and a task: wants an extension
    st = apply_observation(st, _obs(alive={5000}, statuses={
        m1: _status(m1, "running", now, "t0", 1)}), sp, now)
    before = _committed(st, sp, now)
    acts = decide(sp, st, [_offer(9, 0.40)], now)
    (e,) = _of(acts, Extend)
    (r,) = _of(acts, Rent)
    assert e.add_usd + r.slice_usd <= sp.budget_usd - before + 1e-12
    assert r.slice_usd < _full_slice(sp, 0.40)  # capped by what the extension left
    for a in acts:
        st = apply_action(sp, st, a, now, instance_id=9100)
    assert _committed(st, sp, now) <= sp.budget_usd + 1e-12


def test_unknown_rental_stays_committed_until_resolved() -> None:
    """Important 4: a create call whose outcome is unknown (timed out, raised) may have made a
    box that bills. Its slice stays committed, with the deadline its worker was given at the
    offer price, until the label sweep adopts it or two listings show nothing unplaced."""
    sp = _spec(n_tasks=2, machines=1)
    st = initial_state(sp)
    (r,) = _of(decide(sp, st, [_offer(1, 0.5)], T0), Rent)
    st = apply_action(sp, st, r, T0, rent_unknown=True)
    m = st.machines["m01"]
    assert m.instance_id is None and m.phase is MachinePhase.requested
    assert _committed(st, sp, T0) == pytest.approx(r.slice_usd)
    assert m.deadline_at == slice_deadline(m, sp.billing_tail_s)
    assert st.next_machine_index == 2  # its label is never reused
    # Not replaced while unresolved, and nothing is sent to a machine with no instance id --
    # not a dead-launch destroy, and not a stop's destroy either.
    acts = decide(sp, st, [_offer(2, 0.5)], T0 + timedelta(seconds=30))
    assert acts == []
    assert decide(sp, st, [_offer(2, 0.5)], T0 + timedelta(seconds=2 * sp.boot_allowance_s)) == []
    stopped = apply_action(sp, st, StopAll(reason="test"), T0)
    assert decide(sp, stopped, [], T0 + timedelta(seconds=30)) == []

    # The label sweep finds it: adopted, then an ordinary booting machine.
    st_a = adopt_instance(sp, st, "m01", 4242, T0 + timedelta(seconds=30))
    assert st_a.machines["m01"].instance_id == 4242
    assert st_a.machines["m01"].phase is MachinePhase.booting

    # A listing showing an instance this state cannot place is not a miss: it may be this one.
    st_b = st
    for s in (90, 120, 150):
        st_b = apply_observation(st_b, _obs(alive={777}), sp, T0 + timedelta(seconds=s))
    assert st_b.machines["m01"].ended_at is None

    # Two readable listings with nothing unplaced: released. It is charged as if it had existed
    # until then (from rent time, tail included) -- it could have, and been billing.
    st_c = apply_observation(st, _obs(alive=set()), sp, T0 + timedelta(seconds=90))
    assert st_c.machines["m01"].ended_at is None
    st_c = apply_observation(st_c, _obs(alive=set()), sp, T0 + timedelta(seconds=120))
    m = st_c.machines["m01"]
    assert m.ended_at == T0 + timedelta(seconds=120)
    # (never listed, so at the unseen price, R39)
    assert _committed(st_c, sp, T0 + timedelta(seconds=120)) == pytest.approx(
        unseen_dph(0.5) * (120 + sp.billing_tail_s) / 3600)
    # Found after all: live again, and destroyed.
    st_d = adopt_instance(sp, st_c, "m01", 4242, T0 + timedelta(seconds=150))
    assert st_d.machines["m01"].ended_at is None
    assert st_d.machines["m01"].phase is MachinePhase.releasing
    assert "m01" in [d.machine_key for d in _of(decide(sp, st_d, [], T0 + timedelta(
        seconds=150)), Destroy)]


def test_billed_price_is_the_highest_reading() -> None:
    """Minor promoted (R13 b): a lower billed reading never re-prices the past or pushes the
    deadline back out."""
    sp = _spec(n_tasks=1, machines=1)
    st = initial_state(sp)
    st, k = _rent(sp, st, _offer(1, 0.30), T0, instance_id=9001)
    t = T0 + timedelta(seconds=30)
    st = apply_observation(st, _obs(alive={9001}, billed={k: 0.45}), sp, t)
    deadline = st.machines[k].deadline_at
    st = apply_observation(st, _obs(alive={9001}, billed={k: 0.20}), sp, t + timedelta(seconds=30))
    assert st.machines[k].dph == 0.45 and st.machines[k].deadline_at == deadline
    st = apply_observation(st, _obs(alive={9001}, billed={k: 0.0}), sp, t + timedelta(seconds=60))
    assert st.machines[k].dph == 0.45


def test_stop_uses_the_model_spend() -> None:
    """Minor promoted (R13 a): one definition of spent. A box past its deadline that no readable
    listing has shown gone is counted as still billing; when that reaches the budget, stop."""
    sp = _spec(n_tasks=2, machines=1, budget_usd=0.5)
    st = initial_state(sp)
    st, k = _rent(sp, st, _offer(1, 1.0), T0, instance_id=9001, slice_usd=0.5)
    now = T0 + timedelta(seconds=1900)
    st = apply_observation(st, _obs(alive=None), sp, now)
    spent = st.spent_usd(now, billing_tail_s=sp.billing_tail_s)
    assert spent >= sp.budget_usd and _committed(st, sp, now) <= sp.budget_usd
    acts = decide(sp, st, [], now)
    assert isinstance(acts[0], StopAll) and f"${spent:.4f}" in acts[0].reason


# --------------------------------------------------------------------------------------------
# Task 8 ride-along fixes (from the Task 5 final review)


@pytest.mark.parametrize("over", [1.005, 1.01, 1.015, 1.019])
@pytest.mark.parametrize("delta", [5, 10, 14])
def test_slow_boot_billed_just_over_its_offer_is_topped_up_off_phase(
    over: float, delta: int
) -> None:
    """(a) probe_phase: a box billed 0.5-2% over the price its slice was sized at -- its offer
    x 1.10 since R39, so 10.5-12% over the offer -- has a deadline short of its boot
    window by less than one tick of its price. Its top-up used to need a whole tick's worth, so
    with ticks 5-14 s off the rent's phase it was destroyed and struck at +1186..+1195 -- a
    healthy box ready at +1190..+1199. The minimum top-up of a box not yet ready is one second
    of its price now: it is topped up to its window's end and lives to be ready."""
    sp = _spec(n_tasks=4, machines=1, budget_usd=50.0)
    billed = unseen_dph(1.0) * over
    window_end = T0 + timedelta(seconds=sp.boot_allowance_s + DESTROY_LEAD_TICKS * sp.tick_s)
    times = [T0 + timedelta(seconds=30 * i - delta) for i in range(1, 46)]
    for ready_s in (1190, 1195, 1199):
        at, d, extends, st = _run_box(sp, times, ready_s=ready_s, billed=billed)
        assert d is None, (billed, delta, ready_s, at, d)
        assert st.machines["m01"].ready_at is not None and extends >= 1
    # never ready: topped up to the window's end and no further, then a struck dead launch
    at, d, _, st = _run_box(sp, times, billed=billed)
    # (floored to the microsecond, so it never ends past the window through rounding)
    assert window_end - timedelta(milliseconds=1) <= st.machines["m01"].deadline_at <= window_end
    assert d is not None and d.strike and "dead launch" in d.reason


def test_never_ready_box_cut_short_by_the_budget_is_not_struck() -> None:
    """(b) A box whose slice (cut short by the budget) ends inside its boot window is destroyed
    when the slice runs out. Only one at its boot allowance in wall time is a dead launch: one
    that had 1140 s of its 1200 s is not proven dead, and striking it would put a healthy host
    in DeadHostMemo for good."""
    # a $1/h box paid to +1180 (and the tail, at the unseen price), and no budget to top it up
    short = unseen_dph(1.0) * (1180 + _spec().billing_tail_s) / 3600
    sp = _spec(n_tasks=4, machines=1, budget_usd=short)
    at, d, extends, _ = _run_box(sp, _every(30, 30), slice_usd=short)
    assert extends == 0 and at == T0 + timedelta(seconds=1140)
    assert d is not None and not d.strike and "dead launch" not in d.reason
    assert "no ready status" in d.reason
    # at its allowance in wall time it is struck, as before
    at, d, _, _ = _run_box(_spec(n_tasks=4, machines=1, budget_usd=50.0), _every(30, 30))
    assert at == T0 + timedelta(seconds=1200) and d is not None and d.strike


def test_dead_launch_on_a_slow_loop_is_an_observed_overrun() -> None:
    """(d) A dead launch has no worker, so no watchdog: only the loop's destroy ends it. A loop
    ticking slower than the destroy lead can leave it up to one interval minus the lead past its
    boot window -- here 230 s on 300 s ticks. It is then seen alive past its deadline: an
    observed overrun (R10), which commits what it really cost, not a dead launch that cost
    exactly its window."""
    sp = _spec(n_tasks=4, machines=1, budget_usd=50.0)
    lead = DESTROY_LEAD_TICKS * sp.tick_s
    times = [T0 + timedelta(seconds=290 + 300 * i) for i in range(8)]
    at, d, extends, st = _run_box(sp, times)
    assert at == T0 + timedelta(seconds=1490) and d is not None and d.strike and extends == 0
    m = st.machines["m01"]
    window_end = T0 + timedelta(seconds=sp.boot_allowance_s + lead)
    assert m.deadline_at == window_end and m.overran_at == at
    assert (at - window_end).total_seconds() <= 300 - lead
    # never listed with a price: counted at the unseen price (R39)
    assert _committed(st, sp, at) == pytest.approx(
        unseen_dph(1.0) * (1490 + sp.billing_tail_s) / 3600)
    assert _committed(st, sp, at) > m.slice_usd


# --------------------------------------------------------------------------------------------
# The invariant: committed <= budget after every applied decision, tail included (R10)


@dataclass
class _Box:
    """One simulated rental: what Vast and the worker really do. The loop sees it only through
    ticks -- a listing (maybe unreadable or partial), a status object and results."""

    key: str
    instance_id: int
    rented_at: datetime
    billed: float
    boot_at: datetime | None  # None: never comes up (dead launch)
    dies_at: datetime  # the host vanishes on its own
    told_deadline: datetime  # the deadline in the worker's latest assignment
    told_at: datetime
    watchdog: bool = True  # False: it does not end itself at its deadline
    worker_dies_at: datetime | None = None  # the worker process dies, the box stays listed
    frozen_status: bool = True  # after that: last status stays readable (else unreadable)
    gone_at: datetime | None = None
    release_at: datetime | None = None
    bad: bool = False  # fails every task
    # task, attempt, done_at, outcome, started_at (loop time; the box stamps both on its clock)
    job: tuple[str, int, datetime, str, datetime] | None = None
    last_status: MachineStatus | None = None
    omitted_last: bool = False  # the previous readable listing left it out
    adopted: bool = True  # False: made by a create call whose outcome the loop never learned
    undeletable_until: datetime | None = None  # deletes (ours or its own) do nothing until then
    skew: float = 0.0  # its clock minus the loop's, seconds: its heartbeats and results carry it

    def worker_alive(self, now: datetime) -> bool:
        return self.worker_dies_at is None or now < self.worker_dies_at


def _speed(b: _Box) -> float:
    """Optimise mode's per-box speed (no rng draw, so the fixed-mode stream is untouched):
    0.4x-2.8x, so a run's fast and slow boxes really differ -- what the tail's hold, backups
    and supersedes (Task 13) act on."""
    return 0.4 + b.instance_id % 7 * 0.4


def _in_task_rate(b: _Box) -> float:
    """Optimise mode's in-task rate for a box (no rng draw, so the fixed-mode stream is
    untouched): mostly a rate, sometimes what a misread worker status could carry."""
    bad = (0.0, -1.0, math.nan, math.inf)
    return bad[b.instance_id % 4] if b.instance_id % 9 == 0 else 0.05 + b.instance_id % 13 * 0.4


def _simulate(
    seed: int, *, failures: bool, mode: FleetMode = FleetMode.fixed,
    seen: Counter[str] | None = None, record: list[str] | None = None, endgame: bool = False,
) -> tuple[int, bool]:
    """One seeded random run of the loop against a simulated Vast.

    Every world has dead launches, hosts dying at arbitrary times, billed != offer, unreadable
    and partial listings, unreadable statuses and results, dead workers on listed boxes, failed
    and unknown destroys, failed and unknown-outcome creates, worker clocks off by up to 15 min,
    listings with and without labels, the loop itself away for 2.5-20 min at a time, and (in 40%
    of seeds) budgets tight enough that rents and extends meet at the cap. ``failures`` adds what the design does
    not assume away: boxes whose watchdog never ends them, dead workers without one, a box left
    out of several listings in a row, destroys reported confirmed that did not happen, hosts
    no delete ends for up to 100 min (observed overruns), and another run's instance in the
    listing (which, labels unread, leaves unknown creates to their deadline bound).

    Always asserted: Rent/Extend never take committed past the budget; a run over its budget
    stops; committed <= budget unless an overrun has been seen; no busy machine is reassigned;
    attempts are never reused; no Rent without offers; nothing is sent to a machine without an
    instance id; ``decide`` is deterministic. Without ``failures`` (design assumptions hold),
    the simulated world's own bill also stays within the budget, but for R39's one residual:
    a box billing above 1.10x its offer that no listing has shown yet, by exactly the
    difference over its life and tail.

    ``mode=optimize`` runs the same world against optimise mode (random ``max_machines``,
    reserve, spread size, exploration allowance and model restriction; five GPU models; in-task
    rates, some of them garbage) and also asserts that every optimise Rent and value Release
    carries its figures, and that value releases and upgrades only ever go to idle machines.
    Task 13's tail is checked as it runs: a task has at most two attempts in flight and at most
    one backup ever, an attempt once superseded stays so, and a machine whose attempt was
    superseded drops it at its next assignment (the worker's ``preempted``).
    ``endgame`` (optimise mode): a budget that lets the run reach its end -- a few tasks, a few
    machines of different speeds -- where the hold, backups and supersedes act.
    ``seen`` counts which optimise paths ran; ``record`` collects every tick's actions
    (:func:`fleet_pin.canon_actions`) for the fixed-mode pin.
    """
    rng = random.Random(seed)
    tick = 30
    tight = rng.random() < 0.4
    kw: dict[str, object] = dict(
        n_tasks=rng.randint(1, 10), machines=rng.randint(1, 4),
        budget_usd=round(rng.uniform(0.03, 0.3) if tight else rng.uniform(0.1, 3.0), 3),
        slice_s=rng.choice([300, 600, 1200]),
        boot_allowance_s=rng.choice([300, 600]), lease_s=rng.choice([90, 300]), tick_s=tick,
    )
    optimize = mode is FleetMode.optimize
    models = ["RTX 4090", "RTX 4090", "RTX 3090"]
    if optimize:  # drawn after the fixed-mode draws: the fixed-mode stream is unchanged
        models = ["RTX 4090", "RTX 3090", "RTX 3060", "H100 SXM", "RTX 5090"]
        kw.update(
            mode=FleetMode.optimize, machines=None, max_machines=rng.randint(1, 6),
            accelerators=rng.choice([None, None, ["RTX_4090", "RTX 3090"], ["H100 SXM"]]),
            reserve_frac=rng.choice([0.0, 0.1, 0.3]), explore_models=rng.randint(1, 4),
            explore_frac=rng.choice([0.05, 0.1, 0.5]),
            # more tasks than machines often enough for the cap to bind with work left (swaps)
            n_tasks=rng.choice([rng.randint(1, 10), rng.randint(10, 30)]),
        )
        if endgame:
            kw.update(budget_usd=round(rng.uniform(2.0, 6.0), 3), n_tasks=rng.randint(3, 12),
                      max_machines=rng.randint(2, 5), slice_s=1200)
    sp = _spec(**kw)  # type: ignore[arg-type]
    tail = sp.billing_tail_s
    market = [
        _offer(i, round(rng.uniform(0.1, 1.2), 3), gpu=rng.choice(models))
        for i in range(1, 40)
    ]
    labels_read = rng.random() < 0.5  # the loop passes each listed instance's label
    stray = failures and rng.random() < 0.3  # the listing carries another run's instance
    taken: set[int] = set()
    boxes: dict[str, _Box] = {}
    assigned: set[tuple[str, int]] = set()
    results: dict[tuple[str, int], tuple[ResultRecord, bool]] = {}
    superseded: set[tuple[str, int]] = set()  # attempts the state has superseded (Task 13)
    st = initial_state(sp)

    def check_tail(where: str) -> None:
        """Task 13's invariants: two attempts in flight at most, one backup ever, and a
        superseded attempt is never revived."""
        for tid, t in st.tasks.items():
            flying = [x for x in t.attempts if x.outcome == "running" and x.ended_at is None]
            assert len(flying) <= 2, (seed, where, tid, t.attempts)
            assert sum(bool(getattr(x, "backup", False)) for x in t.attempts) <= 1, (
                seed, where, tid)
            for x in t.attempts:
                if (tid, x.n) in superseded:
                    assert x.outcome == "superseded", (seed, where, tid, x)
                elif x.outcome == "superseded":
                    superseded.add((tid, x.n))
                    if seen is not None:
                        seen["superseded"] += 1

    def overrun_seen() -> bool:
        """The loop has evidence it spent past a slice: a box seen alive past its deadline, one
        listed after its deadline before it went, or one taken for gone that came back. Only
        these may take committed over the budget -- and the run must then stop."""
        return any(
            m.overran_at is not None
            or (m.ended_at is not None and m.ended_at > m.deadline_at)
            or (m.end_reason or "").startswith(("reappeared", "adopted after"))
            for m in st.machines.values()
        )

    def check(now: datetime, where: str) -> None:
        c = st.committed_usd(now, billing_tail_s=tail)
        if not failures:  # this world never omits a box twice running nor lies about a delete
            assert not [m.key for m in st.machines.values() if (m.end_reason or "").startswith(
                ("reappeared", "adopted after"))], (seed, where, "revived")
        if not overrun_seen():
            assert c <= sp.budget_usd + 1e-9, (seed, where, c, sp.budget_usd)
        if not failures and not overrun_seen():
            # The world's own bill if every box still alive were deleted now (each billing
            # its full tail afterwards) fits too: the accounting is never optimistic (R10).
            # The one residual (R39): a box no listing has yet shown billing more than 1.10x
            # its offer -- its money is counted at that until then -- spends the difference
            # over its life and tail. Only that, exactly, is allowed past the budget.
            def life_h(b: _Box) -> float:
                return (((b.gone_at or now) - b.rented_at).total_seconds() + tail) / 3600

            bill = sum(b.billed * life_h(b) for b in boxes.values())
            residual = sum(
                (b.billed - unseen_dph(st.machines[b.key].offer_dph)) * life_h(b)
                for b in boxes.values()
                if st.machines[b.key].billed_dph is None
                and b.billed > unseen_dph(st.machines[b.key].offer_dph)
            )
            assert bill <= sp.budget_usd + residual + 1e-9, (seed, where, "world bill", bill,
                                                             residual)

    def new_box(key: str, iid: int, offer: Offer, now: datetime, adopted: bool) -> _Box:
        ratio = 1.0 if rng.random() < 0.5 else rng.uniform(0.7, 1.6)
        boot = None if rng.random() < 0.15 else now + timedelta(seconds=rng.uniform(20, 400))
        b = _Box(
            key=key, instance_id=iid, rented_at=now, billed=offer.dph_total * ratio,
            boot_at=boot, dies_at=now + timedelta(seconds=rng.uniform(60, 20_000)),
            told_deadline=st.machines[key].deadline_at, told_at=now, bad=rng.random() < 0.1,
            adopted=adopted,
        )
        if boot is not None and rng.random() < 0.12:  # the worker dies, the box stays listed
            b.worker_dies_at = boot + timedelta(seconds=rng.uniform(0, 2000))
            b.frozen_status = rng.random() < 0.5
            b.watchdog = not (failures and rng.random() < 0.5)
        if failures and rng.random() < 0.2:
            b.watchdog = False
        if rng.random() < 0.3:  # its clock is off, by up to 15 min either way
            b.skew = rng.uniform(-900, 900)
        if failures and rng.random() < 0.1:  # a host that will not die: an observed overrun
            b.undeletable_until = now + timedelta(seconds=rng.uniform(600, 6000))
            b.watchdog = False
        return b

    prev = T0
    k = 0
    away = 0  # ticks the loop is not running for (asleep, restarting, one slow tick)
    for k in range(400):
        now = T0 + timedelta(seconds=k * tick)
        # -- the world moves on -----------------------------------------------------------
        for b in boxes.values():
            if b.gone_at is not None:
                continue
            ends = [b.dies_at]
            if b.watchdog:
                ends.append(max(b.told_deadline, b.told_at))
            if b.release_at is not None:
                ends.append(b.release_at)  # the worker read "release" and deleted itself
            if b.undeletable_until is not None and b.undeletable_until > now:
                ends = [b.dies_at]
            if min(ends) <= now:
                b.gone_at = min(ends)
            if b.job is not None:
                task, n, done, outcome, start = b.job
                end = b.gone_at or now
                if b.worker_dies_at is not None:
                    end = min(end, b.worker_dies_at)
                if done <= end:  # finished and uploaded before the box or worker ended
                    ok = outcome == "ok" and not b.bad
                    code = 0 if ok or outcome == "wrong" else 1
                    # stamped on the box's own clock, off by its skew: the loop times the
                    # attempt by the box's duration, so the skew moves nothing (final review)
                    off = timedelta(seconds=b.skew)
                    results[(task, n)] = (_result(task, n, b.key, done + off, exit_code=code,
                                                  start=start + off), outcome != "wrong")
                    b.job = None
        if away:  # the world moves on; the loop reads, decides and writes nothing
            away -= 1
            continue
        if k and rng.random() < 0.01:
            away = rng.randint(5, 40)
        # -- what the loop reads ------------------------------------------------------------
        readable = rng.random() > 0.15
        alive: set[int] | None = None
        billed: dict[str, float] = {}
        keys: dict[int, str] | None = None
        if readable:
            alive = {999_999} if stray else set()
            keys = {999_999: "another-run"} if labels_read else None
            for b in boxes.values():
                if b.gone_at is not None:
                    continue
                omit = rng.random() < 0.05 and (failures or not b.omitted_last)
                b.omitted_last = omit
                if omit:
                    continue
                alive.add(b.instance_id)
                if keys is not None:
                    keys[b.instance_id] = b.key
                low = failures and rng.random() < 0.2  # a misreading, never above the truth
                billed[b.key] = b.billed * (rng.uniform(0.5, 1.0) if low else 1.0)
                if not b.adopted:  # the loop's label sweep finds an unknown create's box
                    st = adopt_instance(sp, st, b.key, b.instance_id, now)
                    b.adopted = True
        statuses: dict[str, MachineStatus | None] = {}
        for b in boxes.values():
            up = b.gone_at is None and b.boot_at is not None and b.boot_at <= now
            if up and b.worker_alive(now):
                clock = now + timedelta(seconds=b.skew)
                if b.job is not None:
                    b.last_status = _status(b.key, "running", clock, b.job[0], b.job[1])
                else:
                    b.last_status = _status(b.key, "idle", clock)
            dead_worker = not b.worker_alive(now)
            readable_status = not (dead_worker and not b.frozen_status)
            statuses[b.key] = (
                b.last_status if readable_status and rng.random() >= 0.1 else None
            )
        res_obs: dict[tuple[str, int], ResultRecord | None] = {}
        ver_obs: dict[tuple[str, int], bool] = {}
        for rk, (r, good) in results.items():
            if rng.random() < 0.1:
                res_obs[rk] = None  # read failed this tick
            else:
                res_obs[rk] = r
                ver_obs[rk] = good
        st = apply_observation(
            st, Observation(statuses, res_obs, ver_obs, alive, billed, keys), sp, now)
        check(now, "observe")
        check_tail("observe")

        # -- decide and act ------------------------------------------------------------------
        offers = None if rng.random() < 0.15 else [o for o in market if o.offer_id not in taken]
        before = st.committed_usd(now, billing_tail_s=tail)
        rates = {
            b.key: _in_task_rate(b) for b in boxes.values()
            if optimize and b.job is not None and b.gone_at is None and b.worker_alive(now)
        }
        actions = decide(sp, st, offers, now, in_task_rates=rates)
        assert decide(sp, st, offers, now, in_task_rates=rates) == actions  # deterministic
        if record is not None:
            record.append(canon_actions(actions))
        busy_keys = {x.machine_key for t in st.tasks.values() for x in t.attempts
                     if x.outcome == "running" and x.ended_at is None}  # as decide saw them
        pending_seen = [tid for tid, t in st.tasks.items() if t.state is TaskState.pending]
        if optimize and offers is not None:
            # the per-model price guard is never what leaves a model with nothing to rent
            # (pre-review round 2): a model it keeps offers of out has a live machine of its
            # own or a rentable offer it keeps (its cheapest one passes) -- so a run with no
            # live machine always keeps something to rent when anything is rentable
            kept, dropped = _eligible_split(sp, st, offers)
            alive = {gpu_key(m.gpu_name) for m in st.machines.values() if m.ended_at is None}
            assert {gpu_key(o.gpu_name) for o, _ in dropped} <= {
                gpu_key(o.gpu_name) for o in kept} | alive, (seed, dropped)
            assert kept or not dropped or alive, (seed, dropped)
        if before > sp.budget_usd + 1e-9:  # only an observed overrun can do this: stop
            assert st.stopped_reason or isinstance(actions[0], StopAll), (seed, before)
        for a in actions:
            assert a.reason
            if optimize and isinstance(a, Rent):
                assert {"budget_usd", "basis_code", "slice_usd", "remaining_cycles",
                        "regime_code"} <= set(a.numbers), (seed, a)
                assert all(math.isfinite(v) for v in a.numbers.values()), (seed, a)
                kind = ("spread" if "opening spread" in a.reason
                        else "baseline" if a.reason.startswith("baseline")
                        else "fallback" if "fleet is empty" in a.reason
                        else "explore" if a.explore else "exploit")
                # Task 14 pre-review: no rent, on any path, is over the per-model price guard
                # -- MODEL_PRICE_MULT x its model's lowest price among the listed offers the run
                # may rent (not refused, rented, or on a host it rented) and its live machines
                g = gpu_key(a.offer.gpu_name)
                gone = {m.offer_id for m in st.machines.values()} | set(st.refused_offer_ids)
                hosts = {(m.provider, m.host_id) for m in st.machines.values()
                         if m.host_id is not None}  # an offer with no host is never held back
                ref = min([o.dph_total for o in offers or [] if gpu_key(o.gpu_name) == g
                           and o.offer_id not in gone
                           and (o.provider, o.machine_id) not in hosts]
                          + [m.offer_dph for m in st.machines.values()
                             if gpu_key(m.gpu_name) == g and m.ended_at is None])
                assert a.offer.dph_total <= MODEL_PRICE_MULT * ref * (1 + 1e-9), (seed, a, ref)
                if kind == "exploit" and a.numbers["regime_code"] == 1:
                    # Task 14: a cap-bound rent is within the value ceiling it was checked at
                    n = a.numbers
                    assert n["predicted_usd_per_cycle"] <= (
                        n["cap_value_mult"] * n["cap_value_ref_upc"] * (1 + 1e-9)), (seed, a)
                if seen is not None:
                    seen[kind] += 1
                    if kind == "exploit":
                        seen["budget-bound" if a.numbers["regime_code"] == 0 else "cap-bound"] += 1
            if isinstance(a, Skip):
                # optimise mode only, after every other action: at most one line a tick for
                # each guard -- the per-model price guard's, then the value ceiling's
                skips = actions[actions.index(a):]
                assert optimize and all(isinstance(x, Skip) for x in skips), (seed, a)
                n = a.numbers
                if "model_price_skipped" in n:
                    assert a is actions[-1] or "cap_value_skipped" in actions[-1].numbers
                    assert n["model_price_skipped"] >= 1, (seed, a)
                    assert n["model_price_mult"] == MODEL_PRICE_MULT, (seed, a)
                    assert n["model_price_skipped_ratio"] > MODEL_PRICE_MULT, (seed, a)
                    if seen is not None:
                        seen["model_price"] += 1
                else:
                    assert a is actions[-1], (seed, a)
                    assert n["cap_value_skipped"] >= 1 and n["regime_code"] == 1, (seed, a)
                    assert n["cap_value_skipped_upc"] > (
                        n["cap_value_mult"] * n["cap_value_ref_upc"])
                    if seen is not None:
                        seen["value_ceiling"] += 1
            if optimize and isinstance(a, Release):
                assert "regime_code" in a.numbers, (seed, a)  # every one says its regime (R30)
                assert all(math.isfinite(v) for v in a.numbers.values()), (seed, a)
            if optimize and isinstance(a, Release) and a.reason.startswith(
                    f"{a.machine_key} is idle and no task is pending"):
                # final review I-A: never said, nor done, while a task is left pending
                handed = {x.task_id for x in actions if isinstance(x, Assign)}
                assert set(pending_seen) <= handed, (seed, a, pending_seen)
            if optimize and isinstance(a, Release) and "held_tasks" in a.numbers:
                assert a.machine_key not in busy_keys, (seed, a)
                if seen is not None:
                    seen["held"] += 1
            if optimize and isinstance(a, Assign) and getattr(a, "backup", False):
                if seen is not None:
                    seen["backup"] += 1
            if optimize and isinstance(a, Release) and "worst value" in a.reason:
                assert {"projected_total_usd", "projection_before_usd", "usd_per_cycle",
                        "budget_usd"} <= set(a.numbers), (seed, a)
                # only ever an idle machine: a busy one keeps its task (review minor)
                assert a.machine_key not in busy_keys, (seed, a)
                if seen is not None:
                    seen["value_release"] += 1
            if optimize and isinstance(a, Release) and a.reason.startswith("upgrade"):
                n = a.numbers
                assert n["regime_code"] == 1 and n["candidate_cps"] >= 1.5 * n["released_cps"]
                assert n["projected_total_usd"] <= sp.budget_usd * (1 - sp.reserve_frac) + 1e-9
                # never mid-task: nothing is running on it, and nothing in the fleet is booting
                assert not [t for t in st.tasks.values() for x in t.attempts
                            if x.machine_key == a.machine_key and x.outcome == "running"
                            and x.ended_at is None], (seed, a)
                assert all(m.ready_at is not None for m in st.machines.values()
                           if m.ended_at is None and m.phase is not MachinePhase.releasing)
                if seen is not None:
                    seen["upgrade"] += 1
            if not isinstance(a, (Rent, StopAll, Skip)):
                assert st.machines[a.machine_key].instance_id is not None, (seed, a)
            if isinstance(a, Rent):
                assert offers is not None
                taken.add(a.offer.offer_id)
                key = f"m{st.next_machine_index:02d}"
                iid = 50_000 + st.next_machine_index
                roll = rng.random()
                if roll < 0.08:  # Vast said no: nothing was created
                    st = apply_action(sp, st, a, now, offer_refused=True)
                elif roll < 0.16:  # the call timed out: maybe it was created
                    st = apply_action(sp, st, a, now, rent_unknown=True)
                    if rng.random() < 0.5:
                        boxes[key] = new_box(key, iid, a.offer, now, adopted=False)
                else:
                    st = apply_action(sp, st, a, now, instance_id=iid)
                    boxes[key] = new_box(key, iid, a.offer, now, adopted=True)
            elif isinstance(a, Assign):
                b = boxes[a.machine_key]
                # never reassign a busy machine -- one whose attempt was superseded is not busy;
                # every retry has a new attempt number
                assert (b.job is None or b.gone_at is not None or not b.worker_alive(now)
                        or b.job[:2] in superseded), (seed, a, b.job)
                assert (a.task_id, a.attempt) not in assigned, (seed, a)
                assigned.add((a.task_id, a.attempt))
                if b.gone_at is None and b.worker_alive(now):
                    outcome = rng.choices(["ok", "failed", "wrong"], [0.8, 0.15, 0.05])[0]
                    took = rng.uniform(20, 900)
                    if optimize:  # the same draw, at the box's own speed (+-20%)
                        took = 20 + 400 * (0.8 + 0.4 * (took - 20) / 880) / _speed(b)
                    b.job = (a.task_id, a.attempt, now + timedelta(seconds=took), outcome,
                             now)
                st = apply_action(sp, st, a, now)
            elif isinstance(a, Destroy):
                b = boxes[a.machine_key]
                if b.gone_at is not None:
                    verdict = "confirmed"
                else:
                    roll = rng.random()
                    verdict = "confirmed" if roll < 0.7 else "unknown" if roll < 0.85 else "failed"
                    lied = failures and verdict == "confirmed" and rng.random() < 0.05
                    took = (verdict == "confirmed" and not lied) or (
                        verdict == "unknown" and rng.random() < 0.5)
                    stuck = b.undeletable_until is not None and b.undeletable_until > now
                    if took and not stuck:
                        b.gone_at = now
                st = apply_action(sp, st, a, now, destroy_outcome=verdict)  # type: ignore[arg-type]
            elif isinstance(a, Release):
                b = boxes[a.machine_key]
                if b.worker_alive(now) and rng.random() < 0.8:
                    b.release_at = now + timedelta(seconds=rng.uniform(5, 60))
                st = apply_action(sp, st, a, now)
            else:
                st = apply_action(sp, st, a, now)
            if isinstance(a, (Rent, Extend)):  # decide itself never crosses the cap
                c = st.committed_usd(now, billing_tail_s=tail)
                assert c <= sp.budget_usd + 1e-9, (seed, type(a).__name__, c, sp.budget_usd)
            check_tail(type(a).__name__)
            if isinstance(a, Rent):  # nor max_machines (an upgrade waits for the slot to free)
                live_now = sum(1 for m in st.machines.values() if m.ended_at is None)
                assert live_now <= sp.max_machines, (seed, live_now, sp.max_machines)
            check(now, type(a).__name__)
        # the loop rewrites every machine's assignment, deadline included, each tick; one whose
        # attempt was superseded now reads "idle" and drops the run (the worker's ``preempted``)
        for b in boxes.values():
            b.told_deadline = st.machines[b.key].deadline_at
            b.told_at = now
            if b.job is not None and b.job[:2] in superseded:
                b.job = None
        prev = now
        if st.stopped_reason and all(m.ended_at is not None for m in st.machines.values()):
            break
    assert prev >= T0
    return k, st.stopped_reason is not None


def test_committed_invariant_holds_under_random_ticks() -> None:
    runs = [_simulate(seed, failures=False) for seed in range(200)]
    runs += [_simulate(seed, failures=True) for seed in range(200, 300)]
    assert sum(k for k, _ in runs) > 3000  # the runs actually exercised the loop
    assert sum(stopped for _, stopped in runs) >= 0.9 * len(runs)


def test_committed_invariant_optimize_mode() -> None:
    """The same property harness, against optimise mode: Rent/Extend never take committed past
    the budget, a run over it stops, the world's bill fits when the design's assumptions hold --
    with unknown rents, adoption, loop gaps, billed > offer and failures as in fixed mode. It
    must also have exercised every optimise path -- both regimes and upgrade swaps (never
    mid-task, never past max_machines) included, and the tail's holds, backups and supersedes
    (Task 13) -- or it proves nothing about them."""
    seen: Counter[str] = Counter()
    runs = [_simulate(seed, failures=False, mode=FleetMode.optimize, seen=seen)
            for seed in range(200)]
    runs += [_simulate(seed, failures=True, mode=FleetMode.optimize, seen=seen)
             for seed in range(200, 300)]
    # worlds that reach their end (Task 13's hold, backups and supersedes), failures and all
    runs += [_simulate(seed, failures=seed >= 400, mode=FleetMode.optimize, seen=seen,
                       endgame=True)
             for seed in range(300, 450)]
    assert sum(k for k, _ in runs) > 3000
    assert sum(stopped for _, stopped in runs) >= 0.9 * len(runs)
    for kind in ("baseline", "spread", "explore", "exploit", "fallback", "value_release",
                 "upgrade", "budget-bound", "cap-bound", "backup", "superseded", "held",
                 "value_ceiling", "model_price"):
        assert seen[kind] >= 5, seen


def test_fixed_mode_decisions_unchanged() -> None:
    """Fixed mode is the evaluation's baseline: over the 300 seeded worlds of the property
    harness (failures and all), every tick's actions are exactly those of the decision core
    before Task 13 -- pinned in ``tests/data/fleet_fixed_mode_pin.json`` (``fleet_pin``)."""
    pin = load_pin()["simulate"]
    got = {}
    for seed in range(300):
        rec: list[str] = []
        _simulate(seed, failures=seed >= 200, record=rec)
        got[str(seed)] = digest(rec)
    assert got == pin


def _refusal_world() -> tuple[FleetSpec, FleetState, list[Offer], datetime]:
    """Fixed mode, two machines wanted: Vast refused the cheapest offer, the second runs (idle,
    ready), and the next search, 150 s later, lists the refused offer again."""
    sp = _spec(n_tasks=4, machines=2)
    offers = [_offer(1, 0.20), _offer(2, 0.25), _offer(3, 0.30)]
    st = initial_state(sp)
    r1, r2 = _of(decide(sp, st, offers, T0), Rent)
    st = apply_action(sp, st, r1, T0, offer_refused=True)  # refused: nothing created
    st = apply_action(sp, st, r2, T0, instance_id=5002)
    t1 = T0 + timedelta(seconds=150)
    st = apply_observation(st, _obs(alive={5002}, statuses={"m02": _status("m02", "idle", t1)},
                                    billed={"m02": 0.25}), sp, t1)
    return sp, st, offers, t1


def test_fixed_mode_decision_after_a_refusal_pinned() -> None:
    """Task 14, item 4 is the one change fixed mode sees, and only in a state that records a
    refusal: here, the tick after Vast refused offer 1 rents offer 3 where c421f8b rented
    offer 1 again; the assignment of t0 to m02 is the same. Pinned (``refusal`` in
    ``tests/data/fleet_fixed_mode_pin.json``) as decided now."""
    sp, st, offers, t1 = _refusal_world()
    acts = decide(sp, st, offers, t1)
    assert [r.offer.offer_id for r in _of(acts, Rent)] == [3]
    assert [(a.machine_key, a.task_id) for a in _of(acts, Assign)] == [("m02", "t0")]
    assert digest([canon_actions(acts)]) == load_pin()["refusal"]["fixed"]


# -- several providers (Task 2): a machine's own boot allowance and tail; str instance ids

_SALAD = ProviderTraits(billing_tail_s=1860.0, dead_prior=0.10, boot_allowance_s=2400.0,
                        min_interval_s=0.25, self_stop="none", lease_s=None)


def _salad_offer(k: int, dph: float = 0.20) -> Offer:
    return Offer(
        offer_id=f"salad:cls-4090:batch@1734696000#{k}", machine_id=None, gpu_name="RTX 4090",
        num_gpus=1, dph_total=dph, reliability=0.99, cpu_cores=16.0, compute_cap=890,
        cuda_max_good=12.8, disk_gb=100.0, inet_down_cost_per_gb=0.001, geolocation="US",
        dlperf=50.0, provider="salad",
    )


def test_machine_boot_allowance_and_tail_override() -> None:
    """A machine rented on a provider with a longer boot allowance (its own
    ``boot_allowance_s``, from the traits at the rent) is no dead launch at the spec's
    allowance -- only at its own -- and its slice runs to its own boot window; a Vast machine
    rented the same tick is judged at the spec's, as before. Its deadline is its slice less its
    own tail, here and in :func:`slice_deadline`."""
    sp = _spec(n_tasks=2, machines=2, budget_usd=20.0)
    traits = {"salad": _SALAD}
    st = initial_state(sp)
    rents = _of(decide(sp, st, [_offer(1, 0.30), _salad_offer(1)], T0, traits=traits), Rent)
    assert [r.offer.provider for r in rents] == ["salad", "vast"]  # cheapest first
    st = apply_action(sp, st, rents[0], T0, instance_id="salad:g-m01", traits=traits)
    st = apply_action(sp, st, rents[1], T0, instance_id=5002, traits=traits)
    salad, vast = st.machines["m01"], st.machines["m02"]
    window = _SALAD.boot_allowance_s + DESTROY_LEAD_TICKS * sp.tick_s
    assert (salad.deadline_at - T0).total_seconds() == pytest.approx(window, abs=1e-5)
    assert slice_deadline(salad, sp.billing_tail_s) == salad.deadline_at
    assert (vast.deadline_at - T0).total_seconds() == pytest.approx(
        sp.slice_s + DESTROY_LEAD_TICKS * sp.tick_s, abs=1e-5)
    alive = {"salad:g-m01", 5002}
    t1 = T0 + timedelta(seconds=sp.boot_allowance_s + 30)  # past the spec's allowance
    st = apply_observation(st, _obs(alive=alive), sp, t1)
    acts = decide(sp, st, [], t1, traits=traits)
    dead = [d for d in _of(acts, Destroy) if d.strike]
    assert [d.machine_key for d in dead] == ["m02"] and "1200s boot allowance" in dead[0].reason
    t2 = T0 + timedelta(seconds=_SALAD.boot_allowance_s)
    st = apply_observation(st, _obs(alive=alive), sp, t2)
    dead = [d for d in _of(decide(sp, st, [], t2, traits=traits), Destroy) if d.strike]
    assert "m01" in [d.machine_key for d in dead]
    assert "2400.0s boot allowance" in next(d for d in dead if d.machine_key == "m01").reason


def test_str_instance_ids_are_observed_and_adopted() -> None:
    """A provider-prefixed instance id is tracked like a Vast int: an unknown create is adopted
    by label, a listing mixing both kinds places each, and two readable listings without it end
    it."""
    sp = _spec(n_tasks=2, machines=2)
    traits = {"salad": _SALAD}
    st = apply_action(sp, initial_state(sp), Rent(offer=_salad_offer(1), slice_usd=1.0,
                                                  reason="t"),
                      T0, rent_unknown=True, traits=traits)
    st = apply_action(sp, st, Rent(offer=_offer(2, 0.30), slice_usd=1.0, reason="t"), T0,
                      instance_id=5002)
    iid = "salad:lab-laboratory-20261217-120000-a1b2c3-m01"
    t1 = T0 + timedelta(seconds=90)
    st = apply_observation(st, _obs(alive={iid, 5002}, keys={iid: "m01", 5002: "m02"}), sp, t1)
    assert st.machines["m01"].instance_id is None and st.machines["m01"].unlisted_reads == 0
    st = adopt_instance(sp, st, "m01", iid, t1)
    assert st.machines["m01"].instance_id == iid
    assert st.machines["m01"].phase is MachinePhase.booting
    with pytest.raises(ValueError):
        adopt_instance(sp, st, "m02", iid, t1)  # already another machine's
    for s in (120, 150):
        st = apply_observation(st, _obs(alive={5002}), sp, T0 + timedelta(seconds=s))
    assert st.machines["m01"].ended_at is not None and st.machines["m02"].ended_at is None
