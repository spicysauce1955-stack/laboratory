"""`lab.backends.fleet.FleetBackend`: a Vast fleet run as an ordinary lab job (status/cancel/
reconcile/spend), and the ownership rule it must never break.

The Vast account is shared with other experiments: other projects' ``lab-break-hashes-…``
rentals and this project's *other* runs are in every fake account here, and every destroy pass
is checked to leave them alone. Vast and R2 are faked (``tests/conftest.py`` refuses real
clients); the loop process is never spawned (``_spawn_loop`` is monkeypatched).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import types
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from core_fixtures import make_repo
from fakes.fake_s3 import FakeS3
from fakes.fake_vast import FakeVast
from helpers import make_manifest, vast_pace_held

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
    MachinePhase,
    MachineRecord,
    TaskRecord,
    TaskState,
)
from lab.fleet.vast import PaceFile, VastFleet, fleet_label, vast_pace_path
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
        lambda **kw: VastFleet(fake, min_interval_s=0.0, sleep=lambda s: None),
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


def _dead_loop_state(home: Path, machines: list[tuple[str, int | None, float]],
                     wall: float) -> None:
    """The dead loop's last saved ``fleet_state.json``: ``(key, instance id, rented s before
    wall)`` each, all open (the loop died before it ended them)."""
    from datetime import datetime, timezone

    spec = _spec()
    st = FleetState(spec_digest=spec.digest(), machines={
        key: MachineRecord(
            key=key, instance_id=iid, offer_id=100 + i, vast_machine_id=900 + i,
            gpu_name="RTX 4090", offer_dph=0.3, slice_usd=0.5,
            rented_at=datetime.fromtimestamp(wall - age, timezone.utc),
            deadline_at=datetime.fromtimestamp(wall - age + 1800, timezone.utc),
            phase=MachinePhase.requested if iid is None else MachinePhase.running)
        for i, (key, iid, age) in enumerate(machines)
    })
    (home / RUN / "fleet_state.json").write_text(st.model_dump_json())


def test_dead_loop_cleanup_never_confirms_on_an_empty_listing_a_new_rental_may_be_missing_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final review I-B: a loop that died seconds after a create whose outcome is unknown left
    a ``requested`` machine in its state, and the first listing does not show it yet. One empty
    listing finished the run ``succeeded`` -- ``lab wait`` exit 0 while a box bills to its
    dead-man. The loop's own rule now holds here too: an empty listing is no evidence for a
    rental less than ``NEW_RENTAL_GRACE_S`` old, and a create whose outcome is unknown needs a
    second empty listing in a later round (at least the 30 s spacing later)."""
    from lab.fleet.decide import NEW_RENTAL_GRACE_S

    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    fake = FakeVast(instances=[{"id": 7001, "label": FOREIGN}])  # none of this run's listed
    _use_vast(monkeypatch, fake)
    t = [time.time()]
    backend = FleetBackend(home=home, repo=home.parent, sleep=lambda s: None,
                           wall=lambda: t[0])
    _dead_loop_state(home, [("m01", 9001, 1800.0), ("m02", None, 5.0)], t[0])

    assert backend.status(RUN) is JobState.running  # round 1: 5 s old, outcome unknown
    m = store.read_manifest(RUN)
    assert m.teardown_status is None and m.status is JobState.running
    t[0] += 31.0
    assert backend.status(RUN) is JobState.running  # round 2: an empty read, but 36 s old
    t[0] += 31.0
    assert 5.0 + 62.0 >= NEW_RENTAL_GRACE_S
    assert backend.status(RUN) is JobState.failed  # round 3: past its grace, read empty twice
    m = store.read_manifest(RUN)
    assert m.teardown_status == "succeeded" and m.end_reason == "fleet loop died"
    assert _destroyed(fake) == []


def test_dead_loop_cleanup_needs_a_second_empty_listing_for_an_unknown_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final review I-B: an unknown-outcome create past its grace still needs a second empty
    listing, a round later; an unreadable state (it may hold a recent rental) needs a second
    empty listing a grace later; and with no recent rental and no unknown create one empty
    listing confirms, as before."""
    from lab.fleet.decide import NEW_RENTAL_GRACE_S

    for case in ("unknown create", "unreadable state", "settled"):
        home = tmp_path / case.replace(" ", "_") / "runs"
        store = _fleet_run(home, alive=False)
        fake = FakeVast(instances=[])
        _use_vast(monkeypatch, fake)
        t = [time.time()]
        backend = FleetBackend(home=home, repo=home.parent, sleep=lambda s: None,
                               wall=lambda: t[0])
        if case == "unreadable state":
            (home / RUN / "fleet_state.json").write_text("{not json")
        else:
            _dead_loop_state(home, [("m01", 9001, 1800.0)]
                             + ([("m02", None, 600.0)] if case == "unknown create" else []), t[0])
        if case != "settled":
            assert backend.status(RUN) is JobState.running, case
            assert store.read_manifest(RUN).teardown_status is None, case
            t[0] += 31.0
        if case == "unreadable state":
            assert backend.status(RUN) is JobState.running, case  # 31 s: inside a grace
            t[0] += NEW_RENTAL_GRACE_S
        assert backend.status(RUN) is JobState.failed, case
        assert store.read_manifest(RUN).teardown_status == "succeeded", case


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
    """A listing that cannot be read (here a 429) is never success. One round per poll; a round
    that cannot confirm leaves the run to the next poll, and after `finalize_attempts` of them
    the run ends with teardown `unknown` (confirmation left to `lab reconcile`)."""
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    fake = _account()
    fake.raise_on["show_instances_v1"] = RuntimeError("429 Too Many Requests")
    _use_vast(monkeypatch, fake)
    backend = FleetBackend(
        home=home, repo=home.parent, sleep=lambda s: None, finalize_spacing_s=0.0
    )

    assert backend.status(RUN) is JobState.running  # round 1: not confirmed, not final
    assert store.read_manifest(RUN).teardown_status is None
    assert backend.status(RUN) is JobState.running  # round 2
    assert backend.status(RUN) is JobState.failed  # round 3: recorded as unknown
    m = store.read_manifest(RUN)
    assert m.end_reason == "fleet loop died"
    assert m.teardown_status == "unknown"  # never success when nothing could be read
    assert [name for name, _ in fake.calls] == ["show_instances_v1"] * 3  # one listing a round
    assert _destroyed(fake) == []
    assert backend.status(RUN) is JobState.failed
    assert len(fake.calls) == 3  # terminal: no further Vast calls


def test_dead_loop_rounds_are_spaced_however_often_it_is_polled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A watch loop polling every second must not turn into a Vast call every second."""
    home = tmp_path / "runs"
    _fleet_run(home, alive=False)
    fake = _account()
    fake.raise_on["show_instances_v1"] = RuntimeError("429 Too Many Requests")
    _use_vast(monkeypatch, fake)
    backend = _backend(home)  # the default spacing between rounds

    for _ in range(6):
        assert backend.status(RUN) is JobState.running
    assert len(fake.calls) == 1


class _HangingVast(FakeVast):
    """A Vast whose listing hangs until ``release`` is set (each call is recorded first)."""

    def __init__(self, *args: Any, release: threading.Event, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.release = release
        self.entered = threading.Event()

    def _rec(self, name: str, **kw: Any) -> Any:
        result = super()._rec(name, **kw)
        if name == "show_instances_v1" and not self.release.is_set():
            self.entered.set()
            self.release.wait(10)
        return result


def _use_raw_vast(monkeypatch: pytest.MonkeyPatch, fake: FakeVast, bound_s: float) -> None:
    """Exercise the real read-path client construction (BoundedClient) over ``fake``."""
    monkeypatch.setattr(fleet_backend, "_vast_client", lambda: fake)
    monkeypatch.setattr(fleet_backend, "_VAST_CALL_BOUND_S", bound_s)
    monkeypatch.setattr(fleet_backend, "_VAST_MIN_INTERVAL_S", 0.0)


def test_cleanup_rounds_share_one_vast_politeness_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final review minor 12: each cleanup round builds its own Vast client, and each client
    spaced only its own calls -- so ``lab wait a b c`` over three dead loops sent the next
    run's listing right after the last run's re-list. One politeness clock per process now:
    every call any round makes is at least the interval after the one before."""
    interval = 0.25
    times: list[float] = []

    class _Timed(FakeVast):
        def _rec(self, name: str, **kw: Any) -> Any:
            times.append(time.monotonic())
            return super()._rec(name, **kw)

    monkeypatch.setattr(fleet_backend, "_vast_client", lambda: _Timed(instances=[]))
    monkeypatch.setattr(fleet_backend, "_VAST_MIN_INTERVAL_S", interval)
    for i in range(3):  # three dead runs, each finalised by its own round (and client)
        home = tmp_path / f"h{i}" / "runs"
        _fleet_run(home, alive=False)
        assert _backend(home).status(RUN) is JobState.failed
    assert len(times) >= 3, times
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) >= interval - 0.02, gaps


def test_a_second_concurrent_finalize_returns_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two pollers of one dead run: the first holds the run's finalize lock while Vast is slow;
    the second returns the current state at once, with no Vast call of its own."""
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    release = threading.Event()
    fake = _HangingVast(instances=_account().instances, release=release)
    _use_raw_vast(monkeypatch, fake, bound_s=15.0)

    first: list[JobState] = []
    t = threading.Thread(target=lambda: first.append(_backend(home).status(RUN)))
    t.start()
    try:
        assert fake.entered.wait(5), "the first finalize never reached Vast"
        t0 = time.monotonic()
        assert _backend(home).status(RUN) is JobState.running
        assert time.monotonic() - t0 < 1.0
        assert len(fake.calls) == 1  # the first poller's listing only
    finally:
        release.set()
        t.join(15)
    assert first == [JobState.failed]
    m = store.read_manifest(RUN)
    assert m.teardown_status == "succeeded"
    assert sorted(_destroyed(fake)) == [9001, 9002]
    assert sorted(i["id"] for i in fake.instances) == [7001, 7002]


def test_a_hung_vast_call_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    release = threading.Event()
    fake = _HangingVast(instances=_account().instances, release=release)
    _use_raw_vast(monkeypatch, fake, bound_s=0.2)

    try:
        t0 = time.monotonic()
        assert _backend(home).status(RUN) is JobState.running  # left to the next poll
        assert time.monotonic() - t0 < 2.0
    finally:
        release.set()
    progress = store.read_runtime(RUN)["fleet_finalize"]
    assert progress["attempts"] == 1
    assert "TimeoutError" in " ".join(progress["detail"]["errors"])
    assert _destroyed(fake) == []
    assert store.read_manifest(RUN).teardown_status is None


def test_a_slow_vast_round_stops_at_its_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Twenty rentals, each destroy taking 9 s of the round's clock: a round stops sending
    destroys once its budget is spent and leaves the rest to the next poll — never clean early."""
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    ticks = [0.0]

    class SlowVast(FakeVast):
        def destroy_instance(self, **kw: Any) -> dict[str, Any]:
            ticks[0] += 9.0
            return super().destroy_instance(**kw)

    ours = [{"id": 9000 + i, "label": fleet_label(RUN, i, project=PROJECT)} for i in range(1, 21)]
    fake = SlowVast(instances=[*ours, {"id": 7001, "label": FOREIGN}], page_size=50)
    _use_vast(monkeypatch, fake)
    backend = FleetBackend(
        home=home, repo=home.parent, sleep=lambda s: None, clock=lambda: ticks[0],
        finalize_spacing_s=0.0,
    )

    assert backend.status(RUN) is JobState.running
    first_round = len(_destroyed(fake))
    assert 0 < first_round < 20
    assert store.read_manifest(RUN).teardown_status is None
    states = [backend.status(RUN) for _ in range(2)]
    assert states[-1] is JobState.failed
    assert store.read_manifest(RUN).teardown_status == "succeeded"
    assert sorted(_destroyed(fake)) == [i["id"] for i in ours]
    assert [i["id"] for i in fake.instances] == [7001]


@pytest.mark.parametrize(
    "missing",
    [RuntimeError("No API key found"), ImportError("No module named 'vastai_sdk'")],
    ids=["no-key", "no-sdk"],
)
def test_status_never_raises_when_the_vast_client_cannot_be_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: Exception
) -> None:
    """No Vast key or no vastai-sdk: `lab status`/`wait`/MCP status on a dead-loop run must not
    crash (exit 1). Each round is an `unknown` carrying the error; the run ends with teardown
    `unknown` after its rounds — never `succeeded`, since nothing could be looked at."""
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)

    def no_client() -> Any:
        raise missing

    monkeypatch.setattr(sp, "_get_vast_client", no_client)
    backend = FleetBackend(
        home=home, repo=home.parent, sleep=lambda s: None, finalize_spacing_s=0.0
    )

    assert backend.status(RUN) is JobState.running
    errors = store.read_runtime(RUN)["fleet_finalize"]["detail"]["errors"]
    assert "Vast client unavailable" in errors[0] and type(missing).__name__ in errors[0]
    assert backend.status(RUN) is JobState.running
    assert backend.status(RUN) is JobState.failed
    m = store.read_manifest(RUN)
    assert m.teardown_status == "unknown"
    assert "Vast client unavailable" in str(m.teardown_detail)


def test_a_listing_cut_off_by_the_round_deadline_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deadline is checked inside a paginated listing too: one poll stays within its budget,
    and a listing that did not finish is unreadable (`unknown`) — never a complete, empty one."""
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    ticks = [0.0]

    class SlowPages(FakeVast):
        def show_instances_v1(self, params: dict[str, Any]) -> dict[str, Any]:
            ticks[0] += 15.0  # each page "takes" 15 s of the round's clock
            return super().show_instances_v1(params)

    others = [{"id": 5000 + i, "label": f"someone-else-{i}"} for i in range(10)]
    ours = _account().instances[:2]
    fake = SlowPages(instances=[*others, *ours], page_size=1)  # ours on the last pages
    _use_raw_vast(monkeypatch, fake, bound_s=15.0)
    backend = FleetBackend(
        home=home, repo=home.parent, sleep=lambda s: None, clock=lambda: ticks[0],
        finalize_spacing_s=0.0,
    )

    assert backend.status(RUN) is JobState.running  # not final: left to the next round
    pages = [n for n, _ in fake.calls if n == "show_instances_v1"]
    assert len(pages) == 4  # 60 s budget / 15 s a page — the 5th page is never sent
    detail = store.read_runtime(RUN)["fleet_finalize"]["detail"]
    assert detail["listed"] is None and detail["status"] == "unknown"
    assert "deadline" in " ".join(detail["errors"])
    assert _destroyed(fake) == []
    assert store.read_manifest(RUN).teardown_status is None


def test_rounds_leave_a_lagging_listing_time_to_catch_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vast keeps listing a destroyed instance for a while. Polled at `lab wait`'s 10 s, the
    rounds must still put the last confirming re-list >= 60 s after the destroys, so a clean
    teardown whose listing lags 50 s ends `succeeded`, not `unknown` (exit 6, R10)."""
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    wall = [1000.0]
    gone_at: dict[int, float] = {}

    class LaggingVast(FakeVast):
        def destroy_instance(self, **kw: Any) -> dict[str, Any]:
            self._rec("destroy_instance", **kw)
            gone_at.setdefault(kw["id"], wall[0] + 50.0)
            return {"success": True}

        def show_instances_v1(self, params: dict[str, Any]) -> dict[str, Any]:
            self.instances = [
                i for i in self.instances if i["id"] not in gone_at or wall[0] < gone_at[i["id"]]
            ]
            return super().show_instances_v1(params)

    fake = LaggingVast(instances=_account().instances)
    _use_vast(monkeypatch, fake)
    backend = FleetBackend(home=home, repo=home.parent, sleep=lambda s: None, wall=lambda: wall[0])

    assert fleet_backend._FINALIZE_SPACING_S * (fleet_backend._FINALIZE_ATTEMPTS - 1) >= (
        fleet_backend.VAST_LISTING_LAG_S
    )
    states = []
    for _ in range(12):
        states.append(backend.status(RUN))
        if states[-1] is not JobState.running:
            break
        wall[0] += 10.0
    assert states[-1] is JobState.failed
    assert store.read_manifest(RUN).teardown_status == "succeeded"
    assert wall[0] - 1000.0 >= 60.0
    assert sorted(i["id"] for i in fake.instances) == [7001, 7002]


def test_read_path_vast_client_has_no_retries_and_a_short_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http = types.SimpleNamespace(retry=3, timeout=120)
    sdk = types.SimpleNamespace(client=http)
    monkeypatch.setattr(sp, "_get_vast_client", lambda: sdk)
    assert fleet_backend._vast_client() is sdk
    assert http.retry == 1  # one attempt: vastai-sdk's `retry` counts tries, and 0 sends nothing
    assert http.timeout == fleet_backend._VAST_CALL_TIMEOUT_S <= 30


def test_vastai_sdk_still_exposes_the_knobs_we_set() -> None:
    client_mod = pytest.importorskip("vastai.api.client")
    http = client_mod.VastClient(api_key="not-a-key")
    assert http.retry >= 1 and http.timeout is not None  # the names `_vast_client` sets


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


def test_cancel_during_submit_never_spawns_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`lab cancel` landing between manifest creation and the spawn: cancel does not declare the
    run over under a live submit; the submit sees the stop, never starts the loop, and only then
    does the run end cancelled — nothing rented."""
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
    monkeypatch.setattr(
        fleet_backend, "_r2_store",
        lambda: R2Store("https://r2.fake.test", "bkt", client=FakeS3()),
    )
    monkeypatch.setattr(
        fleet_backend, "_spawn_loop", lambda *a, **k: pytest.fail("spawned after a cancel")
    )
    seen: list[JobState] = []
    real_ship = FleetBackend._ship

    def ship_then_cancel(self: FleetBackend, *args: Any) -> None:
        real_ship(self, *args)
        seen.append(FleetBackend(home=home, repo=repo).cancel(RUN))  # from another shell
        seen.append(store.read_manifest(RUN).status)

    monkeypatch.setattr(FleetBackend, "_ship", ship_then_cancel)
    assert FleetBackend(home=home, repo=repo).submit(m, _spec(project=repo.name)) == RUN

    assert seen == [JobState.queued, JobState.queued]
    after = store.read_manifest(RUN)
    assert after.status is JobState.cancelled
    assert after.end_reason is not None and after.end_reason.startswith("cancelled by user")
    assert after.teardown_status == "succeeded"  # the loop never started: nothing was rented
    assert after.fleet is None or after.fleet.loop_pid is None


def test_ctrl_c_before_the_spawn_ends_the_run_failed_and_reraises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final review minor 11: a Ctrl-C while the code is shipped (before any loop exists) left
    the run ``queued`` forever -- ``_ship``'s guard caught ``Exception`` only. It ends the run
    ``failed`` with nothing rented (teardown confirmed: no loop, no rental) and re-raises the
    interrupt, so the shell still sees it."""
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
    monkeypatch.setattr(
        fleet_backend, "_spawn_loop", lambda *a, **k: pytest.fail("spawned after a Ctrl-C")
    )

    def interrupted(self: FleetBackend, *args: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(FleetBackend, "_ship", interrupted)
    with pytest.raises(KeyboardInterrupt):
        FleetBackend(home=home, repo=repo).submit(m, _spec(project=repo.name))
    after = store.read_manifest(RUN)
    assert after.status is JobState.failed
    assert after.end_reason is not None and "interrupted" in after.end_reason
    assert "KeyboardInterrupt" in after.end_reason
    assert after.teardown_status == "succeeded"  # the loop never started: nothing was rented


def test_a_run_with_its_spec_but_no_recorded_loop_is_protected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A submit killed between the spawn and the pid record may have left a loop running
    unrecorded: past the start grace, a poll still never destroys its rentals and reconcile
    protects them (a loop that never started has none, so this costs $0). A user's cancel is
    what ends it — and destroys the run's own rentals, since that is what was asked."""
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)  # started 30 min ago: past the grace
    store.update_manifest(RUN, fleet=FleetRuntime(tasks_total=2))
    store.runtime_path(RUN).write_text(
        json.dumps({"cluster": sp.cluster_name_for(RUN, project=PROJECT)})
    )
    fake = _account()
    _use_vast(monkeypatch, fake)

    assert _backend(home).status(RUN) is JobState.running
    assert fleet_backend.finalize_due(store, store.read_manifest(RUN)) is False  # reconcile too
    assert fake.calls == []
    # ...but never silently: one stderr line naming the remedy (stdout stays JSON-only).
    out, err = capsys.readouterr()
    assert out == ""
    assert len(err.strip().splitlines()) == 1
    assert RUN in err and f"lab cancel {RUN}" in err

    assert _backend(home).cancel(RUN) is JobState.cancelled
    m = store.read_manifest(RUN)
    assert m.teardown_status == "succeeded"
    assert sorted(_destroyed(fake)) == [9001, 9002]
    assert sorted(i["id"] for i in fake.instances) == [7001, 7002]


def test_a_starting_run_is_not_reported_as_unrecorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False)
    store.update_manifest(RUN, started_at=None, created_at=now(), fleet=FleetRuntime())
    store.runtime_path(RUN).write_text("{}")
    _use_vast(monkeypatch, _account())

    assert _backend(home).status(RUN) is JobState.running
    assert fleet_backend.fleet_unrecorded(store, store.read_manifest(RUN)) is False
    assert capsys.readouterr().err == ""


def _submittable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, JobStore, Any]:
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
    monkeypatch.setattr(
        fleet_backend, "_r2_store",
        lambda: R2Store("https://r2.fake.test", "bkt", client=FakeS3()),
    )
    return repo, store, m


def test_submit_records_the_loop_even_if_one_record_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, store, m = _submittable(tmp_path, monkeypatch)
    monkeypatch.setattr(fleet_backend, "_spawn_loop", lambda *a, **k: os.getpid())
    backend = FleetBackend(home=store.home, repo=repo)

    def disk_full(*a: Any, **k: Any) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(backend.store, "write_runtime", disk_full)
    assert backend.submit(m, _spec(project=repo.name)) == RUN  # the loop is running: no raise

    after = store.read_manifest(RUN)
    assert after.fleet is not None and after.fleet.loop_pid == os.getpid()
    assert fleet_backend.fleet_loop_alive(store, after) is True


def test_submit_merges_into_the_loops_first_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop may record its first figures before submit records its pid; submit merges
    `loop_pid`/`tasks_total` into the manifest as read under its lock, never over it."""
    repo, store, m = _submittable(tmp_path, monkeypatch)

    def spawn(argv: list[str], *, cwd: Path, env: dict[str, str], log_path: Path) -> int:
        store.update_manifest(
            RUN, status=JobState.running, fleet=FleetRuntime(spent_usd=0.25, machines_live=1)
        )
        return os.getpid()

    monkeypatch.setattr(fleet_backend, "_spawn_loop", spawn)
    FleetBackend(home=store.home, repo=repo).submit(m, _spec(project=repo.name))

    after = store.read_manifest(RUN)
    assert after.status is JobState.running
    assert after.fleet is not None
    assert (after.fleet.spent_usd, after.fleet.machines_live) == (0.25, 1)
    assert (after.fleet.loop_pid, after.fleet.tasks_total) == (os.getpid(), 2)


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


def test_reconcile_reports_an_unrecorded_fleet_run_and_its_rentals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run with its spec but no recorded loop pid, past the grace: its rentals are protected
    (its loop may be running unrecorded) — but reconcile names the run and the rental ids, and
    says `lab cancel` on stderr. Never destroyed, dry run or `--apply`."""
    repo = tmp_path / PROJECT
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(core_mod, "local_project", lambda: PROJECT)
    home = repo / "runs"
    store = _fleet_run(home, alive=False)  # 30 min old: past the grace
    store.update_manifest(RUN, fleet=FleetRuntime(tasks_total=2))
    store.runtime_path(RUN).write_text(
        json.dumps({"cluster": sp.cluster_name_for(RUN, project=PROJECT)})
    )
    fake = _account()
    _fake_clouds(monkeypatch, fake)
    _use_vast(monkeypatch, fake)
    lab = Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home)

    for apply in (False, True):
        report = lab.reconcile(apply=apply)
        assert report["fleet_unrecorded"] == [
            {
                "job_id": RUN,
                "cluster": sp.cluster_name_for(RUN, project=PROJECT),
                "rentals": [9001, 9002],
            }
        ]
        assert report["orphans"] == [] and report["unsupervised"] == []
        err = capsys.readouterr().err
        assert RUN in err and "9001" in err and f"lab cancel {RUN}" in err
    assert _destroyed(fake) == []
    assert sorted(i["id"] for i in fake.instances) == [7001, 7002, 9001, 9002]
    assert store.read_manifest(RUN).status is JobState.running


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


def test_backend_vast_client_paces_through_the_pace_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task 4 fix round 1 (I1): the backend's read-path Vast client -- the dead-loop cleanup
    rounds of ``lab status``/``lab wait``, and the fleet watcher's -- makes every call inside a
    turn of the machine-wide pace file, as the loop's client does. A round's deadline bounds
    its wait for another process's turn."""
    held: list[tuple[str, bool]] = []

    class _Seen(FakeVast):
        def show_instances_v1(self, params: dict[str, Any]) -> dict[str, Any]:
            held.append(("list", vast_pace_held()))
            return super().show_instances_v1(params)

        def destroy_instance(self, **kw: Any) -> dict[str, Any]:
            held.append(("destroy", vast_pace_held()))
            return {"success": True}

    monkeypatch.setattr(fleet_backend, "_vast_client", lambda: _Seen())
    monkeypatch.setattr(fleet_backend, "_VAST_MIN_INTERVAL_S", 0.0)  # no 2 s waits in a test
    client = fleet_backend._vast_fleet()
    assert isinstance(client.pace, PaceFile) and client.pace.path == vast_pace_path()
    assert client.instances_for_run(RUN, "laboratory") == []
    assert client.destroy(9001) == "confirmed"
    assert held == [("list", True), ("destroy", True)]
    assert float(vast_pace_path().read_text()) <= time.time()  # the last call's end
    now = [100.0]
    bounded = fleet_backend._vast_fleet(deadline=105.0, clock=lambda: now[0])
    assert bounded.pace is not None and bounded.pace.lock_wait_s == pytest.approx(5.0)
    late = fleet_backend._vast_fleet(deadline=90.0, clock=lambda: now[0])
    assert late.pace is not None and late.pace.lock_wait_s == 0.0
