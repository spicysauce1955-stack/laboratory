"""WorkloadService running items: leases, verified results, tokens, operator controls, tick."""

from __future__ import annotations

import hashlib
import stat
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from lab.openshift.workload.decide import LEASE_TTL_S, RESTART_GRACE_S, VERIFY_GRACE_S, WorkerView
from lab.openshift.workload.model import AppendRequest
from lab.openshift.workload.results import (
    COMMITTED,
    STAGING,
    Listing,
    commit_staging,
    item_dir_name,
    result_digest,
)
from lab.openshift.workload.service import WorkloadError, WorkloadService
from test_workload_model import WID, spec

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
WID_B = "w-20261207-120001-def456"
W1, W2, W3 = "20261207-120001-a1a1a1", "20261207-120002-b2b2b2", "20261207-120003-c3c3c3"
GONE_LONG_AGO = LEASE_TTL_S + RESTART_GRACE_S + 1
MISMATCH = "lease is not yours or no longer open"


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> datetime:
        return self.t

    def advance(self, s: float) -> datetime:
        self.t += timedelta(seconds=s)
        return self.t


class Window:
    def __init__(self) -> None:
        self.value: tuple[bool, float | None, float] = (True, None, 0.0)

    def __call__(self) -> tuple[bool, float | None, float]:
        return self.value


def append(s: WorkloadService, groups: dict[str, int], rid: str = "r1",
           wid: str = WID) -> None:
    ids = sorted({f"p{i}" for n in groups.values() for i in range(n)})
    s.append(wid, AppendRequest.model_validate({
        "request_id": rid, "params": [{"id": p, "values": {"k": p}} for p in ids],
        "items": [{"group": g, "params": [f"p{i}" for i in range(n)]}
                  for g, n in groups.items()]}), client_digest=None)


THREE = {"g1": 2, "g2": 2, "g3": 2}


def started(root: Path, groups: dict[str, int] | None = None,
            **kw: Any) -> tuple[WorkloadService, Clock, Window]:
    clock, window = Clock(), Window()
    s = WorkloadService(root, now=clock, window=window)
    s.put_bundle(WID, [b"b"])
    assert s.create(spec(**kw))[0] == 201
    if groups is None:
        groups = THREE
    if groups:
        append(s, groups)
    for w in (W1, W2, W3):
        s.register_worker(WID, w)
    return s, clock, window


def view(job: str, *, terminal: bool = False, gone: bool = False) -> WorkerView:
    return WorkerView(job, True, terminal or gone, gone, T0)


def it(s: WorkloadService, key: str, wid: str = WID) -> dict[str, Any]:
    return next(i for i in s.items(wid, limit=5000)["items"] if i["key"] == key)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def commit(root: Path, item: dict[str, Any], files: dict[str, bytes]) -> Listing:
    adir = root / item["attempt_dir"]
    for name, data in files.items():
        (adir / STAGING / name).write_bytes(data)
    return commit_staging(adir)


def listing(files: dict[str, bytes]) -> Listing:
    """What ``complete`` sends for ``files``: ``result.json``'s listing (P2-R20)."""
    return {name: {"sha256": sha(data), "bytes": len(data)} for name, data in files.items()}


def err(fn: Callable[[], Any]) -> WorkloadError:
    with pytest.raises(WorkloadError) as ei:
        fn()
    return ei.value


def ledger_size(root: Path) -> int:
    return (root / "workloads" / WID / "ledger.jsonl").stat().st_size


# -- claim ---------------------------------------------------------------------------------


def test_claim_is_group_exclusive_and_limit_bound(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path, max_workers=2)
    a, b = s.claim(WID, W1, wait_s=0), s.claim(WID, W2, wait_s=0)
    assert a["stop"] is False and b["stop"] is False
    ia, ib = a["item"], b["item"]
    assert (ia["key"], ib["key"]) == ("g1/p0", "g2/p0")
    rel = f"workloads/{WID}/items/{item_dir_name('g1/p0')}"
    assert ia == {
        "key": "g1/p0", "group": "g1", "param_id": "p0", "params": {"k": "p0"}, "attempt": 1,
        "lease_id": ia["lease_id"], "lease_ttl_s": LEASE_TTL_S, "heartbeat_s": 20.0,
        "group_dir": f"workloads/{WID}/groups/{item_dir_name('g1')}",
        "checkpoint_dir": f"{rel}/checkpoint", "has_checkpoint": False,
        "attempt_dir": f"{rel}/attempts/1"}
    assert (tmp_path / ia["attempt_dir"] / STAGING).is_dir()
    assert (tmp_path / ia["group_dir"]).is_dir()
    # P2-R2: the limit is "nothing claimable", never a 409 that kills the worker
    assert s.claim(WID, W3, wait_s=0) == {"item": None, "stop": False, "reason": "worker_limit"}
    hist = it(s, "g1/p0")["history"]
    assert [(h["n"], h["worker_id"], h["from_checkpoint"]) for h in hist] == [(1, W1, False)]


def test_a_repeated_claim_returns_the_held_lease(tmp_path: Path) -> None:
    """A lost claim reply is safe to resend: the worker gets the item it already holds."""
    s, _, _ = started(tmp_path)
    first = s.claim(WID, W1, wait_s=0)
    assert s.claim(WID, W1, wait_s=0) == first
    assert it(s, "g1/p0")["attempts"] == 1


def test_a_completed_lease_does_not_count_against_the_limit(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path, max_workers=1)
    a = s.claim(WID, W1, wait_s=0)["item"]
    assert s.complete(WID, W1, a["lease_id"], listing({"r.txt": b"x"}))["pending"] is True
    nxt = s.claim(WID, W1, wait_s=0)["item"]
    assert nxt is not None and nxt["group"] == "g2"


def test_claim_waits_out_a_closed_or_short_window(tmp_path: Path) -> None:
    s, _, window = started(tmp_path)
    window.value = (False, None, 0.0)
    assert s.claim(WID, W1, wait_s=0) == {"item": None, "stop": False,
                                          "reason": "window_closed"}
    window.value = (True, 100.0, 600.0)  # no checkpoint: a first slice does not fit
    assert s.claim(WID, W1, wait_s=0.05)["reason"] == "nothing_claimable"
    window.value = (True, 900.0, 600.0)
    assert s.claim(WID, W1, wait_s=0)["item"]["key"] == "g1/p0"


def test_long_poll_wakes_on_append(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path, groups={})
    got: dict[str, Any] = {}
    t = threading.Thread(target=lambda: got.update(r=s.claim(WID, W1, wait_s=5)))
    t0 = time.monotonic()
    t.start()
    time.sleep(0.2)
    append(s, {"g1": 1})  # takes the workload's lock: the waiting claim does not hold it
    t.join(timeout=5)
    assert not t.is_alive()
    assert got["r"]["item"]["key"] == "g1/p0"
    assert time.monotonic() - t0 < 2.5


def test_long_poll_answers_stop_on_pause_and_gives_up_at_wait_s(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path, groups={})
    t0 = time.monotonic()
    assert s.claim(WID, W1, wait_s=0.1) == {"item": None, "stop": False,
                                            "reason": "nothing_claimable"}
    assert 0.1 <= time.monotonic() - t0 < 2
    got: dict[str, Any] = {}
    t = threading.Thread(target=lambda: got.update(r=s.claim(WID, W1, wait_s=5)))
    t0 = time.monotonic()
    t.start()
    time.sleep(0.2)
    s.pause(WID)
    t.join(timeout=5)
    assert not t.is_alive() and time.monotonic() - t0 < 2.5
    assert got["r"] == {"item": None, "stop": True, "reason": "paused"}


def test_claim_says_stop_when_finished(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path, groups={"g1": 1})
    a = s.claim(WID, W1, wait_s=0)["item"]
    s.complete(WID, W1, a["lease_id"], commit(tmp_path, a, {"r": b"1"}))
    s.seal(WID)
    assert s.claim(WID, W1, wait_s=5) == {"item": None, "stop": True, "reason": "finished"}


def test_a_fence_holder_gets_stop_not_new_work(tmp_path: Path) -> None:
    """P2-R10: a worker whose lease expired is being cancelled; it must not start new work."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    assert s.tick(WID, clock(), [view(W1)]).expire == [a["lease_id"]]
    assert s.claim(WID, W1, wait_s=0) == {"item": None, "stop": True, "reason": "lease_lost"}
    e = err(lambda: s.heartbeat(WID, W1, a["lease_id"]))
    assert (e.status, e.message) == (409, MISMATCH)
    other = s.claim(WID, W2, wait_s=0)["item"]
    assert other["group"] == "g2"  # g1 stays fenced


# -- the lease operations --------------------------------------------------------------------


def test_lease_operations_check_the_worker_and_the_open_lease(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    lease = s.claim(WID, W1, wait_s=0)["item"]["lease_id"]
    others: list[Callable[[], Any]] = [
        lambda: s.heartbeat(WID, W2, lease), lambda: s.checkpoint(WID, W2, lease),
        lambda: s.release(WID, W2, lease, checkpointed=False),
        lambda: s.complete(WID, W2, lease, {}), lambda: s.fail(WID, W2, lease, "x"),
        lambda: s.heartbeat(WID, W1, "nope"), lambda: s.complete(WID, W1, "nope", {})]
    for fn in others:
        e = err(fn)
        assert (e.status, e.message) == (409, MISMATCH)
    assert it(s, "g1/p0")["state"] == "running"
    seq = s.status(WID)["last_event_seq"]
    assert s.fail(WID, W1, lease, "boom") == {"state": "queued", "replayed": False}
    # a resent fail (its reply was lost) is the same answer, and writes nothing
    assert s.fail(WID, W1, lease, "boom") == {"state": "queued", "replayed": True}
    assert s.status(WID)["last_event_seq"] == seq + 1
    for fn in [lambda: s.heartbeat(WID, W1, lease), lambda: s.checkpoint(WID, W1, lease),
               lambda: s.release(WID, W1, lease, checkpointed=True)]:
        assert err(fn).status == 409


def test_heartbeat_is_in_memory_keeps_the_lease_and_says_stop_when_paused(
        tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    size = ledger_size(tmp_path)
    clock.advance(RESTART_GRACE_S)
    assert s.heartbeat(WID, W1, a["lease_id"]) == {"action": "continue",
                                                   "lease_ttl_s": LEASE_TTL_S}
    assert ledger_size(tmp_path) == size
    clock.advance(LEASE_TTL_S - 10)  # long after the claim, but not after the heartbeat
    assert s.tick(WID, clock(), [view(W1)]).expire == []
    assert s.pause(WID) == {"workload_id": WID, "phase": "open", "paused": True,
                            "already": False}
    assert s.pause(WID)["already"] is True
    assert s.heartbeat(WID, W1, a["lease_id"])["action"] == "stop"
    assert s.claim(WID, W2, wait_s=0) == {"item": None, "stop": True, "reason": "paused"}
    assert s.resume(WID) == {"workload_id": WID, "phase": "open", "paused": False,
                             "already": False}
    assert s.resume(WID)["already"] is True
    assert s.heartbeat(WID, W1, a["lease_id"])["action"] == "continue"


def test_checkpoint_then_release_resumes_from_it(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    assert s.checkpoint(WID, W1, a["lease_id"]) == {"has_checkpoint": True}
    assert s.release(WID, W1, a["lease_id"], checkpointed=True,
                     reason="window closing") == {"state": "queued", "replayed": False}
    assert s.release(WID, W1, a["lease_id"], checkpointed=True)["replayed"] is True
    b = s.claim(WID, W2, wait_s=0)["item"]
    assert (b["key"], b["attempt"], b["has_checkpoint"]) == ("g1/p0", 2, True)
    hist = it(s, "g1/p0")["history"]
    assert [h["outcome"] for h in hist] == ["released", None]
    assert hist[1]["from_checkpoint"] is True and it(s, "g1/p0")["attempts_used"] == 0


def test_release_or_fail_never_drops_a_result_being_verified(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    assert s.complete(WID, W1, a["lease_id"], listing({"r": b"1"}))["pending"] is True
    for fn in [lambda: s.release(WID, W1, a["lease_id"], checkpointed=False),
               lambda: s.fail(WID, W1, a["lease_id"], "x")]:
        assert err(fn).status == 409
    assert it(s, "g1/p0")["state"] == "running"


def test_a_release_claiming_a_checkpoint_it_never_saved_counts_as_unsaved(
        tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    for w in (W1, W2):
        a = s.claim(WID, w, wait_s=0)["item"]
        s.release(WID, w, a["lease_id"], checkpointed=True)
    got = it(s, "g1/p0")
    assert got["state"] == "failed"
    assert got["last_reason"] == "cannot resume: no checkpoint after 2 windows"


def test_fail_reason_is_masked_and_cut(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    tok = s.worker_token(WID)
    secret = "s" * 40
    s.fail(WID, W1, a["lease_id"], f"sent {tok} then API_KEY={secret} " + "and more " * 300)
    reason = it(s, "g1/p0")["history"][0]["reason"]
    assert len(reason) == 500 and tok not in reason and secret not in reason
    assert reason.startswith("sent ")
    assert tok not in (tmp_path / "workloads" / WID / "ledger.jsonl").read_text()


# -- results ---------------------------------------------------------------------------------


def test_complete_accepts_once_and_supersedes_late_duplicate(tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path)
    first = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)  # W1 goes silent: its lease expires, g1 is fenced
    assert s.tick(WID, clock(), [view(W1)]).expire == [first["lease_id"]]
    assert it(s, "g1/p0")["state"] == "queued" and it(s, "g1/p0")["fenced"]
    clock.advance(VERIFY_GRACE_S)  # P2-R25: a lost attempt's fence holds the verify grace
    s.tick(WID, clock(), [view(W1, gone=True)])  # reported gone: the fence clears
    second = s.claim(WID, W2, wait_s=0)["item"]
    assert (second["key"], second["attempt"]) == ("g1/p0", 2)
    sums = commit(tmp_path, second, {"r.txt": b"2"})
    ok = {"accepted": True, "pending": False, "reason": None}
    assert s.complete(WID, W2, second["lease_id"], sums) == ok
    assert s.complete(WID, W2, second["lease_id"], sums) == ok  # a resent complete
    # W1 was not really gone: it commits and completes its stale attempt late
    late = commit(tmp_path, first, {"r.txt": b"1"})
    r = s.complete(WID, W1, first["lease_id"], late)
    assert r["accepted"] is False and r["pending"] is False and "superseded" in r["reason"]
    seq = s.status(WID)["last_event_seq"]
    assert s.complete(WID, W1, first["lease_id"], late) == r
    assert s.status(WID)["last_event_seq"] == seq
    m = next(i for i in s.manifest(WID)["items"] if i["key"] == "g1/p0")
    assert m["state"] == "succeeded" and m["accepted_attempt"] == 2
    assert [h["outcome"] for h in m["history"]] == ["superseded", "accepted"]
    assert m["history"][1]["result_sha256"] == result_digest(sums)
    assert m["history"][1]["files"] == 1 and "checksums" not in m["history"][1]


def test_killed_after_commit_before_ack_is_accepted_at_expiry(tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    sums = commit(tmp_path, a, {"r.txt": b"done"})  # ... and the pod is killed: no complete
    clock.advance(GONE_LONG_AGO)
    seq = s.status(WID)["last_event_seq"]
    d = s.tick(WID, clock(), [view(W1)])
    assert d.expire == [a["lease_id"]]
    assert s.status(WID)["last_event_seq"] == seq + 1  # P2-R12: one event, accepted + fence
    assert '"fence_set"' not in (tmp_path / "workloads" / WID / "ledger.jsonl").read_text()
    got = it(s, "g1/p0")
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 1 and got["fenced"]
    assert got["history"][0]["outcome"] == "accepted"
    assert got["history"][0]["result_sha256"] == result_digest(sums)
    # never re-run, and its group stays held until the worker job is confirmed gone
    assert s.claim(WID, W2, wait_s=0)["item"]["group"] == "g2"
    assert s.tick(WID, clock(), [view(W1), view(W2)]).clear_fences == []
    d2 = s.tick(WID, clock(), [view(W1, gone=True), view(W2)])
    assert d2.clear_fences == ["g1/p0"] and not it(s, "g1/p0")["fenced"]
    assert s.claim(WID, W3, wait_s=0)["item"]["key"] == "g1/p1"


def kinds(root: Path) -> list[str]:
    import json

    lines = (root / "workloads" / WID / "ledger.jsonl").read_text().splitlines()
    return [json.loads(line)["kind"] for line in lines]


@pytest.mark.parametrize("max_attempts", [3, 1])
def test_a_late_verified_complete_of_a_lost_attempt_wins(tmp_path: Path,
                                                         max_attempts: int) -> None:
    """P2-R11: the lost worker kept running and completes first: its result is the first
    verified one, so it wins -- also at the attempt limit, where the loss failed the item."""
    s, clock, _ = started(tmp_path, max_attempts=max_attempts)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])
    assert it(s, "g1/p0")["state"] == ("queued" if max_attempts > 1 else "failed")
    sums = commit(tmp_path, a, {"r.txt": b"late"})
    assert s.complete(WID, W1, a["lease_id"], sums) == {
        "accepted": True, "pending": False, "reason": None}
    got = it(s, "g1/p0")
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 1 and got["fenced"]
    assert [h["outcome"] for h in got["history"]] == ["accepted"]
    assert kinds(tmp_path).count("accepted") == 1
    assert s.complete(WID, W1, a["lease_id"], sums)["accepted"] is True  # resent: same answer
    assert kinds(tmp_path).count("accepted") == 1
    # the group stays held until that worker is gone
    assert s.claim(WID, W2, wait_s=0)["item"]["group"] == "g2"
    assert s.tick(WID, clock(), [view(W1, gone=True), view(W2)]).clear_fences == ["g1/p0"]
    assert s.claim(WID, W3, wait_s=0)["item"]["key"] == "g1/p1"


def test_a_late_complete_not_yet_visible_is_pending_then_accepted_at_fence_clear(
        tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])
    sums = listing({"r.txt": b"late"})
    assert s.complete(WID, W1, a["lease_id"], sums) == {  # never a 409 on this path
        "accepted": False, "pending": True, "reason": None}
    assert it(s, "g1/p0")["state"] == "queued"
    commit(tmp_path, a, {"r.txt": b"late"})  # visible now; the worker then dies
    clock.advance(VERIFY_GRACE_S)  # P2-R25: the fence holds the verify grace from the loss
    s.tick(WID, clock(), [view(W1, gone=True)])
    got = it(s, "g1/p0")
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 1 and not got["fenced"]
    assert got["history"][0]["result_sha256"] == result_digest(sums)


def test_a_commit_after_expiry_without_complete_is_accepted_at_fence_clear(
        tmp_path: Path) -> None:
    """P2-R11: a commit after the expiry check (or one the volume hid then), whose complete
    never arrived, is found when the fence is about to clear -- the attempt is final then."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])
    assert it(s, "g1/p0")["history"][0]["outcome"] == "lost"
    sums = commit(tmp_path, a, {"r.txt": b"x"})
    assert s.tick(WID, clock(), [view(W1)]).clear_fences == []  # alive: nothing yet
    assert it(s, "g1/p0")["state"] == "queued"
    clock.advance(VERIFY_GRACE_S)  # P2-R25: the fence holds the verify grace from the loss
    d = s.tick(WID, clock(), [view(W1, gone=True)])
    assert d.clear_fences == ["g1/p0"]
    got = it(s, "g1/p0")
    assert got["state"] == "succeeded"
    assert got["history"][0]["result_sha256"] == result_digest(sums)
    assert not got["fenced"]
    assert s.claim(WID, W2, wait_s=0)["item"]["key"] == "g1/p1"  # the group is free


def test_a_lost_attempt_with_a_bad_commit_is_not_accepted_at_fence_clear(
        tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])
    commit(tmp_path, a, {"r.txt": b"x"})
    (tmp_path / a["attempt_dir"] / "committed" / "r.txt").write_bytes(b"truncat")
    clock.advance(VERIFY_GRACE_S)  # P2-R25: the fence holds the verify grace from the loss
    s.tick(WID, clock(), [view(W1, gone=True)])
    got = it(s, "g1/p0")
    assert got["state"] == "queued" and not got["fenced"]
    assert got["history"][0]["outcome"] == "lost"


def test_settle_rechecks_so_two_verifications_accept_once(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A complete and a tick verify the same attempt at once: exactly one ``accepted``."""
    from lab.openshift.workload import results

    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    sums = commit(tmp_path, a, {"r.txt": b"1"})
    real = results.verify_committed
    calls: list[int] = []

    def racing(adir: Path, digest: str | None, **kw: Any) -> results.Verdict:
        calls.append(1)
        if len(calls) == 1:  # complete's check, outside the lock: the tick verifies meanwhile
            assert s.tick(WID, clock(), [view(W1)]).verify == [a["lease_id"]]
        return real(adir, digest, **kw)

    monkeypatch.setattr(results, "verify_committed", racing)
    assert s.complete(WID, W1, a["lease_id"], sums)["accepted"] is True
    # I4: the tick leaves a result complete is verifying -- one hash, one accepted
    assert len(calls) == 1 and kinds(tmp_path).count("accepted") == 1


def test_expire_rechecks_a_heartbeat_heard_during_the_check(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.openshift.workload import results

    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    real = results.verify_committed

    def heard(adir: Path, digest: str | None, **kw: Any) -> results.Verdict:
        s.heartbeat(WID, W1, a["lease_id"])  # the worker was only slow
        return real(adir, digest, **kw)

    monkeypatch.setattr(results, "verify_committed", heard)
    seq = s.status(WID)["last_event_seq"]
    assert s.tick(WID, clock(), [view(W1)]).expire == [a["lease_id"]]
    assert s.status(WID)["last_event_seq"] == seq and it(s, "g1/p0")["state"] == "running"


def test_expire_rechecks_a_complete_made_during_the_check(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.openshift.workload import results

    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    sums = commit(tmp_path, a, {"r.txt": b"1"})
    clock.advance(GONE_LONG_AGO)
    real = results.verify_committed
    answers: list[dict[str, Any]] = []
    sent: list[threading.Thread] = []

    def completed(adir: Path, digest: str | None, **kw: Any) -> results.Verdict:
        if not sent:  # the expiry's check of its own result: the complete arrives meanwhile
            sent.append(threading.Thread(target=lambda: answers.append(
                s.complete(WID, W1, a["lease_id"], sums))))
            sent[0].start()
            deadline = time.monotonic() + 10  # it is recorded, then waits for this verdict
            while (it(s, "g1/p0")["history"][0]["outcome"] != "completion_claimed"
                   and time.monotonic() < deadline):
                time.sleep(0.01)
        return real(adir, digest, **kw)

    monkeypatch.setattr(results, "verify_committed", completed)
    s.tick(WID, clock(), [view(W1)])
    sent[0].join(10)
    assert answers == [{"accepted": True, "pending": False, "reason": None}]
    assert kinds(tmp_path).count("accepted") == 1 and not it(s, "g1/p0")["fenced"]


def test_reasons_are_cut_before_masking_and_masked_outside_the_lock(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.openshift.workload import service as svc_mod

    s, _, _ = started(tmp_path)
    lock = s._entry(WID).lock
    seen: list[int] = []
    real = svc_mod.mask_text

    def checked(text: str) -> str:
        assert not lock.locked()
        seen.append(len(text))
        return real(text)

    monkeypatch.setattr(svc_mod, "mask_text", checked)
    a = s.claim(WID, W1, wait_s=0)["item"]
    s.fail(WID, W1, a["lease_id"], "boom " * 1_000_000)
    b = s.claim(WID, W2, wait_s=0)["item"]
    s.release(WID, W2, b["lease_id"], checkpointed=False, reason="r" * 10_000)
    c = s.claim(WID, W3, wait_s=0)["item"]
    commit(tmp_path, c, {"r.txt": b"x"})
    s.complete(WID, W3, c["lease_id"], listing({"r.txt": b"y"}))  # a verification failure
    assert len(seen) == 3 and max(seen) <= 4 * 500


def test_a_stale_lease_index_entry_is_never_counted(tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path, max_workers=2)
    s.claim(WID, W1, wait_s=0)
    s._entry(WID).leases["stale"] = "g1/p0"  # an index entry the item's lease disagrees with
    assert s.claim(WID, W2, wait_s=0)["item"]["group"] == "g2"
    clock.advance(GONE_LONG_AGO)
    assert "stale" not in s.tick(WID, clock(), [view(W1), view(W2)]).expire


def test_operator_controls_recheck_broken_under_the_lock(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s, _, _ = started(tmp_path)
    real = s._entry

    def breaks_meanwhile(wid: str) -> Any:
        entry = real(wid)
        s.broken[wid] = "ledger.jsonl line 2 is unreadable"  # after the lookup, before the lock
        return entry

    monkeypatch.setattr(s, "_entry", breaks_meanwhile)
    seq = s._entries[WID].state.last_seq
    for fn in [lambda: s.pause(WID), lambda: s.resume(WID), lambda: s.cancel(WID),
               lambda: s.retry(WID, None)]:
        e = err(fn)
        assert e.status == 503 and e.broken
        s.broken.pop(WID)
    assert s._entries[WID].state.last_seq == seq


def test_a_release_for_a_pause_does_not_count_toward_the_two_windows(tmp_path: Path) -> None:
    """P2-R15: only a release at a window close counts."""
    s, _, _ = started(tmp_path)
    for w in (W1, W2, W3):
        a = s.claim(WID, w, wait_s=0)["item"]
        assert a["key"] == "g1/p0"
        s.pause(WID)
        assert s.release(WID, w, a["lease_id"], checkpointed=False)["state"] == "queued"
        s.resume(WID)
    assert it(s, "g1/p0")["state"] == "queued"
    for w in (W1, W2):
        a = s.claim(WID, w, wait_s=0)["item"]
        s.release(WID, w, a["lease_id"], checkpointed=False)
    assert it(s, "g1/p0")["state"] == "failed"


def test_not_visible_then_visible_within_grace(tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    b = s.claim(WID, W2, wait_s=0)["item"]
    sums = listing({"r.txt": b"late"})
    pending = {"accepted": False, "pending": True, "reason": None}
    assert s.complete(WID, W1, a["lease_id"], sums) == pending
    assert s.complete(WID, W2, b["lease_id"], sums) == pending
    clock.advance(30)
    commit(tmp_path, a, {"r.txt": b"late"})  # the volume shows a's commit now; b's never
    assert s.tick(WID, clock(), [view(W1), view(W2)]).verify == [a["lease_id"], b["lease_id"]]
    assert it(s, a["key"])["state"] == "succeeded"
    assert it(s, b["key"])["state"] == "running"
    clock.advance(LEASE_TTL_S + RESTART_GRACE_S)  # silent since: a completed lease never expires
    d = s.tick(WID, clock(), [view(W1), view(W2)])
    assert d.expire == [] and d.fail_unverified == [b["lease_id"]]
    got = it(s, b["key"])
    assert got["state"] == "queued" and got["attempts_used"] == 1
    assert got["history"][0]["reason"] == "result not found or invalid after 120s: not visible yet"


def test_a_visible_but_wrong_result_fails_the_attempt_at_once(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    commit(tmp_path, a, {"r.txt": b"x"})
    r = s.complete(WID, W1, a["lease_id"], listing({"r.txt": b"y"}))
    assert r["accepted"] is False and r["pending"] is False and "result.json" in r["reason"]
    assert it(s, "g1/p0")["state"] == "queued"
    assert it(s, "g1/p0")["history"][0]["outcome"] == "failed"


def test_complete_refuses_unsafe_names_and_other_checksums(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    lease = s.claim(WID, W1, wait_s=0)["item"]["lease_id"]
    ok = {"sha256": sha(b""), "bytes": 0}
    for bad in [{"../x": ok}, {"/etc/passwd": ok}, {"": ok}, {"a//b": ok}, {"a/./b": ok},
                {"result.json": ok}, {"r": {"sha256": "nothex", "bytes": 0}},
                {"r": {"sha256": sha(b"").upper(), "bytes": 0}}, {"r": sha(b"")},
                {"r": {"sha256": sha(b"")}}, {"r": {"sha256": sha(b""), "bytes": -1}},
                {"r": {"sha256": sha(b""), "bytes": True}},
                {"r": {"sha256": sha(b""), "bytes": 0, "mode": 420}}]:
        assert err(lambda bad=bad: s.complete(WID, W1, lease, bad)).status == 400, bad
    assert it(s, "g1/p0")["history"][0]["outcome"] is None
    assert s.complete(WID, W1, lease, listing({"r": b"1"}))["pending"] is True
    e = err(lambda: s.complete(WID, W1, lease, listing({"r": b"2"})))
    assert e.status == 409


def test_restart_keeps_leases_and_grace(tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path)
    silent = s.claim(WID, W1, wait_s=0)["item"]
    alive = s.claim(WID, W2, wait_s=0)["item"]
    clock.advance(600)  # the controller was down a while
    s2 = WorkloadService(tmp_path, now=clock)  # started_at: now
    s2.load_all()
    assert s2.started_at == clock()
    clock.advance(RESTART_GRACE_S / 2)
    assert s2.tick(WID, clock(), [view(W1), view(W2)]).expire == []
    assert it(s2, "g1/p0")["state"] == "running"
    clock.advance(RESTART_GRACE_S / 2 - 20)
    assert s2.heartbeat(WID, W2, alive["lease_id"])["action"] == "continue"
    clock.advance(30)  # the restart grace is over; W2 heartbeated inside it, W1 never did
    assert s2.tick(WID, clock(), [view(W1), view(W2)]).expire == [silent["lease_id"]]
    assert it(s2, "g1/p0")["state"] == "queued" and it(s2, "g2/p0")["state"] == "running"


def test_tick_returns_the_decision_and_clears_fences_of_absent_workers(tmp_path: Path) -> None:
    s, clock, window = started(tmp_path, max_workers=2)
    d = s.tick(WID, clock(), [])
    assert d.start_workers == 2 and d.waiting is None
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])
    assert it(s, a["key"])["fenced"]
    clock.advance(VERIFY_GRACE_S)  # P2-R25: the fence holds the verify grace from the loss
    assert s.tick(WID, clock(), []).clear_fences == [a["key"]]  # no such worker job: gone
    assert not it(s, a["key"])["fenced"]
    window.value = (False, None, 0.0)
    assert s.tick(WID, clock(), []).waiting == "window_closed"


# -- tokens ----------------------------------------------------------------------------------


def test_worker_token_scoping(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    s.put_bundle(WID_B, [b"b"])
    s.create(spec(workload_id=WID_B))
    ta, tb = s.worker_token(WID), s.worker_token(WID_B)
    assert ta != tb and len(ta) == 64
    wl = tmp_path / "workloads"
    for wid, tok in [(WID, ta), (WID_B, tb)]:
        f = wl / wid / "worker.token"
        assert f.read_text() == tok and stat.S_IMODE(f.stat().st_mode) == 0o644
    assert stat.S_IMODE((wl / ".worker-secret").stat().st_mode) == 0o600
    s.check_worker(WID, ta, W1)
    s.register_worker(WID_B, W1)
    errors = [err(lambda: s.check_worker(WID_B, ta, W1)),  # A's token on B
              err(lambda: s.check_worker(WID, "", W1)),
              err(lambda: s.check_worker(WID, ta, "20261207-130000-dddddd"))]  # unregistered
    s.check_worker(WID_B, tb, W1)
    s.forget_worker(WID, W1)
    errors.append(err(lambda: s.check_worker(WID, ta, W1)))
    assert [e.status for e in errors] == [403] * 4
    assert all(ta not in e.message and tb not in e.message for e in errors)
    # the secret outlives the controller: a restarted one derives the same tokens
    assert WorkloadService(tmp_path).worker_token(WID) == ta


def test_token_file_is_written_on_load_when_missing(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    f = tmp_path / "workloads" / WID / "worker.token"
    tok = f.read_text()
    f.unlink()
    s2 = WorkloadService(tmp_path)
    s2.load_all()
    assert f.read_text() == tok and stat.S_IMODE(f.stat().st_mode) == 0o644
    assert WID not in s2.broken


def test_two_services_never_race_two_secrets(tmp_path: Path) -> None:
    services = [WorkloadService(tmp_path) for _ in range(8)]
    barrier = threading.Barrier(8)
    out: list[str] = []

    def run(svc: WorkloadService) -> None:
        barrier.wait()
        out.append(svc.worker_token(WID))

    ts = [threading.Thread(target=run, args=(svc,)) for svc in services]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=10)
    assert len(out) == 8 and len(set(out)) == 1
    assert [p.name for p in (tmp_path / "workloads").iterdir()] == [".worker-secret"]


# -- operator controls -----------------------------------------------------------------------


def test_cancel_preserves_results_and_accepts_late_result(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path, groups={"g1": 1, "g2": 1, "g3": 1})
    a = s.claim(WID, W1, wait_s=0)["item"]
    s.complete(WID, W1, a["lease_id"], commit(tmp_path, a, {"r": b"a"}))
    b = s.claim(WID, W2, wait_s=0)["item"]
    assert (a["key"], b["key"]) == ("g1/p0", "g2/p0")
    r = s.cancel(WID)
    assert r == {"workload_id": WID, "phase": "cancelled", "paused": False, "already": False}
    assert s.cancel(WID)["already"] is True
    assert [it(s, k)["state"] for k in ("g1/p0", "g2/p0", "g3/p0")] == [
        "succeeded", "running", "cancelled"]
    assert s.claim(WID, W3, wait_s=0) == {"item": None, "stop": True, "reason": "cancelled"}
    assert s.heartbeat(WID, W2, b["lease_id"])["action"] == "stop"
    late = s.complete(WID, W2, b["lease_id"], commit(tmp_path, b, {"r": b"b"}))
    assert late["accepted"] is True
    m = s.manifest(WID)
    assert m["phase"] == "cancelled"
    assert {i["key"]: (i["state"], i["accepted_attempt"]) for i in m["items"]} == {
        "g1/p0": ("succeeded", 1), "g2/p0": ("succeeded", 1), "g3/p0": ("cancelled", None)}
    assert err(lambda: s.resume(WID)).status == 409
    assert err(lambda: s.retry(WID, None)).status == 409


def test_retry_selected_and_all_failed(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path, groups={"g1": 1, "g2": 1, "g3": 1}, max_attempts=1)
    for w in (W1, W2):
        x = s.claim(WID, w, wait_s=0)["item"]
        assert s.fail(WID, w, x["lease_id"], "boom")["state"] == "failed"
    c = s.claim(WID, W3, wait_s=0)["item"]
    s.complete(WID, W3, c["lease_id"], commit(tmp_path, c, {"r": b"c"}))
    assert [it(s, k)["state"] for k in ("g1/p0", "g2/p0", "g3/p0")] == [
        "failed", "failed", "succeeded"]
    r = s.retry(WID, ["g1/p0"])
    assert r == {"workload_id": WID, "retried": ["g1/p0"], "retried_count": 1,
                 "retried_truncated": False, "already": False}
    assert [it(s, k)["state"] for k in ("g1/p0", "g2/p0")] == ["queued", "failed"]
    assert s.retry(WID, None)["retried"] == ["g2/p0"]
    assert s.retry(WID, ["g1/p0"])["already"] is True  # queued already: resending is a no-op
    assert s.retry(WID, None)["already"] is True
    for keys in (["g3/p0"], ["nope/p0"], ["g1/p0", "g3/p0"], []):
        e = err(lambda keys=keys: s.retry(WID, keys))
        assert e.status == 400 and all(k in e.message for k in keys if k != "g1/p0"), keys
    x = s.claim(WID, W1, wait_s=0)["item"]
    assert (x["key"], x["attempt"]) == ("g1/p0", 2)  # attempt numbers continue


def test_cancel_refuses_a_finished_workload(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path, groups={"g1": 1})
    a = s.claim(WID, W1, wait_s=0)["item"]
    s.complete(WID, W1, a["lease_id"], commit(tmp_path, a, {"r": b"1"}))
    s.seal(WID)
    assert err(lambda: s.cancel(WID)).status == 409
    assert s.status(WID)["phase"] == "finished"


def test_unknown_workload_and_broken_workload(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    assert err(lambda: s.claim(WID_B, W1, wait_s=0)).status == 404
    assert err(lambda: s.claim("w-1", W1, wait_s=0)).status == 400
    s._mark_broken(WID, "ledger.jsonl line 2 is unreadable")
    e = err(lambda: s.claim(WID, W1, wait_s=0))
    assert e.status == 503 and e.broken
    assert err(lambda: s.tick(WID, T0, [])).broken


def test_worker_ops_never_take_the_registry_lock(tmp_path: Path) -> None:
    """C-3: ``create`` holds the registry lock across fsyncs; the worker hot path does not wait
    for it."""
    s, _, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    with s._reg:
        out: dict[str, Any] = {}
        t = threading.Thread(target=lambda: out.update(
            hb=s.heartbeat(WID, W1, a["lease_id"]), c=s.claim(WID, W2, wait_s=0)))
        t.start()
        t.join(timeout=5)
        assert not t.is_alive()
    assert out["hb"]["action"] == "continue" and out["c"]["item"] is not None


# -- P2-R20: one digest per result; the file limit on every accept path -----------------------


def test_the_ledger_keeps_a_digest_and_a_count_never_the_file_list(tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    sums = commit(tmp_path, a, {f"part-{n:04d}.csv": b"%d" % n for n in range(1000)})
    before = ledger_size(tmp_path)
    assert s.complete(WID, W1, a["lease_id"], sums)["accepted"] is True
    text = (tmp_path / "workloads" / WID / "ledger.jsonl").read_text()
    assert "part-0999.csv" not in text and "sha256\"" not in text.replace("result_sha256", "")
    assert ledger_size(tmp_path) - before < 1000  # two events, not 1,000 checksums
    got = it(s, "g1/p0")["history"][0]
    assert got["result_sha256"] == result_digest(sums) and got["files"] == 1000


@pytest.fixture
def three_files_max(monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.openshift.workload import service as svc_mod

    monkeypatch.setattr(svc_mod, "RESULT_FILES_MAX", 3)


FOUR = {f"f{n}": b"x" for n in range(4)}
OVER = "a result holds at most 3 files; this one lists 4"


def test_complete_refuses_a_result_over_the_file_limit(tmp_path: Path,
                                                       three_files_max: None) -> None:
    s, _, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    e = err(lambda: s.complete(WID, W1, a["lease_id"], commit(tmp_path, a, FOUR)))
    assert e.status == 400 and "at most 3 files" in e.message


def test_an_expiry_never_accepts_a_result_over_the_file_limit(tmp_path: Path,
                                                              three_files_max: None) -> None:
    """A worker that bypassed the SDK commits 4 files and dies before ack: at expiry the result
    is refused with the plain reason -- the attempt is lost (fenced), never accepted."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    commit(tmp_path, a, FOUR)
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])
    got = it(s, "g1/p0")
    assert got["state"] == "queued" and got["accepted_attempt"] is None and got["fenced"]
    assert got["history"][0]["outcome"] == "lost" and OVER in got["history"][0]["reason"]
    assert OVER in got["last_reason"]
    clock.advance(VERIFY_GRACE_S)  # P2-R25: the fence holds the verify grace from the loss
    s.tick(WID, clock(), [view(W1, gone=True)])  # the fence-clear check refuses it too
    got = it(s, "g1/p0")
    assert got["accepted_attempt"] is None and not got["fenced"]
    assert kinds(tmp_path).count("accepted") == 0


def test_a_fence_clear_never_accepts_a_late_commit_over_the_file_limit(
        tmp_path: Path, three_files_max: None) -> None:
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])  # lost: nothing committed yet
    commit(tmp_path, a, FOUR)  # the cut-off worker commits after its expiry
    e = err(lambda: s.complete(WID, W1, a["lease_id"], commit_listing(tmp_path, a)))
    assert e.status == 400  # a late complete is held to the limit too
    clock.advance(VERIFY_GRACE_S)  # P2-R25: the fence holds the verify grace from the loss
    s.tick(WID, clock(), [view(W1, gone=True)])
    got = it(s, "g1/p0")
    assert got["accepted_attempt"] is None and got["state"] == "queued" and not got["fenced"]


def commit_listing(root: Path, item: dict[str, Any]) -> Listing:
    from lab.openshift.workload.results import COMMITTED, RESULT_JSON, parse_listing

    return parse_listing((root / item["attempt_dir"] / COMMITTED / RESULT_JSON).read_bytes())


def test_the_snapshot_per_accepted_item_stays_small_with_1000_file_results(
        tmp_path: Path) -> None:
    """C1: accepted items whose results hold 1,000 files each cost the state -- and so the
    snapshot, and the controller's memory -- a few hundred bytes per item, not the list."""
    s, clock, _ = started(tmp_path, groups={f"g{n}": 1 for n in range(8)}, max_workers=8)
    workers = [f"20261207-1201{n:02d}-a1a1a1" for n in range(8)]
    for w in workers:
        s.register_worker(WID, w)
    for w in workers:
        a = s.claim(WID, w, wait_s=0)["item"]
        files = {f"out/part-{n:04d}.csv": b"" for n in range(1000)}
        (tmp_path / a["attempt_dir"] / STAGING / "out").mkdir()
        assert s.complete(WID, w, a["lease_id"], commit(tmp_path, a, files))["accepted"]
    entry = s._entry(WID)
    size = entry.ledger.write_snapshot(entry.state)
    assert size / len(entry.state.items) < 800, size


def test_an_empty_result_committed_after_expiry_is_accepted_at_fence_clear(
        tmp_path: Path) -> None:
    """I1: a verified EMPTY result (no files) of a lost attempt is a result like any other --
    it was once dropped as falsy and the item re-queued."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])
    assert it(s, "g1/p0")["history"][0]["outcome"] == "lost"
    assert commit(tmp_path, a, {}) == {}  # the cut-off worker commits an empty result
    clock.advance(VERIFY_GRACE_S)  # P2-R25: the fence holds the verify grace from the loss
    d = s.tick(WID, clock(), [view(W1, gone=True)])
    assert d.clear_fences == ["g1/p0"]
    got = it(s, "g1/p0")
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 1 and not got["fenced"]
    assert got["history"][0]["files"] == 0


@pytest.mark.parametrize("max_attempts", [3, 1])
def test_a_gone_workers_commit_the_volume_shows_late_is_accepted_as_attempt_1(
        tmp_path: Path, max_attempts: int) -> None:
    """P2-R25: W1 commits and dies; the volume shows ``committed/`` only 60 s after its lease
    expired (gone fast path, P2-R21). The worker is dropped from the views a tick later --
    which used to clear the fence at once, re-queue the item and hand it out as attempt 2,
    throwing the valid result away (on the last attempt: ``failed`` with it on disk). The fence
    now holds VERIFY_GRACE_S from the loss, so its check finds the result: attempt 1 wins."""
    s, clock, _ = started(tmp_path, max_attempts=max_attempts)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(30)
    assert s.tick(WID, clock(), [view(W1, gone=True)]).expire == [a["lease_id"]]
    got = it(s, "g1/p0")
    assert got["history"][0]["outcome"] == "lost" and got["fenced"]
    clock.advance(30)
    d = s.tick(WID, clock(), [])  # W1 dropped from the views; nothing visible yet
    assert d.clear_fences == [] and it(s, "g1/p0")["fenced"]
    b = s.claim(WID, W2, wait_s=0)["item"]
    assert b["group"] == "g2"  # g1 stays held: no attempt 2
    clock.advance(30)
    sums = commit(tmp_path, a, {"r.txt": b"done"})  # visible 60 s after the expiry
    assert s.tick(WID, clock(), [view(W2)]).clear_fences == []
    clock.advance(VERIFY_GRACE_S - 60)
    assert s.tick(WID, clock(), [view(W2)]).clear_fences == ["g1/p0"]
    got = it(s, "g1/p0")
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 1 and not got["fenced"]
    assert got["attempts"] == 1 and [h["outcome"] for h in got["history"]] == ["accepted"]
    assert got["history"][0]["result_sha256"] == result_digest(sums)
    assert kinds(tmp_path).count("accepted") == 1
    assert s.claim(WID, W3, wait_s=0)["item"]["key"] == "g1/p1"  # the group is free now


def test_the_fence_hold_counts_from_the_ledger_across_a_restart(tmp_path: Path) -> None:
    """P2-R25: the hold is timed by the lost attempt's end in the ledger, never by memory: a
    controller restarted inside it keeps the fence, and its check accepts the late result."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    s.tick(WID, clock(), [view(W1, gone=True)])
    clock.advance(VERIFY_GRACE_S / 2)
    s2 = WorkloadService(tmp_path, now=clock)
    s2.load_all()
    assert s2.tick(WID, clock(), []).clear_fences == [] and it(s2, "g1/p0")["fenced"]
    sums = commit(tmp_path, a, {"r.txt": b"late"})
    clock.advance(VERIFY_GRACE_S / 2)
    assert s2.tick(WID, clock(), []).clear_fences == ["g1/p0"]
    got = it(s2, "g1/p0")
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 1 and not got["fenced"]
    assert got["history"][0]["result_sha256"] == result_digest(sums)

# -- I2: an accepted item's checkpoint is removed -------------------------------------------


CKPT_DIRS = ("checkpoint", "checkpoint.prev", "checkpoint.staging")


def checkpointed(root: Path, s: WorkloadService, wid: str, item: dict[str, Any]) -> list[Path]:
    """Give ``item`` a committed checkpoint, a previous one and an unfinished save: what a
    worker leaves behind. The paths, all present."""
    ck = root / item["checkpoint_dir"]
    paths = [ck.with_name(name) for name in CKPT_DIRS]
    for p in paths:
        (p / "sub").mkdir(parents=True)
        (p / "state.bin").write_bytes(b"x" * 64)
        (p / "sub" / "more").write_bytes(b"y")
    s.checkpoint(wid, item["worker_id"], item["lease_id"])
    return paths


def test_an_accepted_items_checkpoint_is_removed_outside_the_lock(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch
                                                                 ) -> None:
    """I2 (spec: "deleted once its result is accepted"): the item's checkpoint, the previous
    one and an unfinished save all go, the result stays -- removed outside the workload's
    lock, so a claim never waits behind a slow volume."""
    from lab.openshift.workload import service as service_mod

    s, _, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    a["worker_id"] = W1
    paths = checkpointed(tmp_path, s, WID, a)
    other = s.claim(WID, W2, wait_s=0)["item"]  # still running: its checkpoint is kept
    other["worker_id"] = W2
    kept = checkpointed(tmp_path, s, WID, other)
    assert s.clean_checkpoints(until=time.monotonic() + 5) == []  # nothing accepted yet
    assert all(p.is_dir() for p in paths)
    files = commit(tmp_path, a, {"r.txt": b"done"})
    assert s.complete(WID, W1, a["lease_id"], files)["accepted"] is True
    entry = s._entry(WID)
    real = service_mod.remove_tree
    held: list[bool] = []

    def spy(root: Path, **kw: Any) -> bool:
        free = entry.lock.acquire(blocking=False)
        if free:
            entry.lock.release()
        held.append(not free)
        return real(root, **kw)

    monkeypatch.setattr(service_mod, "remove_tree", spy)
    assert s.clean_checkpoints(until=time.monotonic() + 5) == []
    assert not any(p.exists() for p in paths) and held and not any(held)
    assert (tmp_path / a["attempt_dir"] / COMMITTED / "r.txt").read_bytes() == b"done"
    assert all(p.is_dir() for p in kept)
    assert it(s, "g1/p0")["has_checkpoint"] is False
    held.clear()
    assert s.clean_checkpoints(until=time.monotonic() + 5) == [] and held == []  # done once


def test_a_fenced_items_checkpoint_waits_for_its_worker_to_be_gone(tmp_path: Path) -> None:
    """Accepted at expiry, the item stays fenced to a worker that may still be writing: its
    checkpoint goes only once that worker is gone (the fence clears)."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    a["worker_id"] = W1
    paths = checkpointed(tmp_path, s, WID, a)
    commit(tmp_path, a, {"r.txt": b"done"})  # ... and the pod is killed: no complete
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])
    assert it(s, "g1/p0")["state"] == "succeeded" and it(s, "g1/p0")["fenced"]
    assert s.clean_checkpoints(until=time.monotonic() + 5) == []
    assert all(p.is_dir() for p in paths)
    s.tick(WID, clock(), [view(W1, gone=True)])  # the fence clears
    assert s.clean_checkpoints(until=time.monotonic() + 5) == []
    assert not any(p.exists() for p in paths)


def test_checkpoint_removal_stops_at_its_budget_and_carries_on(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    a["worker_id"] = W1
    paths = checkpointed(tmp_path, s, WID, a)
    assert s.complete(WID, W1, a["lease_id"], commit(tmp_path, a, {"r": b"1"}))["accepted"]
    assert s.clean_checkpoints(until=time.monotonic() - 1) == []  # no time left: nothing
    assert all(p.is_dir() for p in paths)
    assert s.clean_checkpoints(until=time.monotonic() + 5) == []  # the next tick
    assert not any(p.exists() for p in paths)


def test_a_failed_checkpoint_removal_is_reported_and_retried(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.openshift.workload import service as service_mod

    s, _, _ = started(tmp_path)
    done = []
    for w in (W1, W2):
        x = s.claim(WID, w, wait_s=0)["item"]
        x["worker_id"] = w
        done.append((x, checkpointed(tmp_path, s, WID, x)))
        assert s.complete(WID, w, x["lease_id"], commit(tmp_path, x, {"r": b"1"}))["accepted"]
    (first, bad), (_, good) = done
    real = service_mod.remove_tree

    def flaky(root: Path, **kw: Any) -> bool:
        if root == bad[0]:
            raise PermissionError(13, "Permission denied", str(root))
        return real(root, **kw)

    monkeypatch.setattr(service_mod, "remove_tree", flaky)
    errors = s.clean_checkpoints(until=time.monotonic() + 5)
    assert len(errors) == 1 and errors[0].startswith(f"workload {WID}: {first['key']}: ")
    assert "Permission denied" in errors[0] and "retried next tick" in errors[0]
    assert not any(p.exists() for p in good)  # one failure never stops the others
    monkeypatch.setattr(service_mod, "remove_tree", real)
    assert s.clean_checkpoints(until=time.monotonic() + 5) == []
    assert not any(p.exists() for p in bad)


def test_a_restart_still_removes_an_accepted_items_checkpoint(tmp_path: Path) -> None:
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    a["worker_id"] = W1
    paths = checkpointed(tmp_path, s, WID, a)
    assert s.complete(WID, W1, a["lease_id"], commit(tmp_path, a, {"r": b"1"}))["accepted"]
    s2 = WorkloadService(tmp_path, now=clock)  # restarted before the cleanup ran
    s2.load_all()
    assert s2.clean_checkpoints(until=time.monotonic() + 5) == []
    assert not any(p.exists() for p in paths)


# -- I4: verification is bounded, and done once per result ----------------------------------


def counting_verify(monkeypatch: pytest.MonkeyPatch, *, gate: threading.Event | None = None,
                    tick_s: list[float] | None = None) -> list[str]:
    """Count the volume's verifications (each hashes a result), by attempt directory. ``gate``:
    the first one waits for it. ``tick_s``: a fake monotonic clock each one advances 3 s."""
    from lab.openshift.workload import results as results_mod

    real = results_mod.verify_committed
    calls: list[str] = []

    def verify(adir: Path, digest: str | None, **kw: Any) -> results_mod.Verdict:
        calls.append(adir.as_posix())
        if gate is not None and len(calls) == 1:
            assert gate.wait(10)
        if tick_s is not None:
            tick_s[0] += 3.0
        return real(adir, digest, **kw)

    monkeypatch.setattr(results_mod, "verify_committed", verify)
    return calls


def test_two_completes_of_one_result_hash_it_once(tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """I4: a complete resent while the first is still hashing (its reply was slow) waits for
    that verdict instead of hashing again, and a tick meanwhile skips it."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    files = commit(tmp_path, a, {"r.bin": b"r" * 4096})
    gate = threading.Event()
    calls = counting_verify(monkeypatch, gate=gate)
    answers: list[dict[str, Any]] = []
    threads = [threading.Thread(target=lambda: answers.append(
        s.complete(WID, W1, a["lease_id"], files))) for _ in range(2)]
    threads[0].start()
    deadline = time.monotonic() + 5
    while not calls and time.monotonic() < deadline:
        time.sleep(0.01)
    threads[1].start()
    clock.advance(VERIFY_GRACE_S / 2)
    s.tick(WID, clock(), [view(W1)])  # the result is being verified: the tick leaves it
    assert len(calls) == 1
    gate.set()
    for t in threads:
        t.join(10)
    ok = {"accepted": True, "pending": False, "reason": None}
    assert answers == [ok, ok] and len(calls) == 1
    assert it(s, "g1/p0")["state"] == "succeeded"


def test_a_verdict_is_kept_for_the_tick_after_a_pending_complete(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A final verdict reached by one caller is the verdict for every later one: a late
    complete's refused result is not hashed again when its fence clears."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])  # lost, fenced
    files = commit(tmp_path, a, {"r": b"1"})
    (tmp_path / a["attempt_dir"] / COMMITTED / "r").write_bytes(b"2")  # changed after commit
    calls = counting_verify(monkeypatch)
    r = s.complete(WID, W1, a["lease_id"], files)  # late: refused, pending for the fence
    assert r == {"accepted": False, "pending": True, "reason": None} and len(calls) == 1
    s.tick(WID, clock(), [view(W1, gone=True)])  # the fence clears: checked -- from the cache
    assert len(calls) == 1 and it(s, "g1/p0")["state"] == "queued"


def test_a_big_result_is_pending_at_once_and_accepted_by_a_later_tick(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """I4: complete never hashes a result over VERIFY_INLINE_MAX_BYTES in the HTTP thread (a
    stat walk sums its sizes, nothing is read): it answers pending, the background verifier
    hashes it (P2-R26), and a later tick accepts it."""
    from lab.openshift.workload import service as service_mod

    monkeypatch.setattr(service_mod, "VERIFY_INLINE_MAX_BYTES", 1000)
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    b = s.claim(WID, W2, wait_s=0)["item"]
    big = commit(tmp_path, a, {"x": b"x" * 600, "y": b"y" * 600})
    small = commit(tmp_path, b, {"x": b"x" * 600})
    calls = counting_verify(monkeypatch)
    hashers = gated_hash(monkeypatch)  # the thread of every data-file read
    assert s.complete(WID, W1, a["lease_id"], big) == {"accepted": False, "pending": True,
                                                       "reason": None}
    assert threading.current_thread() not in hashers  # never in complete's (HTTP) thread
    assert s.complete(WID, W2, b["lease_id"], small)["accepted"] is True  # under it: inline
    assert hashers.count(threading.current_thread()) == 1  # small's one file, here
    clock.advance(1)
    # P2-R26: complete handed the big one to the service's background verifier, which hashes
    # it -- never complete's thread nor the tick's; a tick acts on its verdict
    ticks_until(s, clock, [view(W1), view(W2)], lambda: it(s, "g1/p0")["state"] == "succeeded")
    assert len(calls) == 2  # each result verified once
    assert hashers.count(threading.current_thread()) == 1 and len(hashers) == 3
    assert it(s, "g1/p0")["history"][0]["result_sha256"] == result_digest(big)


def test_the_tick_stops_verifying_at_its_budget_oldest_first(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """I4: a tick verifies for at most VERIFY_BUDGET_S (5 s), oldest first -- expiry and
    completion checks alike -- and carries the rest to the next tick."""
    s, clock, _ = started(tmp_path, max_workers=3)
    leases = []
    for w in (W1, W2, W3):  # claimed 10 s apart, each killed after its commit
        x = s.claim(WID, w, wait_s=0)["item"]
        commit(tmp_path, x, {"r": w.encode()})
        leases.append(x)
        clock.advance(10)
    now = [0.0]
    s.monotonic = lambda: now[0]
    calls = counting_verify(monkeypatch, tick_s=now)
    clock.advance(GONE_LONG_AGO)
    d = s.tick(WID, clock(), [view(W1), view(W2), view(W3)])
    assert len(d.expire) == 3 and len(calls) == 2  # 3 s each: the budget ends after two
    assert [it(s, x["key"])["state"] for x in leases] == ["succeeded", "succeeded", "running"]
    s.tick(WID, clock(), [view(W1), view(W2), view(W3)])
    assert len(calls) == 3 and it(s, leases[2]["key"])["state"] == "succeeded"



# -- P2-R26: verification is bounded per controller tick ------------------------------------


def gated_hash(monkeypatch: pytest.MonkeyPatch, gate: threading.Event | None = None,
               tick_thread: threading.Thread | None = None) -> list[threading.Thread]:
    """The thread of every data-file read of a verification (``results._hash``). ``gate``: each
    read waits for it. ``tick_thread``: a read there raises at once -- what P2-R26 forbids for a
    result over VERIFY_INLINE_MAX_BYTES. Install it after the commits (they hash too)."""
    from lab.openshift.workload import results as results_mod

    real = results_mod._hash
    threads: list[threading.Thread] = []

    def hashing(path: Path, **kw: Any) -> tuple[str, int]:
        threads.append(threading.current_thread())
        if tick_thread is not None and threading.current_thread() is tick_thread:
            raise AssertionError(f"{path.name} was hashed on the tick thread")
        if gate is not None:
            assert gate.wait(30)
        return real(path, **kw)

    monkeypatch.setattr(results_mod, "_hash", hashing)
    return threads


def ticks_until(s: WorkloadService, clock: Clock, views: list[WorkerView],
                done: Callable[[], bool], within_s: float = 10.0) -> None:
    """Tick (the clock held) until ``done``: the background verifier's verdict lands, and the
    tick after it acts on it."""
    deadline = time.monotonic() + within_s
    while not done():
        assert time.monotonic() < deadline, "no verdict from the background verifier"
        time.sleep(0.01)
        s.tick(WID, clock(), views)


def test_a_result_over_the_inline_max_is_never_hashed_on_the_tick_thread(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-R26: the tick thread never reads a result over VERIFY_INLINE_MAX_BYTES (a stat walk
    sizes it): the service's one background verifier hashes it, and a later tick acts on the
    verdict -- an expiry's check (its worker died after the commit) and a completion's alike."""
    from lab.openshift.workload import service as service_mod

    monkeypatch.setattr(service_mod, "VERIFY_INLINE_MAX_BYTES", 1000)
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    b = s.claim(WID, W2, wait_s=0)["item"]
    killed = commit(tmp_path, a, {"x": b"x" * 600, "y": b"y" * 600})  # no complete: W1 dies
    big = commit(tmp_path, b, {"x": b"x" * 2000})
    hashers = gated_hash(monkeypatch, tick_thread=threading.current_thread())
    assert s.complete(WID, W2, b["lease_id"], big) == {
        "accepted": False, "pending": True, "reason": None}
    views = [view(W1, gone=True), view(W2)]
    assert s.tick(WID, clock(), views).expire == [a["lease_id"]]
    ticks_until(s, clock, views, lambda: it(s, "g1/p0")["state"] == "succeeded"
                and it(s, "g2/p0")["state"] == "succeeded")
    assert hashers and threading.current_thread() not in hashers
    assert len(hashers) == 3  # each file once, whichever ticks asked meanwhile
    got = it(s, "g1/p0")
    assert got["accepted_attempt"] == 1 and got["fenced"]  # accepted at expiry: fenced
    assert got["history"][0]["result_sha256"] == result_digest(killed)
    assert it(s, "g2/p0")["history"][0]["result_sha256"] == result_digest(big)


def test_a_big_result_being_verified_is_not_failed_at_the_verify_grace(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-R26: VERIFY_GRACE_S counts only "not visible / not matching". A result whose check is
    queued or under way in the background verifier is never failed by it -- it is accepted when
    the check ends."""
    from lab.openshift.workload import service as service_mod

    monkeypatch.setattr(service_mod, "VERIFY_INLINE_MAX_BYTES", 1000)
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    big = commit(tmp_path, a, {"x": b"x" * 2000})
    gate = threading.Event()
    hashers = gated_hash(monkeypatch, gate, tick_thread=threading.current_thread())
    try:
        assert s.complete(WID, W1, a["lease_id"], big)["pending"] is True
        clock.advance(VERIFY_GRACE_S + 1)
        for _ in range(3):  # past the grace, tick after tick: still being verified
            d = s.tick(WID, clock(), [view(W1)])
            assert d.fail_unverified == [a["lease_id"]]
            got = it(s, "g1/p0")
            assert got["state"] == "running", got
            assert got["history"][0]["outcome"] == "completion_claimed"
    finally:
        gate.set()
    ticks_until(s, clock, [view(W1)], lambda: it(s, "g1/p0")["state"] == "succeeded")
    assert it(s, "g1/p0")["accepted_attempt"] == 1
    assert len(hashers) == 1 and kinds(tmp_path).count("attempt_failed") == 0


def test_the_hard_cap_fails_a_result_whose_check_never_finishes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-R26: a result whose check never ends is not pending forever: VERIFY_HARD_CAP_S after
    its complete, the attempt fails with the plain reason. A verdict that lands later changes
    nothing."""
    from lab.openshift.workload import service as service_mod
    from lab.openshift.workload.decide import VERIFY_HARD_CAP_S

    monkeypatch.setattr(service_mod, "VERIFY_INLINE_MAX_BYTES", 1000)
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    big = commit(tmp_path, a, {"x": b"x" * 2000})
    gate = threading.Event()
    gated_hash(monkeypatch, gate, tick_thread=threading.current_thread())
    try:
        assert s.complete(WID, W1, a["lease_id"], big)["pending"] is True
        clock.advance(VERIFY_HARD_CAP_S - 1)
        assert s.tick(WID, clock(), [view(W1)]).verify_overdue == []
        assert it(s, "g1/p0")["state"] == "running"
        clock.advance(2)
        assert s.tick(WID, clock(), [view(W1)]).verify_overdue == [a["lease_id"]]
        got = it(s, "g1/p0")
        assert got["state"] == "queued" and got["history"][0]["outcome"] == "failed"
        assert got["history"][0]["reason"] == (
            f"result not verified within {VERIFY_HARD_CAP_S:g}s: its check never finished")
    finally:
        gate.set()
    for _ in range(20):  # the check ends now: its verdict is for an attempt already failed
        time.sleep(0.02)
        s.tick(WID, clock(), [view(W1)])
    assert kinds(tmp_path).count("accepted") == 0
    assert it(s, "g1/p0")["state"] == "queued"

# -- M4: claims stop when the volume is nearly full ----------------------------------------


def test_a_claim_hands_out_nothing_while_the_volume_is_nearly_full(tmp_path: Path) -> None:
    """M4: below the free space a job needs to start (decide's storage margin), a claim hands
    out no item -- the reason says why -- and the worker keeps polling. A held item is still
    handed back (its reply was lost), and a reading that cannot be had never blocks."""
    from lab.openshift.decide import STORAGE_MARGIN_BYTES

    s, _, _ = started(tmp_path)
    assert s.free_bytes() is None  # no controller: nothing known, nothing refused
    s.free_bytes = lambda: STORAGE_MARGIN_BYTES - 1
    assert s.claim(WID, W1, wait_s=0) == {"item": None, "stop": False,
                                          "reason": "storage_full"}
    s.free_bytes = lambda: STORAGE_MARGIN_BYTES
    a = s.claim(WID, W1, wait_s=0)["item"]
    assert a is not None
    s.free_bytes = lambda: 0
    assert s.claim(WID, W1, wait_s=0)["item"]["lease_id"] == a["lease_id"]  # its own, again
    assert s.claim(WID, W2, wait_s=0)["reason"] == "storage_full"
    s.free_bytes = lambda: None
    assert s.claim(WID, W2, wait_s=0)["item"] is not None


# -- P2-R24: a lease that handed in its result takes no checkpoint and no more work ----------


def test_a_checkpoint_on_a_handed_in_result_is_refused(tmp_path: Path) -> None:
    """P2-R24: once ``complete`` is recorded the item's work is done; a checkpoint then is a
    worker computing on outside the cap (P2-R13 no longer counts its lease) -- a 409, and
    nothing is written. Verifying and accepting the result are unchanged."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    files = {"r": b"1"}
    assert s.complete(WID, W1, a["lease_id"], listing(files))["pending"] is True  # not seen yet
    before = kinds(tmp_path)
    e = err(lambda: s.checkpoint(WID, W1, a["lease_id"]))
    assert e.status == 409 and e.message == "this item's result was already handed in"
    assert kinds(tmp_path) == before and it(s, "g1/p0")["has_checkpoint"] is False
    commit(tmp_path, a, files)
    clock.advance(1)
    s.tick(WID, clock(), [view(W1)])
    assert it(s, "g1/p0")["state"] == "succeeded"


def test_a_heartbeat_on_a_handed_in_result_answers_stop(tmp_path: Path) -> None:
    """P2-R24: a heartbeat on a lease whose result was handed in answers ``stop`` -- and keeps
    nothing alive: the lease is the verification's now, which the tick settles as before."""
    s, clock, _ = started(tmp_path)
    a = s.claim(WID, W1, wait_s=0)["item"]
    assert s.heartbeat(WID, W1, a["lease_id"])["action"] == "continue"
    files = {"r": b"1"}
    assert s.complete(WID, W1, a["lease_id"], listing(files))["pending"] is True
    assert s.heartbeat(WID, W1, a["lease_id"]) == {"action": "stop", "lease_ttl_s": LEASE_TTL_S}
    commit(tmp_path, a, files)
    clock.advance(1)
    s.tick(WID, clock(), [view(W1)])
    assert it(s, "g1/p0")["state"] == "succeeded"
    assert err(lambda: s.heartbeat(WID, W1, a["lease_id"])).status == 409  # closed: as before
