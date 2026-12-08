"""The ProcessKube world end to end: the real controller, HTTP server and workload service in this
process, and real worker subprocesses running ``experiments/example_workload.py`` with the real
SDK (:mod:`lab.workload`). The first run of the fixture against the SDK and the controller."""

from __future__ import annotations

import importlib.util
import json
import signal
import sys
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fakes.workload_world import WorkloadWorld

import lab
from lab.models import CodeRef, JobState
from lab.openshift.client import ControllerClient
from lab.openshift.controller import WORKER_STOPPED
from lab.openshift.gpus import GpuChoice
from lab.openshift.workload.model import AppendRequest, WorkloadSpec, new_workload_id
from lab.openshift.workload.results import attempt_dir

ROOT = Path(__file__).resolve().parent.parent
BUDGET_S = 60.0
MakeWorld = Callable[..., WorkloadWorld]


def _load(name: str, rel: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


oracle = _load("acc_oracle_world", "scripts/acceptance/oracle.py")


@pytest.fixture
def make_world(tmp_path: Path) -> Iterator[MakeWorld]:
    """Started worlds (workers idle out after 2 s; ``env`` adds worker env), each stopped --
    every worker killed and reaped, the constants restored -- however the test ends."""
    made: list[WorkloadWorld] = []

    def make(**env: str) -> WorkloadWorld:
        w = WorkloadWorld(tmp_path / f"lab-data-{len(made)}",
                          worker_env={"LAB_WORKLOAD_IDLE_S": "2", **env})
        made.append(w)
        w.start()
        return w

    try:
        yield make
    finally:
        for w in made:
            w.stop()


def _until(what: str, check: Callable[[], bool], deadline: float, world: WorkloadWorld,
           wid: str) -> None:
    while not check():
        if time.monotonic() > deadline:
            pytest.fail(f"{what} not reached within the {BUDGET_S:g}s budget\n"
                        f"{world.diagnose(wid)}")
        time.sleep(0.1)


def _spec(wid: str, max_workers: int) -> WorkloadSpec:
    return WorkloadSpec(
        workload_id=wid, runs_dir_hash="ab" * 8, command="python example_workload.py",
        gpu=GpuChoice("CPU", (), 0), max_workers=max_workers,
        code=CodeRef(git_commit="a" * 40), lab_version=lab.__version__,
        created_at=datetime.now(UTC))


def _append(cl: ControllerClient, wid: str, rid: str, groups: list[str],
            params: dict[str, dict[str, Any]]) -> dict[str, Any]:
    req = AppendRequest.model_validate({
        "request_id": rid,
        "params": [{"id": pid, "values": v} for pid, v in params.items()],
        "items": [{"group": g, "params": list(params)} for g in groups]})
    return cl.workload_append(wid, req.model_dump(mode="json"), req.digest())


def _create(world: WorkloadWorld, groups: list[str], *, max_workers: int,
            k: int = 1) -> tuple[ControllerClient, str]:
    cl = world.client()
    wid = new_workload_id(datetime.now(UTC))
    cl.workload_upload_bundle(wid, b"the fixture runs from the repo; this is a stand-in")
    assert cl.workload_create(_spec(wid, max_workers=max_workers))["replayed"] is False
    assert _append(cl, wid, "load-1", groups, {"p1": {"k": k}})["replayed"] is False
    return cl, wid


def _value_reader(world: WorkloadWorld, wid: str) -> Callable[[str, dict[str, Any]], int | None]:
    """The value an item's accepted attempt produced (its ``committed/value.json``)."""
    wdir = world.root / "workloads" / wid

    def read_value(key: str, view: dict[str, Any]) -> int | None:
        n = view.get("accepted_attempt")
        if not isinstance(n, int):
            return None
        try:
            got = json.loads((attempt_dir(wdir, key, n) / "committed" / "value.json")
                             .read_text())["value"]
        except (OSError, ValueError, KeyError):
            return None
        return got if isinstance(got, int) else None

    return read_value


def _kinds(world: WorkloadWorld, wid: str) -> list[str]:
    path = world.root / "workloads" / wid / "ledger.jsonl"
    return [json.loads(ln)["kind"] for ln in path.read_text().splitlines() if ln.strip()]


def test_a_small_workload_runs_to_the_end_on_real_workers(make_world: MakeWorld) -> None:
    """max_workers=2, 6 groups x k=1: every item succeeds with the oracle's value, the workers
    exit on their own once idle, and no subprocess outlives the world."""
    began = time.monotonic()
    deadline = began + BUDGET_S
    world = make_world()
    groups = [f"g{i:04d}" for i in range(6)]
    cl, wid = _create(world, groups, max_workers=2)

    _until("caught_up", lambda: cl.workload_status(wid)["progress"] == "caught_up", deadline,
           world, wid)
    st = cl.workload_status(wid)
    assert st["items"]["succeeded"] == 6, st

    # Nothing left to claim: each worker exits on its own after LAB_WORKLOAD_IDLE_S, with 0.
    _until("every worker exited", lambda: not world.kube.live_workers(), deadline, world, wid)
    workers = world.kube.workers()
    assert 1 <= len(workers) <= 2, workers
    for w in workers:
        assert w.returncode == 0, world.diagnose(wid)
        assert "nothing to claim for 2s; this worker exits." in w.log(), w.log()

    # The controller saw each worker job end and finished it (never a dud), and started no more.
    def workers_finished() -> bool:
        recs = [world.store.record(w.job_id) for w in workers]
        return all(r.state == JobState.succeeded and r.active_job is None for r in recs)

    _until("worker jobs finished", workers_finished, deadline, world, wid)
    assert len(world.kube.workers()) == len(workers)

    assert cl.workload_seal(wid)["workload_id"] == wid
    _until("finished", lambda: cl.workload_status(wid)["phase"] == "finished", deadline,
           world, wid)

    # The oracle: every expected key, succeeded, with the value it re-derives on its own.
    expected = {f"{g}/p1": oracle.expected_value(g, 1) for g in groups}
    result = oracle.compare(cl.workload_manifest(wid), expected, _value_reader(world, wid))
    assert result["missing"] == result["unexpected"] == [], result
    assert result["not_succeeded"] == result["wrong_values"] == [], result
    assert result["counts"]["succeeded"] == 6

    audit = oracle.audit_ledger(world.root / "workloads" / wid / "ledger.jsonl")
    assert audit.duplicate_accepts == 0
    assert audit.same_group_overlaps == 0
    assert 1 <= audit.max_leases_out <= 2
    assert sorted(audit.accepted) == sorted(expected)
    assert set(audit.accepted.values()) == {1}  # no fault, no retry: each first attempt wins

    assert world.tick_failures == [] and list(world.tick_errors) == [], world.diagnose()
    assert world.kube.peak_rss_kib() > 0  # the reaped workers' (RUSAGE_CHILDREN)
    assert time.monotonic() - began < BUDGET_S

    world.stop()
    assert world.kube.live_workers() == []
    assert all(w.returncode is not None for w in world.kube.workers())
    assert world.kube.orphans() == []


def test_the_fixtures_faults_fire_once_and_both_items_still_succeed(
        make_world: MakeWorld) -> None:
    """The fixture's two faults through the real SDK, on attempt 1 only: ``die_mid`` (exit 9
    mid-computation) is retried and accepted at attempt 2; ``die_after_commit`` (committed, then
    exit 9 before the ack) is accepted at expiry from attempt 1's committed result -- exactly one
    accepted attempt each, the oracle's values, no group run twice at once."""
    deadline = time.monotonic() + BUDGET_S
    world = make_world()
    cl = world.client()
    wid = new_workload_id(datetime.now(UTC))
    cl.workload_upload_bundle(wid, b"stand-in")
    cl.workload_create(_spec(wid, max_workers=2))
    _append(cl, wid, "faults", ["g0300"], {"p3m": {"k": 3, "fault": "die_mid"}})
    _append(cl, wid, "faults-2", ["g0301"], {"p3c": {"k": 3, "fault": "die_after_commit"}})

    _until("caught_up", lambda: cl.workload_status(wid)["progress"] == "caught_up", deadline,
           world, wid)
    expected = {"g0300/p3m": oracle.expected_value("g0300", 3),
                "g0301/p3c": oracle.expected_value("g0301", 3)}
    result = oracle.compare(cl.workload_manifest(wid), expected, _value_reader(world, wid))
    assert result["counts"]["succeeded"] == 2, (result, world.diagnose(wid))
    assert result["wrong_values"] == [] and result["missing"] == [], result
    audit = oracle.audit_ledger(world.root / "workloads" / wid / "ledger.jsonl")
    assert audit.accepted == {"g0300/p3m": 2, "g0301/p3c": 1}, world.diagnose(wid)
    assert audit.duplicate_accepts == 0 and audit.same_group_overlaps == 0
    died = [w for w in world.kube.workers() if w.returncode == 9]
    assert len(died) == 2, world.diagnose(wid)  # each fault's own process, exit 9
    assert world.tick_failures == [] and list(world.tick_errors) == [], world.diagnose()


def test_a_killed_worker_is_a_lost_pod_and_its_item_runs_again(make_world: MakeWorld) -> None:
    """``kill_worker``: no segment record, the worker job ends ``failed`` (pod lost), the item's
    lease expires and its group stays fenced until that job is gone -- then a new worker's
    second attempt succeeds with the oracle's value."""
    deadline = time.monotonic() + BUDGET_S
    world = make_world(LAB_FIXTURE_ITEM_SLEEP_S="2")
    cl, wid = _create(world, ["g0000"], max_workers=1, k=3)
    _until("a worker holds the item", lambda: cl.workload_status(wid)["items"]["running"] == 1,
           deadline, world, wid)
    [victim] = world.kube.live_workers()

    world.kube.kill_worker(victim.job_id)
    assert victim.returncode == -signal.SIGKILL
    with pytest.raises(KeyError):
        world.kube.kill_worker(victim.job_id)  # nothing alive left to kill

    _until("caught_up", lambda: cl.workload_status(wid)["progress"] == "caught_up", deadline,
           world, wid)
    expected = {"g0000/p1": oracle.expected_value("g0000", 3)}
    result = oracle.compare(cl.workload_manifest(wid), expected, _value_reader(world, wid))
    assert result["counts"]["succeeded"] == 1 and result["wrong_values"] == [], result
    audit = oracle.audit_ledger(world.root / "workloads" / wid / "ledger.jsonl")
    assert audit.accepted == {"g0000/p1": 2} and audit.same_group_overlaps == 0
    kinds = _kinds(world, wid)
    assert kinds.index("lease_expired") < kinds.index("fence_cleared") < kinds.index("accepted")
    assert kinds.count("claimed") == 2

    rec = world.store.record(victim.job_id)
    assert rec.state == JobState.failed and (rec.end_reason or "").startswith("pod lost"), rec
    assert world.store.segments(victim.job_id) == []  # the wrapper died with it: no record
    assert len(world.kube.workers()) == 2
    assert world.tick_failures == [] and list(world.tick_errors) == [], world.diagnose()


def test_a_worker_the_controller_stops_gets_sigterm_and_its_job_goes(
        make_world: MakeWorld) -> None:
    """``delete_job`` of a live worker: SIGTERM, the Job stays listed until the process is gone
    (a foreground delete), the wrapper's record of a stop (``paused``), and the job ends as its
    workload's decision stopped it (a cancel, past CANCEL_RUNNING_AFTER_S)."""
    deadline = time.monotonic() + BUDGET_S
    world = make_world(LAB_FIXTURE_ITEM_SLEEP_S="30")
    cl, wid = _create(world, ["g0000"], max_workers=1)
    _until("a worker holds the item", lambda: cl.workload_status(wid)["items"]["running"] == 1,
           deadline, world, wid)
    [w] = world.kube.live_workers()

    world.workloads.cancel(wid)  # the client has no cancel yet: the service's own
    _until("the worker is stopped", lambda: w.returncode is not None, deadline, world, wid)
    assert w.returncode == -signal.SIGTERM

    def gone() -> bool:
        rec = world.store.record(w.job_id)
        return rec.state in (JobState.cancelled, JobState.succeeded, JobState.failed) and (
            rec.active_job is None)

    _until("its job is gone", gone, deadline, world, wid)
    rec = world.store.record(w.job_id)
    assert rec.end_reason == WORKER_STOPPED, rec
    assert w.name not in world.kube.jobs and w.name in world.kube.deleted
    assert [s["outcome"] for s in world.store.segments(w.job_id)] == ["paused"]
    assert world.tick_failures == [] and list(world.tick_errors) == [], world.diagnose()


def test_stop_reaps_a_worker_that_is_still_running(tmp_path: Path) -> None:
    """A world stopped while a worker is busy kills and reaps it: nothing outlives ``stop()``,
    and the module constants the world scaled are restored."""
    from lab.openshift import controller
    from lab.openshift.workload import decide, service

    def constants() -> tuple[float, ...]:
        # service.LEASE_TTL_S is decide's, imported by name: the copy a claim reports
        return (decide.LEASE_TTL_S, decide.RESTART_GRACE_S, getattr(service, "LEASE_TTL_S"),
                service.HEARTBEAT_S, service.CLAIM_WAIT_MAX_S, controller.RECORD_GRACE_S)

    before = constants()
    assert before == (300.0, 300.0, 300.0, 20.0, 30.0, 120.0)  # P2-R21: a 300 s lease
    w = WorkloadWorld(tmp_path / "lab-data", worker_env={"LAB_FIXTURE_ITEM_SLEEP_S": "30"})
    try:
        assert constants() == (7.5, 7.5, 7.5, 0.5, 0.75, 3.0)
        w.start()
        cl, wid = _create(w, ["g0000"], max_workers=1)
        deadline = time.monotonic() + BUDGET_S
        _until("a worker holds the item",
               lambda: cl.workload_status(wid)["items"]["running"] == 1, deadline, w, wid)
        assert len(w.kube.live_workers()) == 1
    finally:
        w.stop()
    assert w.kube.live_workers() == []
    assert all(p.returncode is not None for p in w.kube.workers())
    assert w.kube.orphans() == []
    assert constants() == before
