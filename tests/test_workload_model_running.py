"""Leases, attempts and group fences in the workload model (pure)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from lab.openshift.workload.model import (
    AppendRequest,
    Event,
    ItemState,
    WorkloadState,
    apply,
    busy_groups,
    claimable,
    item_view,
    plan_append,
    progress,
    status_view,
)
from test_workload_model import NOW, apply_plan, fresh


def populated() -> WorkloadState:
    st = fresh()
    req = AppendRequest.model_validate({
        "request_id": "r1", "params": [{"id": "p", "values": {}}, {"id": "q", "values": {}}],
        "items": [{"group": "g1", "params": ["p", "q"]}, {"group": "g2", "params": ["p"]}]})
    apply_plan(st, plan_append(st, req, seq=st.last_seq + 1, at=NOW))
    return st


def ev(st: WorkloadState, kind: str, **data: Any) -> None:
    apply(st, Event(seq=st.last_seq + 1, at=NOW + timedelta(seconds=st.last_seq), kind=kind,
                    data=data))


def claim(st: WorkloadState, key: str, lease: str, worker: str = "w1", cp: bool = False) -> None:
    ev(st, "claimed", key=key, worker_id=worker, lease_id=lease, from_checkpoint=cp)


def next_key(st: WorkloadState, **kw: Any) -> str | None:
    it = claimable(st, window_left_s=kw.get("window_left_s"),
                   min_slice_s=kw.get("min_slice_s", 600))
    return None if it is None else it.key


def test_claim_then_accept() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    it = st.items["g1/p"]
    assert it.state is ItemState.running and it.attempts == 1 and it.lease_id == "L1"
    ev(st, "accepted", key="g1/p", lease_id="L1")
    assert it.state is ItemState.succeeded and it.accepted_attempt == 1
    assert it.history[0].outcome == "accepted" and it.lease_id is None
    assert item_view(st, it)["history"][0]["outcome"] == "accepted"


def test_group_busy_blocks_second_item_of_group() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    assert busy_groups(st) == {"g1"}
    assert next_key(st) == "g2/p"
    ev(st, "accepted", key="g1/p", lease_id="L1")
    assert next_key(st) == "g1/q"


def test_lease_expiry_fences_group_until_cleared() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    ev(st, "lease_expired", key="g1/p", lease_id="L1", worker_id="w1")
    it = st.items["g1/p"]
    assert it.state is ItemState.queued and it.failures == 1
    assert it.history[0].outcome == "lost" and it.history[0].reason == "worker lost (no heartbeat)"
    assert item_view(st, it)["fenced"] is True and item_view(st, it)["attempts_used"] == 1
    assert next_key(st) == "g2/p"
    ev(st, "fence_cleared", key="g1/p", worker_id="w1")
    assert next_key(st) == "g1/p"


def test_failures_reach_max_attempts() -> None:
    st = populated()
    for n in range(3):
        claim(st, "g1/p", f"L{n}")
        ev(st, "attempt_failed", key="g1/p", lease_id=f"L{n}", reason=f"boom {n}")
    it = st.items["g1/p"]
    assert it.state is ItemState.failed and it.last_reason == "boom 2"
    ev(st, "retried", keys=["g1/p", "g1/q"])
    assert it.state is ItemState.queued and it.failures == 0 and len(it.history) == 3


def test_unsaved_releases_fail_after_two_windows() -> None:
    st = populated()
    for n in range(2):
        claim(st, "g1/p", f"L{n}")
        ev(st, "released", key="g1/p", lease_id=f"L{n}", checkpointed=False)
    it = st.items["g1/p"]
    assert it.state is ItemState.failed
    assert it.last_reason == "cannot resume: no checkpoint after 2 windows"

    claim(st, "g2/p", "M0")
    ev(st, "released", key="g2/p", lease_id="M0", checkpointed=False)
    claim(st, "g2/p", "M1", cp=False)
    ev(st, "checkpointed", key="g2/p", lease_id="M1")
    ev(st, "released", key="g2/p", lease_id="M1", checkpointed=False)
    other = st.items["g2/p"]
    assert other.state is ItemState.queued and other.has_checkpoint and other.ever_checkpointed


def test_no_checkpoint_item_not_handed_out_short_window() -> None:
    st = populated()
    claim(st, "g2/p", "L1")
    ev(st, "checkpointed", key="g2/p", lease_id="L1")
    ev(st, "released", key="g2/p", lease_id="L1", checkpointed=True)
    # g1/p (no checkpoint) comes first in acceptance order, but a short window skips it
    assert next_key(st, window_left_s=1000, min_slice_s=600) == "g1/p"
    assert next_key(st, window_left_s=100, min_slice_s=600) == "g2/p"
    assert next_key(st, window_left_s=None, min_slice_s=600) == "g1/p"
    assert next_key(populated(), window_left_s=100, min_slice_s=600) is None


def test_accept_at_expiry_then_fence_set_holds_group() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    ev(st, "completion_claimed", key="g1/p", lease_id="L1", checksums={"a": "b"})
    ev(st, "accepted", key="g1/p", lease_id="L1")
    ev(st, "fence_set", key="g1/p", worker_id="w1")
    assert st.items["g1/p"].state is ItemState.succeeded
    assert busy_groups(st) == {"g1"} and next_key(st) == "g2/p"
    ev(st, "fence_cleared", key="g1/p", worker_id="other")  # not the fenced worker: no-op
    assert busy_groups(st) == {"g1"}
    ev(st, "fence_cleared", key="g1/p", worker_id="w1")
    assert next_key(st) == "g1/q"


def test_accepted_may_carry_the_checksums_it_verified() -> None:
    """Accept at lease expiry has no completion_claimed: ``accepted`` records what was
    verified, so the accepted attempt always names its files. Without them it keeps any
    checksums completion_claimed recorded."""
    st = populated()
    claim(st, "g1/p", "L1")
    ev(st, "accepted", key="g1/p", lease_id="L1", checksums={"r.txt": "ab"})
    assert st.items["g1/p"].history[0].checksums == {"r.txt": "ab"}
    claim(st, "g2/p", "L2")
    ev(st, "completion_claimed", key="g2/p", lease_id="L2", checksums={"s": "cd"})
    ev(st, "accepted", key="g2/p", lease_id="L2")
    assert st.items["g2/p"].history[0].checksums == {"s": "cd"}


def test_fence_set_refused_with_open_lease() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    with pytest.raises(ValueError, match="open lease"):
        ev(st, "fence_set", key="g1/p", worker_id="w1")


def test_retried_in_cancelled_workload_leaves_failed_items_failed() -> None:
    st = populated()
    for n in range(3):
        claim(st, "g1/p", f"L{n}")
        ev(st, "attempt_failed", key="g1/p", lease_id=f"L{n}", reason="x")
    ev(st, "cancelled")
    ev(st, "retried", keys=["g1/p"])
    assert st.items["g1/p"].state is ItemState.failed


def test_pause_and_cancel() -> None:
    st = populated()
    ev(st, "paused")
    assert next_key(st) is None
    ev(st, "resumed")
    assert next_key(st) == "g1/p"
    claim(st, "g1/p", "L1")
    ev(st, "cancelled")
    assert st.items["g1/p"].state is ItemState.running
    assert st.items["g1/q"].state is ItemState.cancelled
    assert st.items["g2/p"].state is ItemState.cancelled
    assert next_key(st) is None and st.cancelled_at is not None
    ev(st, "accepted", key="g1/p", lease_id="L1")
    assert st.items["g1/p"].state is ItemState.succeeded
    assert progress(st) == "cancelled" and status_view(st)["cancelled_at"] is not None


def test_cancel_turns_released_and_failed_running_items_cancelled() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    claim(st, "g2/p", "L2")
    ev(st, "cancelled")
    ev(st, "released", key="g1/p", lease_id="L1", checkpointed=True)
    ev(st, "attempt_failed", key="g2/p", lease_id="L2", reason="x")
    assert st.items["g1/p"].state is ItemState.cancelled
    assert st.items["g2/p"].state is ItemState.cancelled


def test_second_accept_raises() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    ev(st, "accepted", key="g1/p", lease_id="L1")
    with pytest.raises(ValueError):
        ev(st, "accepted", key="g1/p", lease_id="L1")


def test_superseded_marks_attempt_only() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    ev(st, "lease_expired", key="g1/p", lease_id="L1", worker_id="w1")
    claim(st, "g1/p", "L2", worker="w2")
    ev(st, "accepted", key="g1/p", lease_id="L2")
    ev(st, "superseded", key="g1/p", lease_id="L1")
    it = st.items["g1/p"]
    assert it.state is ItemState.succeeded and it.history[0].outcome == "superseded"


def test_completion_claimed_keeps_lease() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    ev(st, "completion_claimed", key="g1/p", lease_id="L1", checksums={"a": "b"})
    it = st.items["g1/p"]
    assert it.state is ItemState.running and it.lease_id == "L1"
    assert it.history[0].outcome == "completion_claimed" and it.history[0].checksums == {"a": "b"}
    ev(st, "accepted", key="g1/p", lease_id="L1")
    assert it.history[0].outcome == "accepted"


@pytest.mark.parametrize("kind,data", [
    ("claimed", {"key": "nope/x", "worker_id": "w", "lease_id": "L", "from_checkpoint": False}),
    ("accepted", {"key": "nope/x", "lease_id": "L"}),
    ("fence_cleared", {"key": "nope/x", "worker_id": "w"}),
    ("fence_set", {"key": "nope/x", "worker_id": "w"}),
    ("retried", {"keys": ["nope/x"]}),
])
def test_unknown_item_raises(kind: str, data: dict[str, Any]) -> None:
    st = populated()
    with pytest.raises(ValueError, match="nope/x"):
        ev(st, kind, **data)


@pytest.mark.parametrize("kind,extra", [
    ("released", {"checkpointed": True}), ("checkpointed", {}),
    ("completion_claimed", {"checksums": {}}), ("accepted", {}),
    ("attempt_failed", {"reason": "r"}), ("lease_expired", {"worker_id": "w"}),
])
def test_wrong_lease_raises(kind: str, extra: dict[str, Any]) -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    with pytest.raises(ValueError, match="lease"):
        ev(st, kind, key="g1/p", lease_id="OTHER", **extra)


def test_claim_of_running_item_raises() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    with pytest.raises(ValueError):
        claim(st, "g1/p", "L2")


def test_snapshot_roundtrip_keeps_leases() -> None:
    st = populated()
    claim(st, "g1/p", "L1")
    claim(st, "g2/p", "L2")
    ev(st, "lease_expired", key="g2/p", lease_id="L2", worker_id="w9")
    back = WorkloadState.model_validate_json(st.model_dump_json())
    assert back == st
    assert back.items["g1/p"].lease_id == "L1" and back.items["g2/p"].fence_worker == "w9"
