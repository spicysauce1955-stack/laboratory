"""Pure fleet decisions (Task 5): fixed mode, hand-out, leases, failure attribution, budget slices.

Nothing here touches Vast, R2 or a clock: ``now`` is passed in, offers are hand-built ``Offer``s
and the world is a seeded simulation.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pytest

from lab.fleet.decide import (
    Assign,
    Destroy,
    Extend,
    Observation,
    Release,
    Rent,
    StopAll,
    apply_action,
    apply_observation,
    decide,
    initial_state,
    slice_deadline,
)
from lab.fleet.model import (
    FleetMode,
    FleetSpec,
    FleetState,
    FleetTask,
    MachinePhase,
    MachineStatus,
    ResultRecord,
    TaskState,
)
from lab.fleet.vast import Offer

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
    return dph * (spec.slice_s + spec.billing_tail_s) / 3600


def _rent(spec: FleetSpec, st: FleetState, offer: Offer, now: datetime, instance_id: int,
          slice_usd: float | None = None) -> tuple[FleetState, str]:
    """Rent through the real apply path; returns the new state and the machine key."""
    key = f"m{st.next_machine_index:02d}"
    s = slice_usd if slice_usd is not None else _full_slice(spec, offer.dph_total)
    st = apply_action(spec, st, Rent(offer=offer, slice_usd=s, reason="test"), now,
                      instance_id=instance_id)
    return st, key


def _status(key: str, phase: str, at: datetime, task: str | None = None,
            attempt: int | None = None) -> MachineStatus:
    return MachineStatus.model_validate(dict(
        machine_key=key, seq_seen=1, phase=phase, task_id=task, attempt=attempt,
        cycles_done=None, rate_cps=None, last_log_line=None, heartbeat_at=at, error=None,
    ))


def _result(task: str, n: int, key: str, at: datetime, exit_code: int = 0,
            cycles: float | None = 100.0) -> ResultRecord:
    return ResultRecord(
        task_id=task, attempt=n, machine_key=key, exit_code=exit_code, cycles=cycles,
        started_at=at - timedelta(seconds=30), ended_at=at, files={}, self_check="none",
    )


def _obs(*, alive: set[int] | None, statuses: dict[str, MachineStatus | None] | None = None,
         results: dict[tuple[str, int], ResultRecord | None] | None = None,
         verified: dict[tuple[str, int], bool] | None = None) -> Observation:
    return Observation(statuses=statuses or {}, results=results or {}, verified=verified or {},
                       instances_alive=alive)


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
        # the slice pays for slice_s of run plus Vast's billing tail (R10)
        assert r.slice_usd == pytest.approx(_full_slice(sp, r.offer.dph_total))
        assert r.reason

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
    sp = _spec(n_tasks=2, machines=1, budget_usd=0.15)
    (r,) = _of(decide(sp, initial_state(sp), [_offer(1, dph)], T0), Rent)
    assert r.slice_usd == pytest.approx(0.15)
    # Less than the tail plus a minimum useful run: no rental at all.
    floor = dph * (sp.billing_tail_s + 300) / 3600
    sp_tiny = _spec(n_tasks=2, machines=1, budget_usd=floor * 0.99)
    assert _of(decide(sp_tiny, initial_state(sp_tiny), [_offer(1, dph)], T0), Rent) == []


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
    # An unreadable status is no news: it never expires a lease.
    t3 = t2 + timedelta(seconds=400)
    st = apply_observation(st, _obs(alive=alive, statuses={m1: None, m2: _status(m2, "idle", t3)}),
                           sp, t3)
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
    # Gone from a readable listing: ended.
    st = apply_observation(st, _obs(alive={5000}), sp, t2 + timedelta(seconds=30))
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
    # A readable listing without it: ended, and it commits what it cost, billing tail included.
    t3 = t2 + timedelta(seconds=30)
    st = apply_observation(st, _obs(alive=set()), sp, t3)
    m = st.machines[k]
    assert m.phase is MachinePhase.ended and m.ended_at == t3
    assert _committed(st, sp, t3) == pytest.approx(
        m.dph * ((t3 - T0).total_seconds() + sp.billing_tail_s) / 3600)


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
    assert first == pytest.approx(0.5 * 1500 / 3600)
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
    """Ruling R4 / Review Focus #4: offer $0.30, instance bills $0.45 -> deadline at $0.45."""
    sp = _spec(n_tasks=1, machines=1, slice_s=1200)
    st = initial_state(sp)
    slice_usd = 0.30 * (1200 + 300) / 3600  # $0.125: 1200 s of run + 300 s tail at the offer
    st, key = _rent(sp, st, _offer(1, 0.30), T0, instance_id=9001, slice_usd=slice_usd)
    at_offer = T0 + timedelta(seconds=1200)
    assert abs((st.machines[key].deadline_at - at_offer).total_seconds()) < 1e-3

    # The loop reads the instance's billed dph_total from the listing.
    st.machines[key] = st.machines[key].model_copy(update={"billed_dph": 0.45})
    t = T0 + timedelta(seconds=30)
    st = apply_observation(st, _obs(alive={9001}, statuses={key: _status(key, "idle", t)}), sp, t)
    m = st.machines[key]
    expected = T0 + timedelta(seconds=slice_usd / 0.45 * 3600 - 300)  # 700 s, not 1200 s
    assert abs((m.deadline_at - expected).total_seconds()) < 1e-3
    assert slice_deadline(m, sp.billing_tail_s) == m.deadline_at
    assert m.slice_usd == pytest.approx(slice_usd)  # the money committed does not move
    # Ending at that deadline, it has cost exactly its slice at the billed price, tail included.
    gone = m.deadline_at + timedelta(seconds=20)
    st = apply_observation(st, _obs(alive=set()), sp, gone)
    assert st.machines[key].committed_usd(gone, billing_tail_s=300) == pytest.approx(slice_usd)
    # With no budget to extend, decide destroys it ahead of that deadline, judged at the billed
    # price: 40 s left at $0.45 (at the offer's $0.30 there would still be 540 s).
    sp2 = _spec(n_tasks=1, machines=1, slice_s=1200, budget_usd=slice_usd)
    st2 = initial_state(sp2)
    st2, k2 = _rent(sp2, st2, _offer(1, 0.30), T0, instance_id=9001, slice_usd=slice_usd)
    near = T0 + timedelta(seconds=660)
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
# The invariant: committed <= budget after every applied decision, tail included (R10)


@dataclass
class _Box:
    """One simulated rental: what Vast and the worker do, which the loop only sees through ticks."""

    key: str
    instance_id: int
    rented_at: datetime
    billed: float
    boot_at: datetime | None       # None: never comes up (dead launch)
    dies_at: datetime              # the host vanishes on its own
    told_deadline: datetime        # the deadline in the worker's latest assignment
    told_at: datetime
    gone_at: datetime | None = None
    release_at: datetime | None = None
    bad: bool = False              # fails every task
    job: tuple[str, int, datetime, str] | None = None  # task, attempt, done_at, outcome
    last_status: MachineStatus | None = None


def _simulate(seed: int) -> int:
    """One seeded random run. Asserts the invariant after the observation and after every applied
    action; returns the number of ticks run."""
    rng = random.Random(seed)
    tick = 30
    sp = _spec(
        n_tasks=rng.randint(1, 10), machines=rng.randint(1, 4),
        budget_usd=round(rng.uniform(0.1, 3.0), 2), slice_s=rng.choice([300, 600, 1200]),
        boot_allowance_s=rng.choice([300, 600]), lease_s=rng.choice([90, 300]), tick_s=tick,
    )
    tail = sp.billing_tail_s
    market = [
        _offer(i, round(rng.uniform(0.1, 1.2), 3),
               gpu=rng.choice(["RTX 4090", "RTX 4090", "RTX 3090"]))
        for i in range(1, 40)
    ]
    taken: set[int] = set()
    boxes: dict[str, _Box] = {}
    assigned: set[tuple[str, int]] = set()
    results: dict[tuple[str, int], tuple[ResultRecord, bool]] = {}
    st = initial_state(sp)

    def check(now: datetime, where: str) -> None:
        c = st.committed_usd(now, billing_tail_s=tail)
        assert c <= sp.budget_usd + 1e-9, (seed, where, c, sp.budget_usd)
        # The world's own bill if every box still alive were deleted now, each billing its full
        # tail afterwards, also fits: the accounting above is never optimistic about reality.
        bill = sum(
            b.billed * (((b.gone_at or now) - b.rented_at).total_seconds() + tail) / 3600
            for b in boxes.values()
        )
        assert bill <= sp.budget_usd + 1e-9, (seed, where, "world bill", bill, sp.budget_usd)

    prev = T0
    for k in range(400):
        now = T0 + timedelta(seconds=k * tick)
        # -- the world moves on -----------------------------------------------------------
        for b in boxes.values():
            if b.gone_at is not None:
                continue
            ends = [b.dies_at, max(b.told_deadline, b.told_at)]  # host dies / worker's watchdog
            if b.release_at is not None:
                ends.append(b.release_at)  # the worker read "release" and deleted itself
            if min(ends) <= now:
                b.gone_at = min(ends)
            if b.job is not None and b.job[2] <= (b.gone_at or now):  # finished before the end
                task, n, done, outcome = b.job
                ok = outcome == "ok" and not b.bad
                results[(task, n)] = (
                    _result(task, n, b.key, done, exit_code=0 if ok or outcome == "wrong" else 1),
                    outcome != "wrong",
                )
                b.job = None
        # -- what the loop reads ------------------------------------------------------------
        readable = rng.random() > 0.15
        alive = {b.instance_id for b in boxes.values() if b.gone_at is None} if readable else None
        if readable:  # the loop copies each listed instance's billed dph_total into the state
            for b in boxes.values():
                if b.gone_at is None and st.machines[b.key].ended_at is None:
                    st.machines[b.key] = st.machines[b.key].model_copy(
                        update={"billed_dph": b.billed})
        statuses: dict[str, MachineStatus | None] = {}
        for b in boxes.values():
            if b.gone_at is None and b.boot_at is not None and b.boot_at <= now:
                if b.job is not None:
                    b.last_status = _status(b.key, "running", now, b.job[0], b.job[1])
                else:
                    b.last_status = _status(b.key, "idle", now)
            statuses[b.key] = None if rng.random() < 0.1 else b.last_status
        res_obs: dict[tuple[str, int], ResultRecord | None] = {}
        ver_obs: dict[tuple[str, int], bool] = {}
        for key, (r, good) in results.items():
            if rng.random() < 0.1:
                res_obs[key] = None  # read failed this tick
            else:
                res_obs[key] = r
                ver_obs[key] = good
        st = apply_observation(st, Observation(statuses, res_obs, ver_obs, alive), sp, now)
        check(now, "observe")

        # -- decide and act ------------------------------------------------------------------
        offers = None if rng.random() < 0.15 else [o for o in market if o.offer_id not in taken]
        actions = decide(sp, st, offers, now)
        assert decide(sp, st, offers, now) == actions  # deterministic
        for a in actions:
            assert a.reason
            if isinstance(a, Rent):
                assert offers is not None
                taken.add(a.offer.offer_id)
                key = f"m{st.next_machine_index:02d}"
                iid = None if rng.random() < 0.1 else 50_000 + st.next_machine_index
                st = apply_action(sp, st, a, now, instance_id=iid)
                if iid is not None:
                    ratio = 1.0 if rng.random() < 0.5 else rng.uniform(0.7, 1.6)
                    boxes[key] = _Box(
                        key=key, instance_id=iid, rented_at=now, billed=a.offer.dph_total * ratio,
                        boot_at=None if rng.random() < 0.15
                        else now + timedelta(seconds=rng.uniform(20, 400)),
                        dies_at=now + timedelta(seconds=rng.uniform(60, 20_000)),
                        told_deadline=st.machines[key].deadline_at, told_at=now,
                        bad=rng.random() < 0.1,
                    )
            elif isinstance(a, Assign):
                b = boxes[a.machine_key]
                # never reassign a busy machine; every retry has a new attempt number
                assert b.job is None or b.gone_at is not None, (seed, a)
                assert (a.task_id, a.attempt) not in assigned, (seed, a)
                assigned.add((a.task_id, a.attempt))
                outcome = rng.choices(["ok", "failed", "wrong"], [0.8, 0.15, 0.05])[0]
                done = now + timedelta(seconds=rng.uniform(20, 900))
                b.job = (a.task_id, a.attempt, done, outcome)
                st = apply_action(sp, st, a, now)
            elif isinstance(a, Destroy):
                b = boxes[a.machine_key]
                if b.gone_at is not None:
                    verdict = "confirmed"
                else:
                    roll = rng.random()
                    verdict = "confirmed" if roll < 0.7 else "unknown" if roll < 0.85 else "failed"
                    if verdict == "confirmed" or (verdict == "unknown" and rng.random() < 0.5):
                        b.gone_at = now
                st = apply_action(sp, st, a, now, destroy_outcome=verdict)  # type: ignore[arg-type]
            elif isinstance(a, Release):
                b = boxes[a.machine_key]
                if rng.random() < 0.8:
                    b.release_at = now + timedelta(seconds=rng.uniform(5, 60))
                st = apply_action(sp, st, a, now)
            else:
                st = apply_action(sp, st, a, now)
            check(now, type(a).__name__)
        # the loop rewrites every live machine's assignment, deadline included, each tick
        for b in boxes.values():
            b.told_deadline = st.machines[b.key].deadline_at
            b.told_at = now
        prev = now
        if st.stopped_reason and all(m.ended_at is not None for m in st.machines.values()):
            break
    assert prev >= T0
    return k


def test_committed_invariant_holds_under_random_ticks() -> None:
    ticks = [_simulate(seed) for seed in range(200)]
    assert sum(ticks) > 2000  # the runs actually exercised the loop
