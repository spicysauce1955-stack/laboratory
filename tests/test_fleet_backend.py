"""`lab.backends.fleet.FleetBackend`: a Vast fleet run as an ordinary lab job (status/cancel/
reconcile/spend), and the ownership rule it must never break.

The Vast account is shared with other experiments: other projects' ``lab-break-hashes-…``
rentals and this project's *other* runs are in every fake account here, and every destroy pass
is checked to leave them alone. Vast and R2 are faked (``tests/conftest.py`` refuses real
clients); the loop process is never spawned (``_spawn_loop`` is monkeypatched).
"""

from __future__ import annotations

import os
import subprocess
import sys
import types
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from core_fixtures import make_repo
from fakes.fake_s3 import FakeS3
from fakes.fake_vast import FakeVast
from helpers import make_manifest

import lab.backends.fleet as fleet_backend
import lab.backends.skypilot as sp
import lab.core as core_mod
from lab import pricing
from lab._util import now, process_start_time
from lab.backends.fleet import FleetBackend
from lab.backends.local import LocalBackend
from lab.core import Lab
from lab.fleet.coord import FleetStore
from lab.fleet.model import (
    Attempt,
    FleetMode,
    FleetRuntime,
    FleetSpec,
    FleetState,
    FleetTask,
    TaskRecord,
    TaskState,
)
from lab.fleet.vast import VastFleet, fleet_label
from lab.manifest import current_commit
from lab.models import BackendInfo, CodeRef, JobState, ResourceRequest
from lab.storage import R2Store
from lab.store import JobStore

PROJECT = "laboratory"
RUN = "20261217-120000-abc123"
OTHER_RUN = "20261217-090000-ffffff"
FOREIGN = "lab-break-hashes-20261216-161551-f8f88d-m01"


# ------------------------------------------------------------------------------------ helpers


def _spec(run_id: str = RUN, project: str = PROJECT, n_tasks: int = 2) -> FleetSpec:
    return FleetSpec(
        run_id=run_id,
        project=project,
        command="python x.py",
        tasks=[
            FleetTask(task_id=f"t{i}", overrides=[f"n={i}"], seed=i, cycles=1.0)
            for i in range(n_tasks)
        ],
        budget_usd=5.0,
        mode=FleetMode.fixed,
        accelerators=["RTX_4090"],
        machines=2,
        image="vastai/base-image:cuda-12.8.1-auto",
    )


def _fleet_run(home: Path, *, alive: bool, status: JobState = JobState.running,
               write_spec: bool = True) -> JobStore:
    """A fleet run in ``home`` whose loop is this test process (``alive``) or a dead pid: the
    same pid with a start time that is not its own reads as a different, dead process."""
    store = JobStore(home)
    pid = os.getpid()
    start = process_start_time(pid)
    assert start is not None, "Linux-only: /proc start times"
    m = make_manifest(RUN, "python x.py").model_copy(
        update={
            "backend": BackendInfo(provisioner="fleet"),
            "resources": ResourceRequest(accelerators="RTX_4090", cloud="vast"),
            "status": status,
            "started_at": now() - timedelta(minutes=30),
            "fleet": FleetRuntime(tasks_total=2, loop_pid=pid),
        }
    )
    store.create(m)
    store.write_runtime(
        RUN,
        runner_pid=pid,
        runner_start_time=start if alive else start + 1,
        cluster=sp.cluster_name_for(RUN, project=PROJECT),
    )
    if write_spec:
        (store.job_dir(RUN) / "fleet_spec.json").write_text(_spec().model_dump_json())
    return store


def _account() -> FakeVast:
    """Ours, this project's other run, and another project's live rental."""
    return FakeVast(
        instances=[
            {"id": 9001, "label": fleet_label(RUN, 1, project=PROJECT)},
            {"id": 9002, "label": fleet_label(RUN, 2, project=PROJECT)},
            {"id": 7001, "label": FOREIGN},
            {"id": 7002, "label": fleet_label(OTHER_RUN, 1, project=PROJECT)},
        ]
    )


def _use_vast(monkeypatch: pytest.MonkeyPatch, fake: FakeVast) -> None:
    monkeypatch.setattr(
        fleet_backend, "_vast_fleet",
        lambda: VastFleet(fake, min_interval_s=0.0, sleep=lambda s: None),
    )


def _destroyed(fake: FakeVast) -> list[int]:
    return [kw["id"] for name, kw in fake.calls if name == "destroy_instance"]


def _backend(home: Path) -> FleetBackend:
    return FleetBackend(home=home, repo=home.parent, sleep=lambda s: None)


# ------------------------------------------------------------------------------------ submit


def test_submit_spawns_detached_loop_and_uploads_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path, {"x.py": "print('hi')\n"})
    home = repo / "runs"
    store = JobStore(home)
    m = make_manifest(RUN, "python x.py").model_copy(
        update={
            "backend": BackendInfo(provisioner="fleet"),
            "code": CodeRef(git_commit=current_commit(repo), git_dirty=False),
        }
    )
    store.create(m)
    fake = FakeS3()
    monkeypatch.setattr(
        fleet_backend, "_r2_store", lambda: R2Store("https://r2.fake.test", "bkt", client=fake)
    )
    # Secrets and the worker's test hook must never reach the loop (or anything it starts).
    monkeypatch.setenv("LAB_FLEET_END_CMD", "echo ended")
    monkeypatch.setenv("CONTAINER_API_KEY", "not-for-the-loop")
    monkeypatch.setenv("CONTAINER_ID", "123")
    spawned: list[dict[str, Any]] = []

    def spawn(argv: list[str], *, cwd: Path, env: dict[str, str], log_path: Path) -> int:
        spawned.append({"argv": argv, "cwd": cwd, "env": env, "log_path": log_path})
        return os.getpid()

    monkeypatch.setattr(fleet_backend, "_spawn_loop", spawn)

    spec = _spec(project=repo.name)
    assert FleetBackend(home=home, repo=repo).submit(m, spec) == RUN

    (call,) = spawned
    assert call["argv"] == [sys.executable, "-m", "lab.fleet.loop", RUN]
    assert Path(call["cwd"]) == repo
    assert call["log_path"] == home / RUN / "fleet_loop.log"
    env = call["env"]
    assert "LAB_FLEET_END_CMD" not in env
    assert not [k for k in env if k.startswith("CONTAINER_")]
    assert env["LAB_SESSION_ID"]
    assert env[fleet_backend.HOME_ENV] == str(home)

    fs = FleetStore(R2Store("https://r2.fake.test", "bkt", client=fake), RUN)
    assert fs.bundle_key() in fake.blobs and fake.blobs[fs.bundle_key()][:2] == b"\x1f\x8b"
    worker_src = Path(fleet_backend.__file__).parent.parent / "fleet" / "worker.py"
    assert fake.blobs[fs.worker_key()] == worker_src.read_bytes()
    assert FleetSpec.model_validate_json(fake.blobs[fs.spec_key()]) == spec
    assert FleetSpec.model_validate_json((home / RUN / "fleet_spec.json").read_text()) == spec

    after = store.read_manifest(RUN)
    assert after.fleet is not None and after.fleet.loop_pid == os.getpid()
    assert after.fleet.tasks_total == len(spec.tasks)
    rt = store.read_runtime(RUN)
    assert rt["runner_pid"] == os.getpid()
    assert rt["runner_start_time"] == process_start_time(os.getpid())
    assert rt["cluster"] == sp.cluster_name_for(RUN, project=repo.name)


def test_submit_without_r2_fails_the_run_and_rents_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    home = repo / "runs"
    store = JobStore(home)
    m = make_manifest(RUN, "python x.py").model_copy(
        update={
            "backend": BackendInfo(provisioner="fleet"),
            "code": CodeRef(git_commit=current_commit(repo), git_dirty=False),
        }
    )
    store.create(m)
    monkeypatch.setattr(fleet_backend, "_r2_store", lambda: None)
    monkeypatch.setattr(
        fleet_backend, "_spawn_loop", lambda *a, **k: pytest.fail("spawned without R2")
    )
    with pytest.raises(core_mod.LabError, match="R2"):
        FleetBackend(home=home, repo=repo).submit(m, _spec(project=repo.name))
    after = store.read_manifest(RUN)
    assert after.status is JobState.failed
    # Nothing was ever rented (the loop is the only thing that rents): a confirmed-clean teardown,
    # not an unconfirmed one that `lab wait` would warn about.
    assert after.teardown_status == "succeeded"


def test_plain_submit_is_refused(tmp_path: Path) -> None:
    """Only `lab sweep --embarrassingly-parallel` builds a FleetSpec."""
    store = JobStore(tmp_path / "runs")
    m = make_manifest(RUN, "python x.py").model_copy(
        update={"backend": BackendInfo(provisioner="fleet")}
    )
    store.create(m)
    with pytest.raises(core_mod.LabError, match="embarrassingly-parallel"):
        FleetBackend(home=tmp_path / "runs", repo=tmp_path).submit(m)


# ------------------------------------------------------------------------------------ status


def test_status_finalizes_dead_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    fake = _account()
    _use_vast(monkeypatch, fake)

    assert _backend(home).status(RUN) is JobState.failed

    m = store.read_manifest(RUN)
    assert m.end_reason == "fleet loop died"
    assert m.ended_at is not None
    # Confirmed gone by a readable listing afterwards. ("succeeded" is the manifest's word for
    # "every machine confirmed gone": `lab wait` reads anything else as unknown, exit 6.)
    assert m.teardown_status == "succeeded"
    assert sorted(_destroyed(fake)) == [9001, 9002]
    assert sorted(i["id"] for i in fake.instances) == [7001, 7002]  # never touched


def test_status_leaves_a_live_loop_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=True)
    fake = _account()
    _use_vast(monkeypatch, fake)

    assert _backend(home).status(RUN) is JobState.running
    assert fake.calls == [], "a status poll of a healthy run must not touch Vast"
    assert store.read_manifest(RUN).teardown_status is None


def test_status_dead_loop_unreadable_listing_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    fake = _account()
    fake.raise_on["show_instances_v1"] = RuntimeError("429 Too Many Requests")
    _use_vast(monkeypatch, fake)

    assert _backend(home).status(RUN) is JobState.failed
    m = store.read_manifest(RUN)
    assert m.teardown_status == "unknown"  # never success when nothing could be read
    assert _destroyed(fake) == []


def test_status_dead_loop_refused_destroy_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    fake = _account()
    fake.return_on["destroy_instance"] = {"success": False, "msg": "refused"}
    _use_vast(monkeypatch, fake)

    _backend(home).status(RUN)
    m = store.read_manifest(RUN)
    assert m.teardown_status == "failed"
    assert set(_destroyed(fake)) == {9001, 9002}


def test_status_dead_loop_without_its_spec_never_claims_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The spec names the project the labels were minted under; without it an empty match proves
    nothing, so the verdict is unknown and nothing is destroyed."""
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False, write_spec=False)
    fake = _account()
    _use_vast(monkeypatch, fake)

    _backend(home).status(RUN)
    assert store.read_manifest(RUN).teardown_status == "unknown"
    assert fake.calls == []


# ------------------------------------------------------------------------------------ cancel


def test_cancel_destroys_when_loop_dead(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    fake = _account()
    _use_vast(monkeypatch, fake)

    assert _backend(home).cancel(RUN) is JobState.cancelled

    assert (home / RUN / "fleet_stop").exists()
    m = store.read_manifest(RUN)
    assert m.end_reason == "cancelled by user"
    assert m.teardown_status == "succeeded"
    assert sorted(_destroyed(fake)) == [9001, 9002]
    assert sorted(i["id"] for i in fake.instances) == [7001, 7002]


def test_cancel_with_a_live_loop_leaves_the_stop_to_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=True)
    fake = _account()
    _use_vast(monkeypatch, fake)

    state = FleetBackend(home=home, repo=tmp_path, sleep=lambda s: None, cancel_wait_s=0).cancel(
        RUN
    )
    assert state is JobState.running  # the loop stops every machine on its next tick
    assert (home / RUN / "fleet_stop").exists()
    assert fake.calls == []
    assert store.read_manifest(RUN).teardown_status is None


# ------------------------------------------------------------------------------------ reads


def test_logs_metrics_and_artifacts_read_the_run_dir(tmp_path: Path) -> None:
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=True)
    run_dir = store.job_dir(RUN)
    backend = _backend(home)

    assert backend.tail_logs(RUN) == []
    (run_dir / "fleet_loop.log").write_text("loop starting\n")
    assert backend.tail_logs(RUN) == ["loop starting"]
    (run_dir / "fleet_decisions.jsonl").write_text('{"kind": "rent"}\n{"kind": "assign"}\n')
    assert backend.tail_logs(RUN, tail=1) == ['{"kind": "assign"}']

    assert backend.read_metrics(RUN) == []
    t0 = now()
    state = FleetState(
        spec_digest=_spec().digest(),
        tasks={
            "t0": TaskRecord(
                task_id="t0", state=TaskState.verified,
                attempts=[Attempt(n=1, machine_key="m01", started_at=t0, ended_at=t0,
                                  outcome="ok", cycles=7.0)],
            ),
            "t1": TaskRecord(task_id="t1", state=TaskState.pending),
        },
    )
    (run_dir / "fleet_state.json").write_text(state.model_dump_json())
    points = backend.read_metrics(RUN)
    assert [(p["name"], p["step"], p["value"], p["task_id"]) for p in points] == [
        ("cycles", 0, 7.0, "t0")
    ]
    assert backend.read_metrics(RUN, names=["loss"]) == []

    (run_dir / "tasks" / "t0").mkdir(parents=True)
    (run_dir / "tasks" / "t0" / "results.csv").write_text("seed,x\n0,1\n")
    dest = tmp_path / "elsewhere"
    records = backend.collect_artifacts(RUN, str(dest))
    assert [r.name for r in records] == ["tasks/t0/results.csv"]
    assert (dest / "tasks" / "t0" / "results.csv").read_text() == "seed,x\n0,1\n"
    assert store.read_manifest(RUN).artifacts == records


# ------------------------------------------------------------------------------------ reconcile


def _fake_clouds(monkeypatch: pytest.MonkeyPatch, fake: FakeVast) -> None:
    """The reconcile passes over ``fake`` (Vast); every other provider empty or not set up."""
    monkeypatch.setattr(sp, "list_vast_instances", lambda *a, **k: list(fake.instances))
    monkeypatch.setattr(sp, "_get_vast_client", lambda: fake)
    sky = types.ModuleType("sky")
    sky.get = lambda x: x  # type: ignore[attr-defined]
    sky.status = lambda refresh=None: []  # type: ignore[attr-defined]
    sky.down = lambda c: pytest.fail(f"sky.down({c})")  # type: ignore[attr-defined]
    sky.StatusRefreshMode = types.SimpleNamespace(AUTO="AUTO")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sky", sky)
    monkeypatch.setattr(sp, "list_do_volumes", lambda *a, **k: [])
    not_here = sp.GcpNotConfigured("no ADC")
    monkeypatch.setattr(sp, "list_gcp_instances", lambda *a, **k: (_ for _ in ()).throw(not_here))
    monkeypatch.setattr(sp, "list_gcp_disks", lambda *a, **k: (_ for _ in ()).throw(not_here))


def _labels(items: list[Any]) -> set[str]:
    return {str(i["label"] if isinstance(i, dict) else i) for i in items}


def test_reconcile_protects_running_fleet_machines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / PROJECT
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    monkeypatch.chdir(repo)  # current_project() == PROJECT: the slug our labels carry
    monkeypatch.setattr(core_mod, "local_project", lambda: PROJECT)
    home = repo / "runs"
    store = _fleet_run(home, alive=True)
    fake = _account()
    _fake_clouds(monkeypatch, fake)
    _use_vast(monkeypatch, fake)
    lab = Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home)
    ours = {fleet_label(RUN, 1, project=PROJECT), fleet_label(RUN, 2, project=PROJECT)}
    sibling = fleet_label(OTHER_RUN, 1, project=PROJECT)

    # While the loop runs, neither its machines nor anyone else's are orphans.
    live = lab.reconcile(apply=False)
    assert live["orphans"] == []
    assert live["unsupervised"] == []
    assert any(FOREIGN in o["resource"] for o in live["other_projects"])
    assert any(sibling in u for u in live["unattributed"])
    assert not any(label in u for label in ours for u in live["unattributed"])

    # The loop dies: its machines are now provably this store's orphans (the run is in runs/).
    rt = store.read_runtime(RUN)
    store.write_runtime(RUN, runner_start_time=rt["runner_start_time"] + 1)
    dead = lab.reconcile(apply=False)
    assert _labels(dead["orphans"]) == ours
    assert [u["job_id"] for u in dead["unsupervised"]] == [RUN]
    assert any(FOREIGN in o["resource"] for o in dead["other_projects"])
    assert not _destroyed(fake), "a dry run destroyed something"

    applied = lab.reconcile(apply=True)
    assert sorted(applied["destroyed"]) == [9001, 9002]
    assert sorted(i["id"] for i in fake.instances) == [7001, 7002]  # never ours
    assert set(_destroyed(fake)) <= {9001, 9002}
    # --apply also finalises the dead run through *its own* backend.
    m = store.read_manifest(RUN)
    assert m.status is JobState.failed and m.end_reason == "fleet loop died"
    assert m.teardown_status == "succeeded"


# ------------------------------------------------------------------------------------ spend


def test_realized_spend_uses_fleet_spent() -> None:
    t = now()
    live = make_manifest(RUN, "python x.py").model_copy(
        update={
            "backend": BackendInfo(provisioner="fleet"),
            "status": JobState.running,
            "started_at": t - timedelta(hours=1),
            "fleet": FleetRuntime(spent_usd=3.25, committed_usd=4.0),
        }
    )
    done = make_manifest(OTHER_RUN, "python x.py").model_copy(
        update={
            "backend": BackendInfo(provisioner="fleet"),
            "status": JobState.succeeded,
            "started_at": t - timedelta(hours=3),
            "ended_at": t - timedelta(hours=2),
            "fleet": FleetRuntime(spent_usd=1.5),
        }
    )
    summary = pricing.realized_spend([live, done], at=t)
    assert summary["realized_usd"] == pytest.approx(4.75)
    assert summary["running_usd"] == pytest.approx(3.25)
    assert summary["running_jobs"] == [RUN]
    assert summary["unknown_cost_jobs"] == []  # no CostInfo is not "unknown" for a fleet run
    assert summary["jobs_counted"] == 2
    # A dead fleet loop is not a launch that never happened: it rented machines.
    dead = done.model_copy(update={"status": JobState.failed, "end_reason": "fleet loop died"})
    assert pricing.failed_launch_reason(dead) is None
    assert core_mod.has_paid_teardown(dead)
