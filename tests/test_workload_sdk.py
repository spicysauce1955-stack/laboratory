"""``lab.workload``, the worker SDK, against a real controller HTTP server on an ephemeral port.

The SDK's env points at the server and ``LAB_DATA`` at the service's root, exactly as a worker
pod sees them. The service's clock is fake (leases expire only when a test ticks it), and its
heartbeat period is shortened so the SDK's heartbeat thread is exercised in milliseconds.
"""

from __future__ import annotations

import ast
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from test_openshift_server import NOW, TOKEN, sched
from test_workload_model import WID, spec
from test_workload_service_running import GONE_LONG_AGO, THREE, W1, W2, W3, Clock, append, it, view

import lab.workload as wl
from lab.openshift.server import make_server
from lab.openshift.state import VolumeStore
from lab.openshift.workload import results, routes
from lab.openshift.workload import service as service_mod
from lab.openshift.workload.service import WorkloadError, WorkloadService

SDK = Path(wl.__file__)
ENDED = "the worker ended the item without complete() or release()"


@dataclass
class Rig:
    svc: WorkloadService
    clock: Clock
    root: Path
    srv: ThreadingHTTPServer
    thread: threading.Thread
    stopped: list[bool] = field(default_factory=list)

    def stop(self) -> None:
        if not self.stopped:
            self.stopped.append(True)
            self.srv.shutdown()
            self.srv.server_close()
            self.thread.join(5)

    def adir(self, key: str, n: int) -> Path:
        return results.attempt_dir(self.root / "workloads" / WID, key, n)

    def item_dir(self, key: str) -> Path:
        return self.root / "workloads" / WID / "items" / results.item_dir_name(key)


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    monkeypatch.setattr(service_mod, "HEARTBEAT_S", 0.05)  # the claim tells the SDK this
    clock = Clock()
    svc = WorkloadService(tmp_path, now=clock)
    svc.put_bundle(WID, [b"b"])
    svc.create(spec())
    svc.register_worker(WID, W1)
    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=sched, port=0,
                      host="127.0.0.1", last_tick_reader=lambda: NOW, now=lambda: NOW,
                      workloads=svc)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                              daemon=True)
    thread.start()
    monkeypatch.setenv("LAB_CONTROLLER_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("LAB_WORKLOAD_ID", WID)
    monkeypatch.setenv("LAB_WORKER_ID", W1)
    monkeypatch.setenv("LAB_WORKER_TOKEN_FILE", str(tmp_path / "workloads" / WID / "worker.token"))
    monkeypatch.setenv("LAB_DATA", str(tmp_path))
    monkeypatch.delenv("LAB_STOP_FILE", raising=False)
    monkeypatch.delenv("LAB_WORKLOAD_IDLE_S", raising=False)
    r = Rig(svc, clock, tmp_path, srv, thread)
    try:
        yield r
    finally:
        r.stop()


@pytest.fixture(autouse=True)
def exits(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """``os._exit`` recorded instead of taken, in every test: a stray self-fence must never end
    pytest."""
    codes: list[int] = []
    monkeypatch.setattr(os, "_exit", codes.append)
    return codes


def wait_for(pred: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def digest(rig: Rig, key: str, n: int) -> str:
    """The sha256 of attempt ``n``'s committed ``result.json``: what the ledger keeps."""
    import hashlib

    return hashlib.sha256((rig.adir(key, n) / "committed" / "result.json").read_bytes()
                          ).hexdigest()


def do_item(item: wl.Item) -> None:
    (item.output_dir / "r.txt").write_text(str(item.params["k"]))
    item.complete()


ALL_SIX = sorted(f"{g}/p{i}" for g in ("g1", "g2", "g3") for i in range(2))


# -- the brief's tests -----------------------------------------------------------------------


def test_loop_processes_items_and_results_are_accepted(rig: Rig, exits: list[int]) -> None:
    append(rig.svc, THREE)
    seen: list[wl.Item] = []
    for item in wl.items(idle_exit_s=0.5):
        with item:
            seen.append(item)
            (item.output_dir / "r.txt").write_text(str(item.params["k"]))
            item.complete()
    assert sorted(i.key for i in seen) == ALL_SIX
    first = seen[0]
    assert (first.key, first.group, first.param_id, first.params, first.attempt) == (
        "g1/p0", "g1", "p0", {"k": "p0"}, 1)
    assert first.group_dir == rig.root / "workloads" / WID / "groups" / results.group_dir_name(
        "g1")
    assert first.group_dir.is_dir() and first.has_checkpoint is False
    assert first.output_dir == rig.adir("g1/p0", 1) / "staging"
    assert first.checkpoint_path == rig.item_dir("g1/p0") / "checkpoint"
    for key in ALL_SIX:
        got = it(rig.svc, key)
        assert got["state"] == "succeeded" and got["accepted_attempt"] == 1, key
        listing = json.loads((rig.adir(key, 1) / "committed" / "result.json").read_text())
        assert list(listing["files"]) == ["r.txt"]
        assert (rig.adir(key, 1) / "committed" / "r.txt").read_text() == key.split("/")[1]
    assert exits == []
    assert all(not i._heartbeat_alive() for i in seen)


def test_exception_in_body_fails_item_and_loop_continues(rig: Rig, exits: list[int],
                                                         capsys: pytest.CaptureFixture[str]
                                                         ) -> None:
    append(rig.svc, THREE)
    for item in wl.items(idle_exit_s=0.5):
        with item:
            if item.key == "g2/p0" and item.attempt == 1:
                raise ValueError("no convergence for g2/p0")
            do_item(item)
    bad = it(rig.svc, "g2/p0")
    assert bad["history"][0]["outcome"] == "failed"
    assert bad["history"][0]["reason"] == "ValueError: no convergence for g2/p0"
    assert bad["state"] == "succeeded" and bad["accepted_attempt"] == 2  # the loop went on
    for key in ALL_SIX:
        if key != "g2/p0":
            assert it(rig.svc, key)["accepted_attempt"] == 1, key
    err = capsys.readouterr().err
    assert "item g2/p0 (attempt 1) failed: ValueError: no convergence for g2/p0" in err
    assert "Traceback" in err  # the researcher sees where it was raised
    assert exits == []


def test_stop_answer_ends_loop_and_release_keeps_checkpoint(rig: Rig, exits: list[int]) -> None:
    append(rig.svc, THREE)
    keys: list[str] = []
    t0 = time.monotonic()
    for item in wl.items(idle_exit_s=10):
        with item:
            keys.append(item.key)
            assert not item.stop_requested()
            rig.svc.pause(WID)
            assert wait_for(item.stop_requested)  # the heartbeat's answer, not a stop file
            (item.checkpoint_dir / "state.json").write_text('{"step": 7}')
            item.save_checkpoint()
            item.release()
    assert time.monotonic() - t0 < 5  # ended by the claim's stop answer, not by idling
    assert keys == ["g1/p0"]
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "queued" and got["has_checkpoint"] is True
    assert got["history"][0]["outcome"] == "released"
    ck = rig.item_dir("g1/p0") / "checkpoint"
    assert json.loads((ck / "state.json").read_text()) == {"step": 7}
    assert sorted(p.name for p in ck.parent.iterdir()) == ["attempts", "checkpoint"]

    rig.svc.resume(WID)  # the next worker resumes the item from its checkpoint
    resumed: list[str] = []
    for item in wl.items(idle_exit_s=0.5):
        with item:
            if item.key == "g1/p0":
                assert item.has_checkpoint and item.attempt == 2
                resumed.append((item.checkpoint_path / "state.json").read_text())
            do_item(item)
    assert resumed == ['{"step": 7}']
    assert it(rig.svc, "g1/p0")["state"] == "succeeded"
    assert exits == []


def test_commit_then_die_is_accepted(rig: Rig, exits: list[int]) -> None:
    append(rig.svc, {"g1": 2})
    gen = wl.items(idle_exit_s=10)
    item = next(gen)
    (item.output_dir / "r.txt").write_text("done")
    sums = item.commit()
    item._stop_heartbeat()  # the worker dies here: no ack, no more heartbeats
    assert not item._heartbeat_alive()
    rig.clock.advance(GONE_LONG_AGO)
    rig.svc.tick(WID, rig.clock(), [view(W1)])
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 1
    assert got["history"][0]["result_sha256"] == digest(rig, "g1/p0", 1) and got["fenced"]
    assert sums == {"r.txt": results.parse_listing(
        (rig.adir("g1/p0", 1) / "committed" / "result.json").read_bytes())["r.txt"]["sha256"]}
    # Resumed after all, the generator acknowledges the committed result (already accepted:
    # harmless), and the next claim says this worker's lease was lost (P2-R10): it stops.
    assert next(gen, None) is None
    got = it(rig.svc, "g1/p0")
    assert got["accepted_attempt"] == 1 and len(got["history"]) == 1
    assert it(rig.svc, "g1/p1")["state"] == "queued"
    assert exits == []


def test_self_fence_exits_after_ttl_without_heartbeat(rig: Rig, exits: list[int],
                                                      monkeypatch: pytest.MonkeyPatch,
                                                      capsys: pytest.CaptureFixture[str]
                                                      ) -> None:
    monkeypatch.setattr(service_mod, "LEASE_TTL_S", 1.0)  # the claim tells the SDK this
    append(rig.svc, {"g1": 1})
    elapsed: list[float] = []
    with pytest.raises(wl.WorkloadUnavailable, match="cannot reach the workload controller"):
        for item in wl.items(idle_exit_s=10):
            with item:
                assert wait_for(lambda: item._heartbeats_ok() >= 1)
                t0 = time.monotonic()
                rig.stop()  # cut off: no call reaches the controller from here on
                assert wait_for(lambda: bool(exits), 5)
                elapsed.append(time.monotonic() - t0)
                assert wait_for(lambda: not item._heartbeat_alive(), 2)
    assert exits == [wl.SELF_FENCE_EXIT_CODE] == [70]
    assert 0.5 < elapsed[0] < 2.0
    fence = [ln for ln in capsys.readouterr().err.splitlines() if "self-fence" in ln]
    assert len(fence) == 1 and "g1/p0" in fence[0] and "1s" in fence[0]


def test_sdk_imports_only_stdlib_and_experiment() -> None:
    tree = ast.parse(SDK.read_text())
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative imports"
            assert node.module is not None
            mods.add(node.module)
    assert mods, "parsed no imports at all"
    bad = {m for m in mods if m.split(".")[0] not in sys.stdlib_module_names
           and m not in ("lab.experiment", "__future__")}
    assert bad == set()


def test_the_sdks_lease_before_a_claim_is_the_controllers() -> None:
    """P2-R21: before a claim names the lease, the SDK retries for the controller's own lease
    (it cannot import the controller's modules, so the number is pinned here instead)."""
    from lab.openshift.workload import decide

    assert wl.DEFAULT_LEASE_TTL_S == decide.LEASE_TTL_S == service_mod.LEASE_TTL_S == 300.0


def _stage(adir: Path) -> None:
    s = adir / "staging"
    (s / "sub" / "deeper").mkdir(parents=True)
    (s / "a.csv").write_text("x,y\n1,2\n")
    (s / "sub" / "b.bin").write_bytes(bytes(range(256)) * 9)
    (s / "sub" / "deeper" / "empty").write_bytes(b"")


def test_commit_layout_matches_results_module(tmp_path: Path) -> None:
    ref, sdk = tmp_path / "ref", tmp_path / "sdk"
    _stage(ref)
    _stage(sdk)
    want = results.commit_staging(ref)
    got = wl._commit_staging(sdk)
    assert got == want and set(got) == {"a.csv", "sub/b.bin", "sub/deeper/empty"}
    raw = (sdk / "committed" / "result.json").read_bytes()
    assert raw == (ref / "committed" / "result.json").read_bytes()
    # P2-R20: the digest the controller derives from a complete is of these exact bytes
    assert wl._render_result_json(got) == results.render_result_json(got) == raw
    assert wl._read_listing(sdk / "committed") == results.parse_listing(raw) == got
    assert results.verify_committed(sdk, results.result_digest(got)).ok
    assert not (sdk / "staging").exists()
    # the refusals match too
    for fn in (results.commit_staging, wl._commit_staging):
        with pytest.raises(FileExistsError):
            fn(sdk if fn is wl._commit_staging else ref)
    for name, make in [("link", lambda s: (s / "l").symlink_to(s / "a.csv")),
                       ("json", lambda s: (s / "result.json").write_text("{}"))]:
        for fn in (results.commit_staging, wl._commit_staging):
            adir = tmp_path / f"{name}-{fn.__module__}"
            _stage(adir)
            make(adir / "staging")
            with pytest.raises(ValueError):
                fn(adir)
            assert not (adir / "committed").exists()


def test_commit_through_an_item_verifies(rig: Rig, exits: list[int]) -> None:
    append(rig.svc, {"g1": 1})
    for item in wl.items(idle_exit_s=0.5):
        with item:
            (item.output_dir / "deep" / "er").mkdir(parents=True)
            (item.output_dir / "deep" / "er" / "x.npy").write_bytes(b"\x93NUMPY" * 100)
            (item.output_dir / "r.txt").write_text("1")
            sums = item.commit()
            assert item.commit() == sums  # idempotent: the same commit, not a second one
            assert set(sums) == {"deep/er/x.npy", "r.txt"}
            assert results.verify_committed(rig.adir(item.key, 1), digest(rig, item.key, 1)).ok
            with pytest.raises(ValueError, match="not the checksums commit"):
                item.ack(sums | {"r.txt": "0" * 64})  # refused before anything is sent
            item.ack(sums)
    assert it(rig.svc, "g1/p0")["state"] == "succeeded"
    assert exits == []


# -- the rulings and the edges ---------------------------------------------------------------


def test_a_refused_heartbeat_turns_stop_on_at_once(rig: Rig, exits: list[int],
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    """P2-R5: a heartbeat answered 4xx is not retried and stop_requested() turns true."""
    append(rig.svc, {"g1": 1})
    for item in wl.items(idle_exit_s=0.5):
        with item:
            if item.attempt == 1:
                rig.svc.fail(WID, W1, item._lease_id, "closed by the test")  # lease gone
                assert wait_for(item.stop_requested, 2)
                with pytest.raises(wl.WorkloadUnavailable, match="lease is not yours") as ei:
                    item.release()
                assert ei.value.status == 409
                with pytest.raises(RuntimeError, match="ended without the controller's answer"):
                    item.fail("an item is ended once")
            else:
                do_item(item)
    got = it(rig.svc, "g1/p0")
    assert got["history"][0]["reason"] == "closed by the test"
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 2
    assert "heartbeat for item g1/p0 was refused" in capsys.readouterr().err
    assert exits == []


def test_a_5xx_is_retried_and_a_4xx_is_raised(rig: Rig, monkeypatch: pytest.MonkeyPatch,
                                              exits: list[int]) -> None:
    append(rig.svc, {"g1": 1})
    real, calls = rig.svc.claim, []

    def flaky(wid: str, worker_id: str, *, wait_s: float = 30.0) -> dict[str, Any]:
        calls.append(wait_s)
        if len(calls) == 1:
            raise WorkloadError(503, "the workload's ledger could not be written: disk full")
        return real(wid, worker_id, wait_s=wait_s)

    monkeypatch.setattr(rig.svc, "claim", flaky)
    gen = wl.items(idle_exit_s=5)
    item = next(gen)
    assert item.key == "g1/p0" and len(calls) == 2
    with item:
        do_item(item)
    gen.close()

    token = Path(os.environ["LAB_WORKER_TOKEN_FILE"])
    bad = rig.root / "bad.token"
    bad.write_text("0" * 64)
    monkeypatch.setenv("LAB_WORKER_TOKEN_FILE", str(bad))
    t0 = time.monotonic()
    with pytest.raises(wl.WorkloadUnavailable, match="not a worker token of workload") as ei:
        next(wl.items(idle_exit_s=5))
    assert ei.value.status == 403 and time.monotonic() - t0 < 2  # not retried
    assert token.read_text() not in str(ei.value)
    assert exits == []


def test_a_broken_workload_is_not_waited_out(rig: Rig) -> None:
    rig.svc._mark_broken(WID, "ledger.jsonl line 2 is unreadable")
    t0 = time.monotonic()
    with pytest.raises(wl.WorkloadUnavailable, match="line 2 is unreadable") as ei:
        next(wl.items(idle_exit_s=5))
    assert ei.value.status == 503 and time.monotonic() - t0 < 2


def test_unreachable_controller_is_retried_for_a_lease_period(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wl, "DEFAULT_LEASE_TTL_S", 1.2)
    rig.stop()
    t0 = time.monotonic()
    with pytest.raises(wl.WorkloadUnavailable, match="cannot reach the workload controller") as ei:
        next(wl.items(idle_exit_s=10))
    assert 1.0 < time.monotonic() - t0 < 3 and ei.value.status is None
    assert "1.2s" in str(ei.value)


def test_stop_file_is_seen_by_the_item_and_ends_the_loop(rig: Rig, tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    stop = tmp_path / ".stop-s1"
    monkeypatch.setenv("LAB_STOP_FILE", str(stop))
    append(rig.svc, {"g1": 1, "g2": 1})
    keys: list[str] = []
    t0 = time.monotonic()
    for item in wl.items(idle_exit_s=10):
        with item:
            keys.append(item.key)
            assert not item.stop_requested()
            stop.touch()  # the window is closing
            assert item.stop_requested()
            item.release()
    assert keys == ["g1/p0"] and time.monotonic() - t0 < 3
    assert it(rig.svc, "g1/p0")["state"] == "queued"
    assert list(wl.items(idle_exit_s=10)) == []  # the stop file stands: no claim at all
    assert it(rig.svc, "g2/p0")["state"] == "queued"


def test_worker_limit_and_empty_answers_count_toward_idle(rig: Rig) -> None:
    """P2-R2: at the worker limit the claim answers no item; the SDK keeps claiming and that
    time counts toward the idle exit."""
    append(rig.svc, THREE)
    for w in (W2, W3):  # spec max_workers=2: two other workers hold the limit
        rig.svc.register_worker(WID, w)
        assert rig.svc.claim(WID, w, wait_s=0)["item"] is not None
    t0 = time.monotonic()
    assert list(wl.items(idle_exit_s=0.6)) == []
    assert 0.5 < time.monotonic() - t0 < 3


def test_idle_period_from_the_env(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    assert wl.IDLE_EXIT_S == 300.0
    monkeypatch.setenv("LAB_WORKLOAD_IDLE_S", "0.4")
    t0 = time.monotonic()
    assert list(wl.items()) == []
    assert time.monotonic() - t0 < 3


@pytest.mark.parametrize("with_block", [True, False])
def test_an_unresolved_item_is_failed(rig: Rig, with_block: bool) -> None:
    append(rig.svc, {"g1": 1})
    n = 0
    for item in wl.items(idle_exit_s=0.5):
        n += 1
        if with_block:
            with item:
                pass
    got = it(rig.svc, "g1/p0")
    assert n == 3 and got["state"] == "failed"  # max_attempts 3, each one ended unresolved
    assert [h["reason"] for h in got["history"]] == [ENDED] * 3


def test_leaving_the_loop_with_an_unresolved_item_fails_it(rig: Rig) -> None:
    append(rig.svc, {"g1": 1})
    gen = wl.items(idle_exit_s=5)
    item = next(gen)
    gen.close()  # a break, or an exception outside `with item:`
    got = it(rig.svc, "g1/p0")
    assert got["history"][0]["outcome"] == "failed"
    assert "left the items() loop" in got["history"][0]["reason"]
    assert not item._heartbeat_alive()


def test_a_committed_item_is_acknowledged_never_failed(rig: Rig) -> None:
    """A completed result is never lost: an exception after commit() acknowledges it."""
    append(rig.svc, {"g1": 1})
    for item in wl.items(idle_exit_s=0.5):
        with item:
            (item.output_dir / "r.txt").write_text("1")
            item.commit()
            for end in (item.fail, item.release):
                with pytest.raises(RuntimeError, match="its result is already committed"):
                    end("too late")
            raise RuntimeError("plotting failed after the commit")
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 1
    with pytest.raises(RuntimeError, match="was already completed; fail"):  # M4: not "ack()"
        item.fail("too late")


def test_a_rejected_result_resolves_the_item_and_is_reported(
        rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    append(rig.svc, {"g1": 1})
    for item in wl.items(idle_exit_s=0.5):
        with item:
            (item.output_dir / "r.txt").write_text("1")
            sums = item.commit()
            if item.attempt == 1:  # changed after the commit: the controller refuses it
                (rig.adir(item.key, 1) / "committed" / "r.txt").write_text("2")
            item.ack(sums)  # no raise into the body either way
    got = it(rig.svc, "g1/p0")
    assert got["history"][0]["outcome"] == "failed"
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 2
    err = capsys.readouterr().err
    assert "result of item g1/p0 (attempt 1) was not accepted" in err
    assert "does not hash" in err


def test_a_pending_answer_is_an_acknowledgement(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not yet visible to the controller: it re-checks within the grace. The SDK neither
    retries nor fails the item."""
    monkeypatch.setattr(service_mod.results, "verify_committed",
                        lambda adir, digest, **kw: results.Verdict(False, False,
                                                                   "not visible yet"))
    append(rig.svc, {"g1": 1})
    for item in wl.items(idle_exit_s=0.5):
        with item:
            do_item(item)
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "running" and got["history"][0]["outcome"] == "completion_claimed"
    assert len(got["history"]) == 1


def test_an_interrupt_fails_the_item_and_is_not_swallowed(rig: Rig) -> None:
    append(rig.svc, {"g1": 1})
    with pytest.raises(KeyboardInterrupt):
        for item in wl.items(idle_exit_s=5):
            with item:
                raise KeyboardInterrupt
    assert it(rig.svc, "g1/p0")["history"][0]["reason"].startswith("KeyboardInterrupt")


def test_outside_a_worker_job_the_error_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LAB_CONTROLLER_URL", "LAB_WORKLOAD_ID", "LAB_WORKER_ID",
                 "LAB_WORKER_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(wl.WorkloadUnavailable, match="LAB_CONTROLLER_URL is not set"):
        next(wl.items())


def test_save_checkpoint_keeps_the_previous_until_the_rename(rig: Rig) -> None:
    append(rig.svc, {"g1": 1})
    gen = wl.items(idle_exit_s=5)
    item = next(gen)
    (item.checkpoint_dir / "v").write_text("1")
    item.save_checkpoint()
    (item.checkpoint_dir / "v").write_text("2")
    item.save_checkpoint()
    assert (item.checkpoint_path / "v").read_text() == "2" and item.has_checkpoint
    # a save that died between its two renames: the previous one is put back at the next claim
    ck = item.checkpoint_path
    os.rename(ck, ck.with_name("checkpoint.prev"))
    (ck.with_name("checkpoint.staging")).mkdir()
    (ck.with_name("checkpoint.staging") / "v").write_text("half")
    item.release()
    again = next(gen)
    assert again.key == "g1/p0" and again.has_checkpoint
    assert (again.checkpoint_path / "v").read_text() == "2"
    assert sorted(p.name for p in ck.parent.iterdir()) == ["attempts", "checkpoint"]
    with again:
        do_item(again)
    gen.close()


# -- fix round 1 -----------------------------------------------------------------------------


def test_the_mirrored_controller_values_match() -> None:
    assert wl.RESULT_FILES_MAX == service_mod.RESULT_FILES_MAX
    assert wl.MAX_WORKER_BYTES == routes.MAX_WORKER_BYTES
    assert wl._LEASE_MISMATCH == service_mod.LEASE_MISMATCH


def test_a_refused_complete_leaves_the_lease_to_expire_and_the_result_is_accepted(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Important 1: a complete refused with the lease still open (here the controller's file
    limit is lower than the SDK's mirror) must not hand the same attempt back for a rerun and
    then fail it. The loop ends; the lease expires. P2-R20: the limit holds at expiry too, so
    the committed result is refused there with the plain reason -- never accepted."""
    monkeypatch.setattr(service_mod, "RESULT_FILES_MAX", 1)
    append(rig.svc, {"g1": 2})
    runs: list[str] = []
    t0 = time.monotonic()
    for item in wl.items(idle_exit_s=10):
        with item:
            runs.append(item.key)
            (item.output_dir / "a.txt").write_text("a")
            (item.output_dir / "b.txt").write_text("b")
            item.complete()
    assert runs == ["g1/p0"] and time.monotonic() - t0 < 5  # one computation, no idling
    assert not item._heartbeat_alive()
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "running" and got["history"][0]["outcome"] is None  # open, unfailed
    err = capsys.readouterr().err
    assert "item g1/p0 (attempt 1) could not be ended" in err
    assert "a result holds at most 1 files" in err and "claims nothing more" in err
    rig.clock.advance(GONE_LONG_AGO)
    rig.svc.tick(WID, rig.clock(), [view(W1)])
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "queued" and got["accepted_attempt"] is None
    assert [h["outcome"] for h in got["history"]] == ["lost"]
    assert "a result holds at most 1 files; this one lists 2" in got["history"][0]["reason"]


def test_a_handed_back_committed_attempt_is_acknowledged_not_rerun(
        rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    """Important 1 (b): a claim that hands back this worker's open lease whose attempt is
    already committed is acknowledged from its result.json, never run again or failed."""
    append(rig.svc, {"g1": 1})
    a = rig.svc.claim(WID, W1, wait_s=0)["item"]  # this worker's earlier, unacknowledged try
    (rig.root / a["attempt_dir"] / "staging" / "r.txt").write_text("done")
    sums = results.commit_staging(rig.root / a["attempt_dir"])
    assert list(wl.items(idle_exit_s=0.5)) == []
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "succeeded" and got["accepted_attempt"] == 1
    assert len(got["history"]) == 1
    assert got["history"][0]["result_sha256"] == results.result_digest(sums)
    assert not (rig.adir("g1/p0", 1) / "staging").exists()  # never recreated for a rerun
    assert "came back from the controller already committed" in capsys.readouterr().err


def test_a_handed_back_unreadable_commit_is_left_to_the_controller(
        rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    append(rig.svc, {"g1": 1})
    a = rig.svc.claim(WID, W1, wait_s=0)["item"]
    adir = rig.root / a["attempt_dir"]
    (adir / "staging" / "result.json").write_text("not json")
    os.rename(adir / "staging", adir / "committed")
    t0 = time.monotonic()
    assert list(wl.items(idle_exit_s=10)) == []
    assert time.monotonic() - t0 < 3
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "running" and got["history"][0]["outcome"] is None  # not failed
    err = capsys.readouterr().err
    assert "result.json cannot be read" in err and "claims nothing more" in err


@pytest.mark.parametrize("limit", ["files", "bytes"])
def test_commit_refuses_a_result_the_controller_would_refuse(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, limit: str) -> None:
    """Ruling P2-R18: the controller's limits are checked before anything is committed, so
    `with item:` fails the attempt with the limit named and nothing completed is lost."""
    if limit == "files":
        monkeypatch.setattr(wl, "RESULT_FILES_MAX", 2)
        want = "this result has 3 files; a workload result holds at most 2"
    else:
        monkeypatch.setattr(wl, "MAX_WORKER_BYTES", 300)
        want = "the controller takes at most 300"
    append(rig.svc, {"g1": 1})
    for item in wl.items(idle_exit_s=0.5):
        with item:
            for n in range(3):
                (item.output_dir / f"{'x' * 40}-{n}.txt").write_text(str(n))
            item.complete()
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "failed"
    assert all(want in h["reason"] for h in got["history"]), got["history"]
    for n in (1, 2, 3):
        adir = rig.adir("g1/p0", n)
        assert not (adir / "committed").exists() and not (adir / "staging" / "result.json").exists()


def test_the_size_check_measures_the_body_complete_sends(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    sizes: list[int] = []
    real = wl._body

    def body(worker_id: str, fields: dict[str, Any]) -> bytes:
        out = real(worker_id, fields)
        if "files" in fields:
            sizes.append(len(out))
        return out

    monkeypatch.setattr(wl, "_body", body)
    append(rig.svc, {"g1": 1})
    for item in wl.items(idle_exit_s=0.5):
        with item:
            for name in ("a.csv", "sub/b.bin", "ünï.txt"):
                (item.output_dir / name).parent.mkdir(exist_ok=True)
                (item.output_dir / name).write_text(name)
            item.complete()
    assert len(sizes) == 2 and sizes[0] == sizes[1]  # the estimate, then the real request
    assert it(rig.svc, "g1/p0")["state"] == "succeeded"


def test_the_body_error_is_logged_before_the_item_is_ended(
        rig: Rig, exits: list[int], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """M2: ending the item may wait on the controller until the self-fence ends the process;
    the researcher's own error must already be in the log by then."""
    monkeypatch.setattr(service_mod, "LEASE_TTL_S", 1.0)
    append(rig.svc, {"g1": 1})
    with pytest.raises(wl.WorkloadUnavailable):
        for item in wl.items(idle_exit_s=10):
            with item:
                rig.stop()
                raise ValueError("the researcher's own error")
    assert exits == [70]
    err = capsys.readouterr().err
    assert (err.index("ValueError: the researcher's own error") < err.index("Traceback")
            < err.index("self-fence"))


def test_leaving_the_loop_logs_first_and_is_not_cut_off_by_the_fence(
        rig: Rig, exits: list[int], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """M2, the close path: the generator cannot see the exception on its way out, so it says
    so first and stops the heartbeat before ending the item -- the self-fence must not end
    the process before Python prints that exception."""
    monkeypatch.setattr(service_mod, "LEASE_TTL_S", 1.0)
    append(rig.svc, {"g1": 1})
    gen = wl.items(idle_exit_s=10)
    item = next(gen)
    rig.stop()
    gen.close()
    assert exits == []
    assert not item._heartbeat_alive()
    err = capsys.readouterr().err
    assert err.index("the items() loop was left while item g1/p0") < err.index(
        "could not end item g1/p0")


def test_a_heartbeat_refused_while_the_item_ends_is_not_reported(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """M3: a heartbeat in flight answered 409 because release() just closed the lease (its
    answer not yet back) is the ending, not news: no "refused" line, no stop."""
    append(rig.svc, {"g1": 1})
    real_release, real_heartbeat = rig.svc.release, rig.svc.heartbeat
    armed, closed, refused = threading.Event(), threading.Event(), threading.Event()

    def release(*a: Any, **kw: Any) -> dict[str, Any]:
        out = real_release(*a, **kw)
        closed.set()
        assert refused.wait(5)  # the heartbeat's 409 goes out before this answer does
        time.sleep(0.2)
        return out

    def heartbeat(*a: Any, **kw: Any) -> dict[str, Any]:
        if armed.is_set() and not refused.is_set():
            closed.wait(5)
            try:
                return real_heartbeat(*a, **kw)
            except WorkloadError:
                refused.set()
                raise
        return real_heartbeat(*a, **kw)

    monkeypatch.setattr(rig.svc, "release", release)
    monkeypatch.setattr(rig.svc, "heartbeat", heartbeat)
    for item in wl.items(idle_exit_s=0.5):
        with item:
            if item.attempt == 1:
                armed.set()
                item.release()
                assert not item._stop.is_set()
            else:
                do_item(item)
    assert refused.is_set()
    assert "was refused" not in capsys.readouterr().err
    got = it(rig.svc, "g1/p0")
    assert got["history"][0]["outcome"] == "released" and got["state"] == "succeeded"


@pytest.mark.parametrize("via_env", [False, True])
def test_an_idle_period_of_zero_still_claims(rig: Rig, monkeypatch: pytest.MonkeyPatch,
                                             via_env: bool) -> None:
    """M5: 0 means "take what is claimable now, then exit", never "claim nothing"."""
    append(rig.svc, {"g1": 1, "g2": 1})
    if via_env:
        monkeypatch.setenv("LAB_WORKLOAD_IDLE_S", "0")
    keys: list[str] = []
    t0 = time.monotonic()
    for item in wl.items() if via_env else wl.items(idle_exit_s=0):
        with item:
            keys.append(item.key)
            do_item(item)
    assert keys == ["g1/p0", "g2/p0"] and time.monotonic() - t0 < 3


# -- the final fix wave: SDK minors (group 9) ------------------------------------------------


def test_an_unanswered_end_call_ends_the_loop(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """M1: not only a refused end call -- one that went unanswered too leaves the lease open,
    so claiming again could hand this worker the same attempt back, to run over its dirty
    staging/. The loop claims nothing more; the lease expires and the controller decides."""
    monkeypatch.setattr(service_mod, "LEASE_TTL_S", 1.0)  # an end call is retried this long
    append(rig.svc, {"g1": 1, "g2": 1})
    real_once = wl._Channel.once

    def once(self: Any, verb: str, fields: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        if verb == "fail":
            raise wl._Transient("its answer was lost")
        return real_once(self, verb, fields, timeout=timeout)

    monkeypatch.setattr(wl._Channel, "once", once)
    runs: list[str] = []
    with pytest.raises(wl.WorkloadUnavailable, match="cannot reach the workload controller"):
        for item in wl.items(idle_exit_s=10):
            if runs:  # claimed again: here, the same open attempt handed back, staging/ dirty
                runs.append(f"{item.key} again, over {sorted(os.listdir(item.output_dir))}")
                break
            with item:
                runs.append(item.key)
                (item.output_dir / "half.txt").write_text("half")
                raise RuntimeError("boom")
    assert runs == ["g1/p0"]
    err = capsys.readouterr().err
    assert "item g1/p0 (attempt 1) could not be ended" in err and "claims nothing more" in err
    assert "cannot reach the workload controller" in err
    got = it(rig.svc, "g1/p0")
    assert got["state"] == "running" and got["history"][0]["outcome"] is None


def test_a_recorded_checkpoint_not_visible_yet_is_waited_for(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """M2: the claim says the item has a checkpoint; on a lagging volume it may show a moment
    later. The SDK looks for it a while (60 s) before starting from the beginning."""
    monkeypatch.setattr(wl, "CHECKPOINT_POLL_S", 0.05)
    append(rig.svc, {"g1": 1})
    gen = wl.items(idle_exit_s=5)
    item = next(gen)
    (item.checkpoint_dir / "v").write_text("1")
    item.save_checkpoint()
    hidden = item.checkpoint_path.with_name("elsewhere")
    os.rename(item.checkpoint_path, hidden)  # the volume does not show it yet
    item.release()
    threading.Timer(0.4, lambda: os.rename(hidden, item.checkpoint_path)).start()
    again = next(gen)
    assert again.key == "g1/p0" and again.has_checkpoint
    assert (again.checkpoint_path / "v").read_text() == "1"
    assert "is not there" not in capsys.readouterr().err
    with again:
        do_item(again)
    gen.close()


def test_a_recorded_checkpoint_that_never_shows_is_said_once(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(wl, "CHECKPOINT_WAIT_S", 0.3)
    monkeypatch.setattr(wl, "CHECKPOINT_POLL_S", 0.05)
    append(rig.svc, {"g1": 1})
    gen = wl.items(idle_exit_s=5)
    item = next(gen)
    (item.checkpoint_dir / "v").write_text("1")
    item.save_checkpoint()
    os.rename(item.checkpoint_path, item.checkpoint_path.with_name("gone"))
    item.release()
    capsys.readouterr()
    t0 = time.monotonic()
    again = next(gen)
    assert time.monotonic() - t0 >= 0.3 and not again.has_checkpoint
    lines = [ln for ln in capsys.readouterr().err.splitlines() if "is not there" in ln]
    assert len(lines) == 1 and "the item starts from the beginning" in lines[0]
    with again:
        do_item(again)
    gen.close()


def test_leaving_the_loop_ends_the_item_by_the_fence_not_a_lease_later(
        rig: Rig, exits: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    """Self-fence overshoot: leaving items() stops the heartbeat first, so the fence no longer
    bounds the process; the end call's retry is capped at the lease's end -- the last renewal
    plus the lease period -- not a whole lease period from now."""
    monkeypatch.setattr(service_mod, "LEASE_TTL_S", 1.0)
    append(rig.svc, {"g1": 1})
    gen = wl.items(idle_exit_s=10)
    item = next(gen)
    rig.stop()  # no heartbeat gets through from here
    time.sleep(0.6)
    t0 = time.monotonic()
    gen.close()
    assert time.monotonic() - t0 < 0.8  # about 0.4 s left of the lease, not 1 s more
    assert exits == [] and not item._heartbeat_alive()


def test_a_heartbeat_during_a_slow_complete_is_not_reported_as_a_stop(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """P2-R24 answers a heartbeat on a handed-in result with stop. The SDK's heartbeat runs on
    until the complete's answer is back, so one that lands while the result is verified is
    the ending, not news: no "asks this worker to stop" line."""
    real = results.verify_committed
    landed = threading.Event()

    def slow(adir: Path, digest: str | None, **kw: Any) -> results.Verdict:
        landed.wait(2)  # a heartbeat is answered while this verifies (asserted below)
        return real(adir, digest, **kw)

    real_heartbeat = rig.svc.heartbeat

    def heartbeat(*a: Any, **kw: Any) -> dict[str, Any]:
        out = real_heartbeat(*a, **kw)
        if out["action"] == "stop":
            landed.set()
        return out

    monkeypatch.setattr(results, "verify_committed", slow)
    monkeypatch.setattr(rig.svc, "heartbeat", heartbeat)
    append(rig.svc, {"g1": 1})
    for item in wl.items(idle_exit_s=0.5):
        with item:
            do_item(item)
    assert landed.is_set() and it(rig.svc, "g1/p0")["state"] == "succeeded"
    assert "asks this worker to stop" not in capsys.readouterr().err
