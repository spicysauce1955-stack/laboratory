"""The per-workload decision (pure)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from lab.openshift.workload.decide import (
    LEASE_TTL_S,
    RESTART_GRACE_S,
    VERIFY_GRACE_S,
    LeaseView,
    WorkerView,
    WorkloadDecision,
    decide_workload,
)
from lab.openshift.workload.model import (
    AppendRequest,
    Event,
    WorkloadState,
    apply,
    plan_append,
)
from test_workload_model import NOW, apply_plan, fresh, spec


def state(groups: dict[str, int], max_workers: int = 4) -> WorkloadState:
    st = WorkloadState(spec=spec(max_workers=max_workers))
    apply(st, Event(seq=1, at=NOW, kind="created"))
    ids = sorted({f"p{i}" for n in groups.values() for i in range(n)})
    req = AppendRequest.model_validate({
        "request_id": "r1", "params": [{"id": p, "values": {}} for p in ids],
        "items": [{"group": g, "params": [f"p{i}" for i in range(n)]}
                  for g, n in groups.items()]})
    apply_plan(st, plan_append(st, req, seq=st.last_seq + 1, at=NOW))
    return st


def ev(st: WorkloadState, kind: str, at: datetime = NOW, **data: Any) -> None:
    apply(st, Event(seq=st.last_seq + 1, at=at, kind=kind, data=data))


def worker(job: str, *, started: bool = True, terminal: bool = False, gone: bool = False,
           age_s: float = 0) -> WorkerView:
    return WorkerView(job, started, terminal, gone, NOW - timedelta(seconds=age_s))


def lease(key: str = "g1/p0", lid: str = "L1", wid: str = "j1", seen_s: float = 0,
          claimed_s: float | None = None) -> LeaseView:
    return LeaseView(key, lid, wid, NOW - timedelta(seconds=seen_s),
                     None if claimed_s is None else NOW - timedelta(seconds=claimed_s))


LONG_AGO = NOW - timedelta(hours=1)
#: P2-R25: a lost attempt's fence holds VERIFY_GRACE_S from the loss; a loss this long ago
#: has served it.
GRACE_AGO = NOW - timedelta(seconds=VERIFY_GRACE_S)


def decide(st: WorkloadState, workers: list[WorkerView] | None = None,
           leases: list[LeaseView] | None = None, started_at: datetime = LONG_AGO,
           window_open: bool = True) -> WorkloadDecision:
    return decide_workload(st, NOW, workers=workers or [], leases=leases or [],
                           started_at=started_at, window_open=window_open)


def test_target_counts_free_groups_not_items() -> None:
    st = state({"a": 10, "b": 1})
    assert decide(st).start_workers == 2


def test_limit_caps_workers() -> None:
    st = state({f"g{i}": 1 for i in range(50)}, max_workers=3)
    d = decide(st, workers=[worker("j1")])
    assert d.start_workers == 2


def test_running_items_count_toward_target() -> None:
    st = state({"a": 2, "b": 1})
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    # one running + one free queued group (b); a is busy
    assert decide(st).start_workers == 2


def test_pause_cancels_every_worker_that_holds_no_lease() -> None:
    """I5: paused, a started worker holding no lease serves nothing -- claims answer stop --
    yet holds its GPU and a limit slot, so it is cancelled like an unstarted one. A worker
    still holding a lease is told to stop on its heartbeat and is left to release."""
    st = state({"a": 1, "b": 1})
    ev(st, "claimed", key="b/p0", worker_id="C", lease_id="L1")
    ev(st, "paused")
    ws = [worker("A", started=False, age_s=1), worker("B", started=True, age_s=100),
          worker("C", started=True, age_s=200)]
    d = decide(st, workers=ws, leases=[lease("b/p0", "L1", "C")])
    assert sorted(d.cancel_workers) == ["A", "B"]
    assert d.waiting == "paused" and d.start_workers == 0
    # once C has released (its lease closed), it is cancelled too
    assert sorted(decide(st, workers=ws).cancel_workers) == ["A", "B", "C"]


def test_a_worker_whose_completion_is_being_verified_holds_a_lease() -> None:
    st = state({"a": 1})
    ev(st, "claimed", key="a/p0", worker_id="B", lease_id="L1")
    ev(st, "paused")
    d = decide(st, workers=[worker("B")], leases=[lease("a/p0", "L1", "B", claimed_s=5)])
    assert d.cancel_workers == []


def test_cancels_newest_unstarted_first_down_to_target() -> None:
    st = state({"a": 1}, max_workers=4)
    ws = [worker("old", started=False, age_s=30), worker("new", started=False, age_s=5),
          worker("mid", started=False, age_s=10)]
    assert decide(st, workers=ws).cancel_workers == ["new", "mid"]


def test_terminal_workers_are_not_live() -> None:
    st = state({"a": 1})
    d = decide(st, workers=[worker("dead", terminal=True, gone=True)])
    assert d.start_workers == 1 and d.cancel_workers == []


def test_finished_workload_targets_zero() -> None:
    st = state({"a": 1})
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    ev(st, "accepted", key="a/p0", lease_id="L1")
    ev(st, "sealed")
    d = decide(st, workers=[worker("A", started=False), worker("B", started=True)])
    assert d.start_workers == 0 and sorted(d.cancel_workers) == ["A", "B"]  # I5: B too


def test_cancelled_workload_stops_started_workers_after_grace() -> None:
    """A cancel keeps its own rule (I5 is pause and finish): every started worker, leased or
    not, runs on for CANCEL_RUNNING_AFTER_S -- a running item may still complete -- then goes."""
    held = [lease("a/p0", "L1", "B")]
    st = state({"a": 1})
    ev(st, "claimed", key="a/p0", worker_id="B", lease_id="L1")
    ev(st, "cancelled", at=NOW - timedelta(seconds=60))
    ws = [worker("B", started=True), worker("A", started=False), worker("C", started=True)]
    assert decide(st, workers=ws, leases=held).cancel_workers == ["A"]
    st2 = state({"a": 1})
    ev(st2, "claimed", key="a/p0", worker_id="B", lease_id="L1")
    ev(st2, "cancelled", at=NOW - timedelta(seconds=121))  # CANCEL_RUNNING_AFTER_S: 120
    assert sorted(decide(st2, workers=ws, leases=held).cancel_workers) == ["A", "B", "C"]


def test_no_expiry_during_restart_grace() -> None:
    st = state({"a": 1})
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    ls = [lease("a/p0", "L1", seen_s=LEASE_TTL_S + 500)]
    inside = NOW - timedelta(seconds=RESTART_GRACE_S - 1)
    assert decide(st, leases=ls, started_at=inside).expire == []
    after = NOW - timedelta(seconds=RESTART_GRACE_S)
    assert decide(st, leases=ls, started_at=after).expire == ["L1"]


def test_fresh_lease_is_not_expired() -> None:
    st = state({"a": 1})
    assert decide(st, leases=[lease(seen_s=LEASE_TTL_S - 1)]).expire == []
    assert decide(st, leases=[lease(seen_s=LEASE_TTL_S + 1)]).expire == ["L1"]


def test_the_lease_outlives_a_five_minute_controller_restart() -> None:
    """P2-R21: a controller restart longer than two minutes must not end every worker -- the
    lease and the restart grace are 300 s (the heartbeat stays 20 s)."""
    from lab.openshift.workload import service

    assert LEASE_TTL_S == RESTART_GRACE_S == 300.0 and service.HEARTBEAT_S == 20.0
    st = state({"a": 1})
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    assert decide(st, workers=[worker("j1")], leases=[lease(seen_s=240)]).expire == []


def test_a_lease_whose_worker_is_confirmed_gone_expires_at_once() -> None:
    """P2-R21: recovery from a lost pod stays fast -- its lease expires as soon as its worker
    job is confirmed gone, inside the TTL and the restart grace alike; terminal but not gone
    (its pod may still run) waits out the TTL. A completed lease is never expired."""
    st = state({"a": 1, "b": 1})
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    ev(st, "claimed", key="b/p0", worker_id="j2", lease_id="L2")
    ls = [lease("a/p0", "L1", "j1", seen_s=5), lease("b/p0", "L2", "j2", seen_s=5)]
    gone = [worker("j1", terminal=True, gone=True), worker("j2", terminal=True)]
    assert decide(st, workers=gone, leases=ls).expire == ["L1"]
    restarting = NOW - timedelta(seconds=1)
    assert decide(st, workers=gone, leases=ls, started_at=restarting).expire == ["L1"]
    done = [lease("a/p0", "L1", "j1", seen_s=5, claimed_s=5)]
    d = decide(st, workers=gone, leases=done)
    assert d.expire == [] and d.verify == ["L1"]


def test_completion_claimed_is_verified_not_expired() -> None:
    st = state({"a": 1})
    d = decide(st, leases=[lease(seen_s=500, claimed_s=500)])
    assert d.verify == ["L1"] and d.fail_unverified == ["L1"] and d.expire == []
    d2 = decide(st, leases=[lease(seen_s=500, claimed_s=10)])
    assert d2.verify == ["L1"] and d2.fail_unverified == []


def test_fence_cleared_only_when_worker_gone() -> None:
    st = state({"a": 2})
    ev(st, "claimed", at=GRACE_AGO, key="a/p0", worker_id="j1", lease_id="L1")
    ev(st, "lease_expired", at=GRACE_AGO, key="a/p0", lease_id="L1", worker_id="j1")
    assert decide(st, workers=[worker("j1", terminal=True)]).clear_fences == []
    assert decide(st, workers=[worker("j1", started=True)]).clear_fences == []
    assert decide(st, workers=[worker("j1", terminal=True, gone=True)]).clear_fences == ["a/p0"]
    assert decide(st, workers=[]).clear_fences == ["a/p0"]


def test_fence_on_a_succeeded_item_is_cleared_too() -> None:
    st = state({"a": 1})
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    ev(st, "accepted", key="a/p0", lease_id="L1")
    ev(st, "fence_set", key="a/p0", worker_id="j1")
    assert decide(st, workers=[worker("j1")]).clear_fences == []
    assert decide(st, workers=[worker("j1", terminal=True, gone=True)]).clear_fences == ["a/p0"]


def test_waiting_reasons() -> None:
    st = state({"a": 2})
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    assert decide(st, workers=[worker("j1")]).waiting == "group_busy"
    st = state({"a": 1, "b": 1}, max_workers=1)
    assert decide(st, window_open=False).waiting == "window_closed"
    assert decide(st, workers=[worker("j1")]).waiting == "worker_limit"
    assert decide(st).waiting is None
    assert decide(fresh()).waiting is None


def test_fenced_zombie_does_not_serve_but_holds_a_limit_slot() -> None:
    st = state({"a": 2, "b": 1}, max_workers=2)
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    ev(st, "lease_expired", key="a/p0", lease_id="L1", worker_id="j1")
    d = decide(st, workers=[worker("j1")])
    assert d.start_workers == 1
    # the limit still counts the zombie: with max_workers=1 nothing starts
    st1 = state({"a": 2, "b": 1}, max_workers=1)
    ev(st1, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    ev(st1, "lease_expired", key="a/p0", lease_id="L1", worker_id="j1")
    assert decide(st1, workers=[worker("j1")]).start_workers == 0


def test_started_fence_holder_is_cancelled_then_not_again() -> None:
    st = state({"a": 2})
    ev(st, "claimed", at=GRACE_AGO, key="a/p0", worker_id="j1", lease_id="L1")
    ev(st, "lease_expired", at=GRACE_AGO, key="a/p0", lease_id="L1", worker_id="j1")
    assert decide(st, workers=[worker("j1", started=True)]).cancel_workers == ["j1"]
    d = decide(st, workers=[worker("j1", terminal=True, gone=True)])
    assert d.cancel_workers == [] and d.clear_fences == ["a/p0"]


def test_live_worker_fencing_a_succeeded_item_is_cancelled() -> None:
    st = state({"a": 1})
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    ev(st, "accepted", key="a/p0", lease_id="L1")
    ev(st, "fence_set", key="a/p0", worker_id="j1")
    assert decide(st, workers=[worker("j1")]).cancel_workers == ["j1"]


def test_cancel_list_is_deduplicated() -> None:
    st = state({"a": 2})
    ev(st, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    ev(st, "lease_expired", key="a/p0", lease_id="L1", worker_id="j1")
    ev(st, "cancelled", at=NOW - timedelta(seconds=200))
    assert decide(st, workers=[worker("j1")]).cancel_workers == ["j1"]


def test_cancelled_without_a_timestamp_cancels_unstarted_only() -> None:
    st = state({"a": 1})
    ev(st, "cancelled")
    st.cancelled_at = None
    ws = [worker("B", started=True), worker("A", started=False)]
    assert decide(st, workers=ws).cancel_workers == ["A"]


def test_an_open_workload_never_cancels_a_started_worker_holding_no_lease() -> None:
    """Between items a serving worker holds no lease; with work left it is the next claimer,
    and in a caught-up open workload it is the worker an append reaches (target 0 there too)."""
    st = state({"a": 2})
    ws = [worker("B", started=True), worker("C", started=True)]
    assert decide(st, workers=ws).cancel_workers == []
    caught_up = state({"a": 1})
    ev(caught_up, "claimed", key="a/p0", worker_id="B", lease_id="L1")
    ev(caught_up, "accepted", key="a/p0", lease_id="L1")
    assert decide(caught_up, workers=ws).cancel_workers == []


def test_a_lost_attempts_fence_holds_for_the_verify_grace() -> None:
    """P2-R25: a gone worker's commit may show on the volume up to a minute after its lease
    expired. A fence on an item with no accepted attempt holds until the fenced worker's last
    lost attempt ended VERIFY_GRACE_S ago -- the ledger's time, so a worker dropped from the
    views (or a restart) clears nothing early -- and the fence-clear check then runs on a
    volume that had the grace to show the result."""
    lost_at = NOW - timedelta(seconds=VERIFY_GRACE_S - 1)
    st = state({"a": 2})
    ev(st, "claimed", at=lost_at, key="a/p0", worker_id="j1", lease_id="L1")
    ev(st, "lease_expired", at=lost_at, key="a/p0", lease_id="L1", worker_id="j1")
    assert decide(st, workers=[worker("j1", terminal=True, gone=True)]).clear_fences == []
    assert decide(st, workers=[]).clear_fences == []  # dropped from the views: still held
    at_grace = decide_workload(st, lost_at + timedelta(seconds=VERIFY_GRACE_S), workers=[],
                               leases=[], started_at=LONG_AGO, window_open=True)
    assert at_grace.clear_fences == ["a/p0"]
    # on the last attempt too: the item is failed, and a valid result may still win it
    last = state({"a": 1})
    last.spec.max_attempts = 1
    ev(last, "claimed", at=lost_at, key="a/p0", worker_id="j1", lease_id="L1")
    ev(last, "lease_expired", at=lost_at, key="a/p0", lease_id="L1", worker_id="j1")
    assert last.items["a/p0"].state.value == "failed"
    assert decide(last, workers=[]).clear_fences == []
    # an item whose result is accepted has nothing left to wait for: cleared once gone
    done = state({"a": 1})
    ev(done, "claimed", key="a/p0", worker_id="j1", lease_id="L1")
    ev(done, "accepted", key="a/p0", lease_id="L1", fence_worker="j1")
    assert decide(done, workers=[]).clear_fences == ["a/p0"]
