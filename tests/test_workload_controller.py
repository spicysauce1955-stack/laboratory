"""The controller runs workloads: it starts, stops and finishes the worker jobs of every loaded
workload (Plan 2 Task 4), against the in-memory cluster (``tests/fakes/fake_kube.py``), a real
``VolumeStore`` and a real ``WorkloadService`` on one temporary volume.

The service's clock is the tick's: every :meth:`Rig.tick` sets it first, as ``run_forever``'s
``now`` and the service's default clock are the same wall clock in the pod.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fakes.fake_kube import FakeKube
from fakes.ocp_world import SETTINGS, World, make_spec, make_world, record_segment
from test_openshift_controller import QUOTA, QUOTA_SUMMARY, OrderedStore
from test_workload_model import WID, spec
from test_workload_service_running import (
    WID_B,
    append,
    commit,
    counting_verify,
    listing,
)

from lab.models import JobState
from lab.openshift import admin
from lab.openshift.controller import Controller, TickSummary
from lab.openshift.objects import OcpJobSpec, segment_job, segment_job_name
from lab.openshift.server import make_server
from lab.openshift.state import JobExists, VolumeStore
from lab.openshift.workload.decide import (
    CANCEL_RUNNING_AFTER_S,
    LEASE_TTL_S,
    VERIFY_GRACE_S,
    WorkerView,
    WorkloadDecision,
)
from lab.openshift.workload.results import result_digest
from lab.openshift.workload.service import WorkloadError, WorkloadService

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
#: Always open (the merged interval runs to the lookahead edge); CPU workers count no GPUs.
ALWAYS = {"tz": "UTC", "windows": "00:00-24:00", "gpu_caps": "CPU=0", "grace_s": "600"}
#: 20:00-08:00 with a 600 s grace: stops at 07:50, and a first slice needs 1200 s before 08:00.
NIGHT = {"tz": "UTC", "windows": "20:00-08:00", "gpu_caps": "CPU=0", "grace_s": "600"}
#: Inside the night window, before close - grace, but too short a slice for any start.
SHORT = datetime(2026, 12, 8, 7, 45, tzinfo=UTC)
STOP_AT = datetime(2026, 12, 8, 7, 50, tzinfo=UTC)
#: Early in the night window: a full slice ahead.
NIGHT_OPEN = datetime(2026, 12, 7, 21, 0, tzinfo=UTC)
WORKER_ENV = ("LAB_WORKLOAD_ID", "LAB_WORKER_ID", "LAB_CONTROLLER_URL", "LAB_WORKER_TOKEN_FILE")
#: Seconds from the claim (at T0) past a silent lease's TTL and a lost pod's record grace.
PAST_TTL = LEASE_TTL_S + 80


class Clock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t


@dataclass
class Rig:
    w: World
    svc: WorkloadService
    clock: Clock

    @property
    def root(self) -> Path:
        return self.w.store.root

    def tick(self, at: datetime) -> TickSummary:
        self.clock.t = at
        return self.w.tick(at)

    def workers(self) -> list[str]:
        return [j for j in self.w.store.job_ids() if self.w.store.spec(j).workload_id == WID]

    def item(self, key: str) -> dict[str, Any]:
        return next(i for i in self.svc.items(WID, limit=5000)["items"] if i["key"] == key)

    def created_for(self, jid: str) -> list[dict[str, Any]]:
        return [m for m in self.w.kube.created
                if m["metadata"]["labels"].get("lab-job-id") == jid]


def rig(tmp_path: Path, *, windows: dict[str, str] = ALWAYS,
        groups: dict[str, int] | None = None, store: VolumeStore | None = None,
        **spec_kw: Any) -> Rig:
    kube = FakeKube(configmaps={"lab-schedule": dict(windows), "lab-cancel": {}})
    clock = Clock(T0)
    root = tmp_path / "lab-data"
    svc = WorkloadService(root, now=clock, started_at=T0)
    w = make_world(tmp_path, kube, store=store, workloads=svc)
    svc.window = w.c.workload_window
    svc.workers_reader = w.c.workload_workers
    svc.free_bytes = w.c.workload_free_bytes
    svc.put_bundle(WID, [b"workload code"])
    assert svc.create(spec(**spec_kw))[0] == 201
    append(svc, {"g1": 1, "g2": 1} if groups is None else groups)
    return Rig(w, svc, clock)


def env_of(manifest: dict[str, Any]) -> dict[str, str]:
    c = manifest["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e.get("value") for e in c["env"]}


def seg(jid: str, n: int = 1) -> str:
    return segment_job_name(jid, n, None)  # the workload has no project


def item_of(svc: WorkloadService, key: str) -> dict[str, Any]:
    return next(i for i in svc.items(WID, limit=5000)["items"] if i["key"] == key)


class FlakyStore(VolumeStore):
    """A volume whose first ``fails[job_id]`` reads of a job's ``spec.json`` fail (EIO)."""

    def __init__(self, root: Path, fails: dict[str, int]) -> None:
        super().__init__(root)
        self.fails = dict(fails)

    def spec(self, job_id: str) -> OcpJobSpec:
        if self.fails.get(job_id, 0) > 0:
            self.fails[job_id] -= 1
            raise OSError(errno.EIO, "Input/output error")
        return super().spec(job_id)


@dataclass
class Restarted:
    """A new controller process on the same volume and cluster, wired as
    ``admin.build_controller`` wires one; ``views`` is what every workload tick was given."""

    c: Controller
    svc: WorkloadService
    clock: Clock
    views: list[list[WorkerView]]

    def tick(self, at: datetime) -> TickSummary:
        self.clock.t = at
        return self.c.tick(at)


def restart(r: Rig, tmp_path: Path, at: datetime, fails: dict[str, int]) -> Restarted:
    clock = Clock(at)
    svc = WorkloadService(r.root, now=clock)
    svc.load_all()
    c = make_world(tmp_path, r.w.kube, store=FlakyStore(r.root, fails), workloads=svc).c
    svc.window, svc.workers_reader = c.workload_window, c.workload_workers
    svc.free_bytes = c.workload_free_bytes
    views: list[list[WorkerView]] = []
    real = svc.tick

    def spy(wid: str, now: datetime, workers: list[WorkerView],
            **kw: Any) -> WorkloadDecision:
        views.append(list(workers))
        return real(wid, now, workers, **kw)

    svc.tick = spy  # type: ignore[method-assign]
    c.rebuild_workers()
    svc.begin_serving()
    return Restarted(c, svc, clock, views)


# ------------------------------------------------------------------------------ the brief's tests


def test_tick_starts_workers_up_to_limit_and_free_groups(tmp_path: Path) -> None:
    r = rig(tmp_path, max_workers=3)  # 3 allowed, but items in only 2 groups: 2 workers
    s = r.tick(T0)
    workers = r.workers()
    assert len(workers) == 2 and sorted(s.started) == sorted(workers) and s.errors == []
    wbundle = r.root / "workloads" / WID / "code.tar.gz"
    for jid in workers:
        sp = r.w.store.spec(jid)
        assert sp.workload_id == WID and sp.timeout_s is None
        assert sp.submitted_at == T0 and sp.expires_at == T0 + timedelta(days=7)
        assert sp.env == {
            "LAB_WORKLOAD_ID": WID, "LAB_WORKER_ID": jid,
            "LAB_CONTROLLER_URL": "http://lab-controller.ns1.svc:8080",
            "LAB_WORKER_TOKEN_FILE": f"/lab-data/workloads/{WID}/worker.token",
            "LAB_SEED": "0", "LAB_RUN_ID": jid}
        bundle = r.w.store.job_dir(jid) / "code.tar.gz"
        assert bundle.read_bytes() == b"workload code"
        assert os.stat(bundle).st_ino == os.stat(wbundle).st_ino  # hard-linked, not copied
        r.svc.check_worker(WID, r.svc.worker_token(WID), jid)  # registered: its calls are served
    assert {m["metadata"]["labels"]["lab-job-id"] for m in r.w.kube.created} == set(workers)
    token = r.svc.worker_token(WID)
    for m in r.w.kube.created:
        jid = m["metadata"]["labels"]["lab-job-id"]
        assert m["metadata"]["labels"]["lab-workload"] == WID
        env = env_of(m)
        assert {n: env[n] for n in WORKER_ENV} == {
            "LAB_WORKLOAD_ID": WID, "LAB_WORKER_ID": jid,
            "LAB_CONTROLLER_URL": "http://lab-controller.ns1.svc:8080",
            "LAB_WORKER_TOKEN_FILE": f"/lab-data/workloads/{WID}/worker.token"}
        dumped = json.dumps(m)
        # no admin token, by value or by reference; not even the worker token's value
        assert "lab-controller-token" not in dumped and "LAB_OCP_TOKEN" not in dumped
        assert token not in dumped
    # the file the env names holds this workload's worker token
    assert (r.root / "workloads" / WID / "worker.token").read_text() == token
    # the target is met: the next tick starts nothing more
    s = r.tick(T0 + timedelta(seconds=30))
    assert sorted(r.workers()) == sorted(workers) and s.started == [] and s.errors == []


def test_paused_workload_cancels_queued_workers(tmp_path: Path) -> None:
    r = rig(tmp_path, windows=NIGHT)
    s = r.tick(SHORT)
    workers = r.workers()
    assert len(workers) == 2 and s.started == [] and r.w.kube.created == []
    for jid in workers:  # created, not started: the slice left is too short
        rec = r.w.store.record(jid)
        assert rec.state == JobState.queued and rec.paused_reason == "waiting_for_window"
    r.svc.pause(WID)
    s = r.tick(SHORT + timedelta(minutes=1))
    for jid in workers:
        rec = r.w.store.record(jid)
        assert rec.state == JobState.cancelled, rec
        assert rec.end_reason == "worker stopped by its workload"
    assert sorted(s.finished) == sorted(workers) and r.w.kube.created == []
    # nothing new while paused, and the cancelled workers' calls are no longer served
    r.tick(SHORT + timedelta(minutes=2))
    assert sorted(r.workers()) == sorted(workers)
    for jid in workers:
        with pytest.raises(WorkloadError) as e:
            r.svc.check_worker(WID, r.svc.worker_token(WID), jid)
        assert e.value.status == 403


def test_worker_segment_end_finishes_worker(tmp_path: Path) -> None:
    r = rig(tmp_path, groups={"g1": 2}, max_workers=1)
    r.tick(T0)
    [w1] = r.workers()
    r.w.kube.set_phase(seg(w1), "running")
    record_segment(r.w.store, w1, 1, "paused", started=T0, entry_started=T0,
                   ended=T0 + timedelta(seconds=20))
    r.w.kube.set_phase(seg(w1), "failed")
    s = r.tick(T0 + timedelta(seconds=30))
    rec = r.w.store.record(w1)
    assert rec.state == JobState.succeeded and rec.end_reason == "worker ended (window closed)"
    assert rec.active_job is None and w1 in s.finished and s.started == []
    # the workload gets a fresh worker (its items remain); the ended one is never restarted
    s = r.tick(T0 + timedelta(seconds=60))
    [w2] = set(r.workers()) - {w1}
    assert s.started == [w2]
    assert r.w.store.record(w1).segments == 1 and len(r.created_for(w1)) == 1
    with pytest.raises(WorkloadError) as e:
        r.svc.check_worker(WID, r.svc.worker_token(WID), w1)
    assert e.value.status == 403
    r.tick(T0 + timedelta(seconds=90))
    assert r.w.store.record(w1).state == JobState.succeeded and len(r.created_for(w1)) == 1


def test_lost_worker_lease_expires_and_group_freed_after_release(tmp_path: Path) -> None:
    r = rig(tmp_path, groups={"g1": 1}, max_workers=1)
    r.tick(T0)
    [w1] = r.workers()
    name = seg(w1)
    r.w.kube.set_phase(name, "running")
    got = r.svc.claim(WID, w1, wait_s=0)["item"]
    assert got["key"] == "g1/p0" and got["attempt"] == 1
    # the pod vanishes: the Job is failed, no record; and its delete gets no answer for a while
    r.w.kube.set_phase(name, "failed")
    r.w.kube.fail_delete(name, 503)
    r.tick(T0 + timedelta(seconds=60))
    assert r.item("g1/p0")["state"] == "running"  # a lease is not expired in 60 s
    r.tick(T0 + timedelta(seconds=PAST_TTL))  # past the lease TTL and the record's grace
    it = r.item("g1/p0")
    assert it["state"] == "queued" and it["fenced"] and it["history"][0]["outcome"] == "lost"
    rec = r.w.store.record(w1)
    assert rec.state == JobState.failed and rec.end_reason == "pod lost: failed"
    assert rec.active_job == name  # its delete got no answer: not released, so not gone
    r.tick(T0 + timedelta(seconds=PAST_TTL + 30))
    assert r.workers() == [w1] and r.item("g1/p0")["fenced"]  # held while its pods may live
    del r.w.kube.delete_errors[name]
    r.tick(T0 + timedelta(seconds=PAST_TTL + 60))  # the release is confirmed: the worker job is gone
    assert r.w.store.record(w1).active_job is None and r.workers() == [w1]
    r.tick(T0 + timedelta(seconds=PAST_TTL + 90))  # the pass sees it gone ...
    assert r.item("g1/p0")["fenced"]  # ... P2-R25: the fence holds the verify grace from the loss
    r.tick(T0 + timedelta(seconds=PAST_TTL + VERIFY_GRACE_S))  # then the fence clears
    assert not r.item("g1/p0")["fenced"]
    s = r.tick(T0 + timedelta(seconds=PAST_TTL + VERIFY_GRACE_S + 30))
    [w2] = set(r.workers()) - {w1}
    assert s.started == [w2]
    again = r.svc.claim(WID, w2, wait_s=0)["item"]
    assert again["key"] == "g1/p0" and again["attempt"] == 2


def _serve(store: VolumeStore) -> Any:
    srv = make_server(store, token="tok-123", schedule_reader=lambda: None, port=0,
                      host="127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _put(base: str, path: str, data: bytes) -> tuple[int, bytes]:
    req = urllib.request.Request(base + path, data=data, method="PUT",
                                 headers={"X-Lab-Token": "tok-123"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_laptop_spec_with_workload_id_is_refused(tmp_path: Path) -> None:
    store = VolumeStore(tmp_path)
    srv = _serve(store)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    jid = "20261207-120000-0a1b2c"
    try:
        assert _put(base, f"/v1/jobs/{jid}/bundle", b"bundle")[0] == 204
        worker = make_spec(jid).model_copy(update={"workload_id": WID})
        status, body = _put(base, f"/v1/jobs/{jid}/spec", worker.model_dump_json().encode())
        assert status == 400 and "workload" in json.loads(body)["error"]
        # the worker env without a workload id is refused too (the model's own rule)
        raw = json.loads(make_spec(jid).model_dump_json())
        raw["env"] = {"LAB_CONTROLLER_URL": "http://elsewhere:8080"}
        status, body = _put(base, f"/v1/jobs/{jid}/spec", json.dumps(raw).encode())
        assert status == 400 and "LAB_CONTROLLER_URL" in json.loads(body)["error"]
        assert store.job_ids() == []  # nothing was accepted
        assert _put(base, f"/v1/jobs/{jid}/spec", make_spec(jid).model_dump_json().encode()
                    )[0] == 201  # an ordinary spec still is
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------------------ the wiring


def test_worker_bundle_is_linked_readable_or_else_copied(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    store = VolumeStore(tmp_path / "lab-data")
    src = tmp_path / "code.tar.gz"
    src.write_bytes(b"code")
    os.chmod(src, 0o600)  # as WorkloadService.put_bundle leaves it (mkstemp)
    a, b = "20261207-120000-0a0a0a", "20261207-120000-0b0b0b"
    store.link_bundle(a, src)
    got = store.job_dir(a) / "code.tar.gz"
    assert got.stat().st_ino == src.stat().st_ino and stat.S_IMODE(got.stat().st_mode) == 0o644
    with pytest.raises(JobExists):
        store.link_bundle(a, src)  # a job's bundle is never replaced

    def no_link(*_: Any, **__: Any) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", no_link)
    store.link_bundle(b, src)  # a volume that refuses links: copied
    got = store.job_dir(b) / "code.tar.gz"
    assert got.read_bytes() == b"code" and got.stat().st_ino != src.stat().st_ino
    assert stat.S_IMODE(got.stat().st_mode) == 0o644


def test_worker_env_is_only_a_worker_specs() -> None:
    base = json.loads(make_spec().model_dump_json())
    with pytest.raises(ValueError, match="LAB_WORKER_ID"):
        OcpJobSpec.model_validate({**base, "env": {"LAB_WORKER_ID": "x"}})
    with pytest.raises(ValueError, match="workload id"):
        OcpJobSpec.model_validate({**base, "workload_id": "../not-a-workload"})
    ok = OcpJobSpec.model_validate({**base, "workload_id": WID, "env": {"LAB_WORKER_ID": "x"}})
    assert ok.workload_id == WID
    assert OcpJobSpec.model_validate(base).workload_id is None  # a spec from before the field


def test_no_creates_from_close_minus_grace(tmp_path: Path) -> None:
    r = rig(tmp_path, windows=NIGHT)
    s = r.tick(STOP_AT + timedelta(minutes=1))
    assert r.workers() == [] and s.errors == []
    s = r.tick(datetime(2026, 12, 8, 12, 0, tzinfo=UTC))  # no window open at all
    assert r.workers() == []


def test_window_snapshot_follows_the_schedule(tmp_path: Path) -> None:
    mono = [0.0]
    kube = FakeKube(configmaps={"lab-schedule": dict(NIGHT), "lab-cancel": {}})
    w = make_world(tmp_path, kube, workloads=WorkloadService(tmp_path / "lab-data"),
                   monotonic=lambda: mono[0])
    assert w.c.workload_window() == (False, None, 0.0)  # before the first schedule read
    w.tick(datetime(2026, 12, 7, 21, 0, tzinfo=UTC))
    left = (STOP_AT - datetime(2026, 12, 7, 21, 0, tzinfo=UTC)).total_seconds()
    assert w.c.workload_window() == (True, left, 1200.0)
    mono[0] = 100.0  # 100 s later, between ticks: the snapshot ages, it does not go stale
    assert w.c.workload_window() == (True, left - 100.0, 1200.0)
    mono[0] = left + 1.0
    assert w.c.workload_window()[0] is False
    w.tick(STOP_AT)
    assert w.c.workload_window() == (False, None, 1200.0)
    # a schedule that cannot be read keeps the last answer (no news)
    w.kube.configmap_errors["lab-schedule"] = RuntimeError("no answer")
    w.tick(STOP_AT + timedelta(seconds=30))
    assert w.c.workload_window() == (False, None, 1200.0)


def test_status_and_healthz_count_started_and_starting_workers(tmp_path: Path) -> None:
    r = rig(tmp_path, max_workers=3)
    assert r.svc.status(WID)["workers"] == {"limit": 3, "running": 0, "starting": 0}
    r.tick(T0)  # created this tick (and started by its decision): the pass counted them new
    assert r.svc.status(WID)["workers"] == {"limit": 3, "running": 0, "starting": 2}
    r.tick(T0 + timedelta(seconds=30))
    assert r.svc.status(WID)["workers"] == {"limit": 3, "running": 2, "starting": 0}
    stats = r.w.c.tick_stats()
    assert stats["workers_running"] == 2 and stats["workers_starting"] == 0


def test_no_workloads_loaded_costs_the_tick_nothing(tmp_path: Path) -> None:
    """A controller with a workload service but no workload reads exactly what one without
    reads: the same files, in the same order."""
    logs: list[list[tuple[str, str]]] = []
    for n, workloads in enumerate((None, WorkloadService(tmp_path / "v1" / "lab-data"))):
        log: list[tuple[str, str]] = []
        root = tmp_path / f"v{n}"
        store = OrderedStore(root / "lab-data", log)
        kube = FakeKube(configmaps={"lab-schedule": dict(ALWAYS), "lab-cancel": {}})
        w = make_world(root, kube, store=store, workloads=workloads)
        store.put_bundle("20261207-110000-a1b2c3", b"b")
        store.put_spec(make_spec("20261207-110000-a1b2c3"))
        log.clear()
        w.tick(T0)
        w.tick(T0 + timedelta(seconds=30))
        logs.append(log)
    assert logs[0] == logs[1] and logs[0]


def test_restart_registers_live_workers_before_serving(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    r = rig(tmp_path, max_workers=3)
    r.tick(T0)
    r.tick(T0 + timedelta(seconds=30))
    a, b = sorted(r.workers())
    rec = r.w.store.record(b)  # b ended for good: terminal, its pods gone
    rec.state, rec.active_job = JobState.succeeded, None
    r.w.store.write_record(rec)

    order: list[str] = []
    real_load, real_rebuild = WorkloadService.load_all, Controller.rebuild_workers
    real_begin = WorkloadService.begin_serving

    def load(self: WorkloadService) -> None:
        order.append("load_all")
        real_load(self)

    def rebuild(self: Controller) -> None:
        order.append("rebuild_workers")
        real_rebuild(self)

    def begin(self: WorkloadService) -> None:
        order.append("begin_serving")
        real_begin(self)

    monkeypatch.setattr(WorkloadService, "load_all", load)
    monkeypatch.setattr(Controller, "rebuild_workers", rebuild)
    monkeypatch.setattr(WorkloadService, "begin_serving", begin)
    kube = FakeKube(configmaps={"lab-schedule": dict(ALWAYS), "lab-cancel": {}})
    controller, server = admin.build_controller(
        "ns1", kube=kube, environ={"LAB_OCP_TOKEN": "tok", "LAB_OCP_DATA": str(r.root)},
        port=0, host="127.0.0.1")
    try:
        assert order == ["load_all", "rebuild_workers", "begin_serving"]
        svc = controller.workloads
        assert isinstance(svc, WorkloadService)
        token = svc.worker_token(WID)
        svc.check_worker(WID, token, a)  # live: registered before anything is served
        with pytest.raises(WorkloadError):
            svc.check_worker(WID, token, b)
        assert svc.window() == (False, None, 0.0)  # wired, before the first schedule read
        assert svc.status(WID)["workers"] == {"limit": 3, "running": 1, "starting": 0}
        controller.tick(datetime.now(UTC))
        assert svc.window()[0] is True
    finally:
        server.server_close()


# ------------------------------------------------------------------------------ fix round 1


@pytest.mark.parametrize("fails", [1, 3])
def test_a_fence_holder_with_an_unreadable_spec_at_restart_keeps_its_fence(
        tmp_path: Path, fails: int) -> None:
    """I1: a spec read that fails at start no longer drops a live worker for the life of the
    process. A fence holder is known from its workload's own state (the fence names it), so it
    is registered before anything is served, is in every pass's views, and holds its group --
    whether the next spec read succeeds (1) or the spec stays unreadable for two ticks (3)."""
    r = rig(tmp_path, groups={"g1": 2}, max_workers=1)
    r.tick(T0)
    [w1] = r.workers()
    r.w.kube.set_phase(seg(w1), "running")
    r.w.kube.linger(seg(w1))  # a delete leaves its pods running for a while
    assert r.svc.claim(WID, w1, wait_s=0)["item"]["key"] == "g1/p0"
    r.tick(T0 + timedelta(seconds=PAST_TTL))  # silent past the lease TTL: lost, fenced to w1
    assert r.item("g1/p0")["fenced"] and r.w.store.record(w1).state == JobState.running

    x = restart(r, tmp_path, T0 + timedelta(seconds=PAST_TTL + 10), {w1: fails})
    token = x.svc.worker_token(WID)
    x.svc.check_worker(WID, token, w1)  # registered before anything is served
    for n in (1, 2):
        s = x.tick(T0 + timedelta(seconds=PAST_TTL + 10 + 30 * n))
        assert [(v.job_id, v.gone) for v in x.views[-1]] == [(w1, False)], n
        assert item_of(x.svc, "g1/p0")["fenced"] and s.started == []
        assert not any("not known whether" in e for e in s.errors)
    rec = x.c.store.record(w1)
    if fails == 3:  # its spec is read again by the tick: unreadable, so it is not decided on
        assert rec.state == JobState.running
        x.svc.check_worker(WID, token, w1)
    else:  # the live fence holder is stopped by its workload; its pods linger: still fenced
        assert rec.state == JobState.cancelled and rec.active_job == seg(w1)


def test_a_worker_with_an_unreadable_spec_at_restart_is_read_again_each_pass(
        tmp_path: Path) -> None:
    """I1: a worker that holds no lease or fence and whose spec cannot be read at start is
    read again by every pass -- said in the tick's errors meanwhile -- until it reads; then it
    is registered, in the views and counted."""
    r = rig(tmp_path, groups={"g1": 1}, max_workers=1)
    r.tick(T0)
    [w1] = r.workers()
    r.w.kube.set_phase(seg(w1), "running")
    r.svc.pause(WID)  # it claims nothing, and no worker is made while it is unknown
    assert r.w.store.record(w1).state == JobState.running  # no tick: I5 would stop it

    x = restart(r, tmp_path, T0 + timedelta(seconds=40), {w1: 2})  # rebuild, then the pass
    token = x.svc.worker_token(WID)
    with pytest.raises(WorkloadError) as e:
        x.svc.check_worker(WID, token, w1)
    assert e.value.status == 403
    s = x.tick(T0 + timedelta(seconds=60))
    assert [m for m in s.errors if m.startswith(f"{w1}: unreadable spec: not known whether")]
    assert x.views[-1] == []
    s = x.tick(T0 + timedelta(seconds=90))  # its spec reads: a worker after all
    x.svc.check_worker(WID, token, w1)
    assert [v.job_id for v in x.views[-1]] == [w1]
    assert not any("not known whether" in m for m in s.errors)
    # counted: paused and holding no lease, it is stopped by its workload (I5)
    assert x.c.store.record(w1).state == JobState.cancelled
    assert x.c.store.record(w1).end_reason == "worker stopped by its workload"


def test_a_close_tick_stops_live_workers_before_the_workload_pass(tmp_path: Path) -> None:
    """P2-R17 keeps S-3: on a close tick the close-time pass's deletes go out before any
    workload's tick and any worker record the workload pass reads. The pass then runs before
    the queue is listed, and takes the live workers' records from the close pass."""
    store = OrderedStore(tmp_path / "lab-data", [])
    r = rig(tmp_path, windows=NIGHT, store=store, max_workers=3,
            groups={"g1": 1, "g2": 1, "g3": 1})
    log = r.w.kube.history
    store.log = log
    real = r.svc.tick

    def logged(wid: str, now: datetime, workers: list[WorkerView],
               **kw: Any) -> WorkloadDecision:
        log.append(("workload_tick", wid))
        return real(wid, now, workers, **kw)

    r.svc.tick = logged  # type: ignore[method-assign]
    s = r.tick(NIGHT_OPEN)
    w1, w2, w3 = sorted(r.workers())
    assert sorted(s.started) == [w1, w2, w3]
    for jid in (w1, w2):
        r.w.kube.set_phase(seg(jid), "running")
        r.w.kube.linger(seg(jid))
        assert r.svc.claim(WID, jid, wait_s=0)["item"] is not None  # leases to decide on
    r.w.kube.set_phase(seg(w3), "failed")  # its pod is gone: no live segment at the close
    log.clear()
    s = r.tick(STOP_AT)
    close = {("delete", seg(w1)), ("delete", seg(w2))}
    deletes = [i for i, e in enumerate(log) if e in close]
    assert len(deletes) == 2 and sorted(s.stopped) == [w1, w2], log
    live_reads = {(f, j) for f in ("state.json", "spec.json") for j in (w1, w2)}
    assert set(log[:deletes[0]]) <= live_reads, log  # the close pass's reads, and only them
    listing = log.index(("job_ids", ""))
    assert max(deletes) < log.index(("workload_tick", WID)) < listing, log
    assert max(deletes) < log.index(("state.json", w3)) < listing, log  # the pass's own read
    assert log.count(("state.json", w1)) == 1 and log.count(("state.json", w2)) == 1, log


def test_a_live_fence_holder_is_stopped_by_its_workload(tmp_path: Path) -> None:
    """A worker that lost its lease but still runs is fenced and serves nothing: its workload
    cancels it -- deleted, finished 'worker stopped by its workload' -- and the fence holds
    until that delete's release is confirmed; then the group frees."""
    r = rig(tmp_path, groups={"g1": 2}, max_workers=1)
    r.tick(T0)
    [w1] = r.workers()
    name = seg(w1)
    r.w.kube.set_phase(name, "running")
    r.w.kube.linger(name)  # its pods outlive a delete until dropped
    assert r.svc.claim(WID, w1, wait_s=0)["item"]["key"] == "g1/p0"
    r.tick(T0 + timedelta(seconds=PAST_TTL))  # no heartbeat past the lease TTL: lost, fenced
    assert r.item("g1/p0")["fenced"] and r.w.store.record(w1).state == JobState.running
    assert r.w.kube.deleted == []
    s = r.tick(T0 + timedelta(seconds=PAST_TTL + 30))  # the next decision cancels the live fence holder
    rec = r.w.store.record(w1)
    assert rec.state == JobState.cancelled and rec.end_reason == "worker stopped by its workload"
    assert r.w.kube.deleted == [name] and s.stopped == [w1] and s.finished == [w1]
    assert rec.active_job == name  # its pods linger: not released, so not gone
    r.tick(T0 + timedelta(seconds=PAST_TTL + 60))
    assert r.item("g1/p0")["fenced"] and r.workers() == [w1]
    # its wrapper writes the stopped segment's record, and its pods end
    record_segment(r.w.store, w1, 1, "paused", started=T0, ended=T0 + timedelta(seconds=PAST_TTL + 70))
    r.w.kube.drop_pods(name)
    r.tick(T0 + timedelta(seconds=PAST_TTL + 90))  # the release is confirmed: the worker job is gone
    assert r.w.store.record(w1).active_job is None
    r.tick(T0 + timedelta(seconds=PAST_TTL + 120))  # the pass sees it gone: the fence clears
    assert not r.item("g1/p0")["fenced"]
    s = r.tick(T0 + timedelta(seconds=PAST_TTL + 150))
    [w2] = set(r.workers()) - {w1}
    assert s.started == [w2]
    assert r.svc.claim(WID, w2, wait_s=0)["item"]["key"] == "g1/p0"


def test_a_pause_stops_started_workers_that_hold_no_lease_at_the_next_tick(
        tmp_path: Path) -> None:
    """I5: paused, a started worker that holds no lease only answers stop to its claims while
    holding its GPU; it is stopped at the next tick. The one running an item is left to hear
    stop on its heartbeat and release -- and is stopped once it has."""
    r = rig(tmp_path, max_workers=2)
    r.tick(T0)
    w1, w2 = sorted(r.workers())
    for jid in (w1, w2):
        r.w.kube.set_phase(seg(jid), "running")
    got = r.svc.claim(WID, w1, wait_s=0)["item"]
    r.svc.pause(WID)
    s = r.tick(T0 + timedelta(seconds=30))
    assert s.stopped == [w2] and r.w.kube.deleted == [seg(w2)]
    assert r.w.store.record(w2).end_reason == "worker stopped by its workload"
    assert r.w.store.record(w1).state == JobState.running
    assert r.svc.heartbeat(WID, w1, got["lease_id"])["action"] == "stop"
    r.svc.release(WID, w1, got["lease_id"], checkpointed=False)
    s = r.tick(T0 + timedelta(seconds=60))
    assert s.stopped == [w1] and r.w.store.record(w1).state == JobState.cancelled
    assert item_of(r.svc, got["key"])["state"] == "queued"


def test_a_finished_workloads_idle_workers_are_stopped(tmp_path: Path) -> None:
    """I5: once sealed and settled, an idle started worker is stopped, not left to its idle
    exit. Caught up but open, it is kept: an append reaches it."""
    r = rig(tmp_path, groups={"g1": 1}, max_workers=1, max_attempts=1)
    r.tick(T0)
    [w1] = r.workers()
    r.w.kube.set_phase(seg(w1), "running")
    got = r.svc.claim(WID, w1, wait_s=0)["item"]
    r.svc.fail(WID, w1, got["lease_id"], "boom")  # its only attempt: settled
    s = r.tick(T0 + timedelta(seconds=30))
    assert s.stopped == [] and r.w.store.record(w1).state == JobState.running
    assert r.svc.seal(WID)[0] == 200
    s = r.tick(T0 + timedelta(seconds=60))
    assert s.stopped == [w1] and r.w.store.record(w1).state == JobState.cancelled


def test_a_cancelled_workloads_started_workers_are_stopped_after_its_grace(
        tmp_path: Path) -> None:
    """A cancelled workload's running items may still complete: its started workers run on
    for CANCEL_RUNNING_AFTER_S, then are stopped by it like any cancel."""
    r = rig(tmp_path, max_workers=2)
    r.tick(T0)
    workers = sorted(r.workers())
    for jid in workers:
        r.w.kube.set_phase(seg(jid), "running")
    r.svc.cancel(WID)  # at T0
    r.tick(T0 + timedelta(seconds=CANCEL_RUNNING_AFTER_S - 30))
    assert all(r.w.store.record(j).state == JobState.running for j in workers)
    assert r.w.kube.deleted == []
    s = r.tick(T0 + timedelta(seconds=CANCEL_RUNNING_AFTER_S + 30))
    for jid in workers:
        rec = r.w.store.record(jid)
        assert rec.state == JobState.cancelled, rec
        assert rec.end_reason == "worker stopped by its workload"
    assert sorted(s.stopped) == workers
    assert sorted(r.w.kube.deleted) == sorted(seg(j) for j in workers)


def test_a_result_committed_before_the_pod_was_lost_is_accepted_at_expiry(
        tmp_path: Path) -> None:
    """Review focus 1: the worker committed its result, then its pod was lost before the ack.
    At lease expiry the result verifies and is accepted -- no attempt 2 -- and the group stays
    fenced until the worker job's release is confirmed; then it frees for the next item."""
    r = rig(tmp_path, groups={"g1": 2}, max_workers=1)
    r.tick(T0)
    [w1] = r.workers()
    name = seg(w1)
    r.w.kube.set_phase(name, "running")
    got = r.svc.claim(WID, w1, wait_s=0)["item"]
    assert got["key"] == "g1/p0"
    sums = commit(r.root, got, {"r.txt": b"done"})
    r.w.kube.set_phase(name, "failed")  # the pod is lost before its complete
    r.w.kube.fail_delete(name, 503)  # and its delete gets no answer for a while
    r.tick(T0 + timedelta(seconds=60))  # a lease is not expired in 60 s
    assert r.item("g1/p0")["state"] == "running"
    r.tick(T0 + timedelta(seconds=PAST_TTL))  # past the lease TTL and the record's grace
    it = r.item("g1/p0")
    assert it["state"] == "succeeded" and it["accepted_attempt"] == 1 and it["fenced"]
    assert [(a["n"], a["outcome"]) for a in it["history"]] == [(1, "accepted")]
    assert it["history"][0]["result_sha256"] == result_digest(sums)
    rec = r.w.store.record(w1)
    assert rec.state == JobState.failed and rec.end_reason == "pod lost: failed"
    assert rec.active_job == name  # its delete got no answer: not released, so not gone
    r.tick(T0 + timedelta(seconds=PAST_TTL + 30))
    assert r.item("g1/p0")["fenced"] and r.workers() == [w1]  # held while its pods may live
    del r.w.kube.delete_errors[name]
    r.tick(T0 + timedelta(seconds=PAST_TTL + 60))  # the release is confirmed: the worker job is gone
    assert r.w.store.record(w1).active_job is None
    r.tick(T0 + timedelta(seconds=PAST_TTL + 90))  # the pass sees it gone: the fence clears
    it = r.item("g1/p0")
    assert not it["fenced"] and it["state"] == "succeeded" and it["attempts"] == 1
    s = r.tick(T0 + timedelta(seconds=PAST_TTL + 120))
    [w2] = set(r.workers()) - {w1}
    assert s.started == [w2]
    assert r.svc.claim(WID, w2, wait_s=0)["item"]["key"] == "g1/p1"  # never g1/p0 again


def test_segment_job_refuses_worker_env_on_a_spec_without_a_workload() -> None:
    """The backup check in segment_job, for a spec built around the model's validator
    (model_copy): a worker's env names only on a worker's spec, as the model holds."""
    close = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)
    base = make_spec()
    stray = base.model_copy(update={"env": {"LAB_WORKER_ID": base.job_id}})
    with pytest.raises(ValueError, match="LAB_WORKER_ID"):
        segment_job(stray, 1, 3600, close, None, SETTINGS)
    worker = stray.model_copy(update={"workload_id": WID})
    env = env_of(segment_job(worker, 1, 3600, close, None, SETTINGS))
    assert env["LAB_WORKER_ID"] == base.job_id
    other = base.model_copy(update={"env": {"LAB_JOB_ID": "x"}})  # never a spec's, worker or not
    with pytest.raises(ValueError, match="LAB_JOB_ID"):
        segment_job(other.model_copy(update={"workload_id": WID}), 1, 3600, close, None,
                    SETTINGS)


# ------------------------------------------------------------------------------ Task 4b (P2-R16)

#: How the controller ends a worker segment the cluster can never run (NEVER_FITS).
NEVER = "can never start as specified: a LimitRange caps cpu at 500m (the job asks 1)"


def fail_unclaimed(r: Rig, jid: str, why: str = NEVER) -> None:
    """``jid`` ends ``failed`` as the controller ends a segment it gives up on: released, its
    Job gone -- before its worker ever claimed."""
    rec = r.w.store.record(jid)
    rec.state, rec.end_reason, rec.active_job = JobState.failed, why, None
    r.w.store.write_record(rec)
    r.w.kube.remove_job(seg(jid))


def blocked(tmp_path: Path) -> tuple[Rig, datetime]:
    """Both workers of a 2-worker workload fail before claiming: blocked at the returned time."""
    r = rig(tmp_path)  # max_workers 2, groups g1 and g2
    assert len(r.tick(T0).started) == 2
    for jid in r.workers():
        fail_unclaimed(r, jid)
    at = T0 + timedelta(seconds=30)
    s = r.tick(at)
    assert s.started == [] and len(r.workers()) == 2
    assert [m for m in s.errors if m.startswith(f"workload {WID}: blocked: {NEVER}")], s.errors
    return r, at


def test_workers_that_fail_before_claiming_block_the_workload(tmp_path: Path) -> None:
    r, at = blocked(tmp_path)
    first = set(r.workers())
    st = r.svc.status(WID)
    assert st["progress"] == "blocked" and st["waiting_reason"] == f"blocked: {NEVER}"
    assert st["waiting_reason"].startswith("blocked: can never start as specified")
    for dt in (30, 300, 570):  # no replacement for BLOCKED_PROBE_S
        s = r.tick(at + timedelta(seconds=dt))
        assert set(r.workers()) == first and s.started == [] and s.errors == []
    s = r.tick(at + timedelta(seconds=600))  # one probe, though the limit allows two
    [probe] = set(r.workers()) - first
    assert s.started == [probe]
    s = r.tick(at + timedelta(seconds=630))
    assert set(r.workers()) == first | {probe} and s.started == []
    assert r.svc.status(WID)["progress"] == "blocked"  # until a worker claims


def test_a_probe_that_fails_too_keeps_the_block_for_another_period(tmp_path: Path) -> None:
    r, at = blocked(tmp_path)
    first = set(r.workers())
    r.tick(at + timedelta(seconds=600))
    [probe] = set(r.workers()) - first
    fail_unclaimed(r, probe, "exit code 1 before its first claim")
    r.tick(at + timedelta(seconds=630))
    st = r.svc.status(WID)
    assert st["waiting_reason"] == "blocked: exit code 1 before its first claim"  # the last dud's
    s = r.tick(at + timedelta(seconds=1170))
    assert set(r.workers()) == first | {probe} and s.started == []
    s = r.tick(at + timedelta(seconds=1200))  # BLOCKED_PROBE_S after the last probe
    assert len(s.started) == 1 and len(r.workers()) == 4


def test_a_worker_that_claims_clears_the_block(tmp_path: Path) -> None:
    r, at = blocked(tmp_path)
    first = set(r.workers())
    r.tick(at + timedelta(seconds=600))
    [probe] = set(r.workers()) - first
    r.w.kube.set_phase(seg(probe), "running")
    assert r.svc.claim(WID, probe, wait_s=0)["item"]["key"] == "g1/p0"
    s = r.tick(at + timedelta(seconds=630))  # it claimed: workers up to the limit again
    [more] = set(r.workers()) - first - {probe}
    assert s.started == [more]
    st = r.svc.status(WID)
    assert st["progress"] == "working" and st["waiting_reason"] is None


@pytest.mark.parametrize("how", ["resume", "resume_unpaused"])
def test_resume_clears_the_block(tmp_path: Path, how: str) -> None:
    r, at = blocked(tmp_path)
    first = set(r.workers())
    if how == "resume":
        r.svc.pause(WID)
        r.svc.resume(WID)
    else:  # P2-R19: resume clears the block even when nothing was paused
        assert r.svc.resume(WID)["already"] is True
    s = r.tick(at + timedelta(seconds=30))  # at once: not after the probe's period
    new = set(r.workers()) - first
    assert len(new) == 2 and sorted(s.started) == sorted(new)
    assert r.svc.status(WID)["progress"] == "working"


def test_an_item_adding_append_makes_one_probe_due_now_and_keeps_the_block(
        tmp_path: Path) -> None:
    """P2-R22: an append is not a fix -- a stream of appends to a workload whose workers can
    never start must not buy a worker per slot each time. It keeps the dud streak and the block
    and only brings the next probe forward: one worker, at once."""
    r, at = blocked(tmp_path)
    first = set(r.workers())
    append(r.svc, {"g3": 1}, rid="r2")  # adds g3/p0
    s = r.tick(at + timedelta(seconds=30))  # at once: not after the probe's period
    [probe] = set(r.workers()) - first
    assert s.started == [probe]  # one, though the limit allows two
    st = r.svc.status(WID)
    assert st["progress"] == "blocked" and st["waiting_reason"] == f"blocked: {NEVER}"
    s = r.tick(at + timedelta(seconds=60))
    assert s.started == [] and set(r.workers()) == first | {probe}
    append(r.svc, {"g3": 1}, rid="r2")  # the same request again: nothing added, no probe
    s = r.tick(at + timedelta(seconds=90))
    assert s.started == []
    fail_unclaimed(r, probe, "exit code 1 before its first claim")  # the probe is a dud too
    s = r.tick(at + timedelta(seconds=120))
    assert s.started == [] and r.svc.status(WID)["progress"] == "blocked"
    append(r.svc, {"g4": 1}, rid="r3")  # another append: another single probe
    s = r.tick(at + timedelta(seconds=150))
    [again] = set(r.workers()) - first - {probe}
    assert s.started == [again]
    r.w.kube.set_phase(seg(again), "running")
    assert r.svc.claim(WID, again, wait_s=0)["item"] is not None  # a first claim clears it
    s = r.tick(at + timedelta(seconds=180))
    assert len(s.started) == 1 and r.svc.status(WID)["progress"] == "working"


def test_resume_and_retry_move_the_generation_an_append_only_the_probe(tmp_path: Path) -> None:
    """What clears a block in the controller: the service's per-workload generation, moved by
    the operations that may let workers run again -- and by nothing else. An item-adding append
    moves only its own counter, which makes a blocked workload's next probe due (P2-R22)."""
    r = rig(tmp_path, groups={"g1": 1}, max_workers=1, max_attempts=1)
    r.svc.window = lambda: (True, None, 0.0)  # no controller tick here: the service alone
    g = r.svc.generation(WID)
    r.svc.pause(WID)
    r.svc.pause(WID)
    assert r.svc.generation(WID) == g  # a pause lets nothing run
    r.svc.resume(WID)
    assert r.svc.generation(WID) == g + 1
    assert r.svc.resume(WID)["already"] is True
    assert r.svc.generation(WID) == g + 2  # already resumed, but it still clears a block (P2-R19)
    a = r.svc.appends(WID)
    append(r.svc, {"g1": 1})  # the same request again: nothing added
    assert r.svc.generation(WID) == g + 2 and r.svc.appends(WID) == a
    append(r.svc, {"g2": 1}, rid="r2")
    assert r.svc.generation(WID) == g + 2 and r.svc.appends(WID) == a + 1  # P2-R22
    r.svc.register_worker(WID, "20261207-120000-0c0c0c")
    got = r.svc.claim(WID, "20261207-120000-0c0c0c", wait_s=0)["item"]
    r.svc.fail(WID, "20261207-120000-0c0c0c", got["lease_id"], "boom")  # its only attempt
    assert r.item(got["key"])["state"] == "failed" and r.svc.generation(WID) == g + 2
    r.svc.retry(WID, None)
    assert r.svc.generation(WID) == g + 3 and r.svc.appends(WID) == a + 1
    r.svc.retry(WID, None)  # nothing failed: a no-op
    assert r.svc.generation(WID) == g + 3


def test_cancelled_and_idle_workers_are_not_duds(tmp_path: Path) -> None:
    # cancelled by a pause, before they started
    r = rig(tmp_path / "paused", windows=NIGHT)
    r.tick(SHORT)
    workers = r.workers()
    assert len(workers) == 2
    r.svc.pause(WID)
    r.tick(SHORT + timedelta(minutes=1))
    r.tick(SHORT + timedelta(minutes=2))  # seen ended, and gone
    assert all(r.w.store.record(j).state == JobState.cancelled for j in workers)
    assert r.w.c.workload_workers(WID)["waiting_reason"] is None
    assert r.svc.status(WID)["waiting_reason"] == "paused"

    # ended succeeded without claiming (their segment ended at a window close), three in a row
    r = rig(tmp_path / "idle", groups={"g1": 1}, max_workers=1)
    at = T0
    r.tick(at)
    done: set[str] = set()
    for _ in range(3):
        [w] = set(r.workers()) - done
        r.w.kube.set_phase(seg(w), "running")
        record_segment(r.w.store, w, 1, "paused", started=at, entry_started=at,
                       ended=at + timedelta(seconds=20))
        r.w.kube.set_phase(seg(w), "failed")
        r.tick(at + timedelta(seconds=30))
        assert r.w.store.record(w).state == JobState.succeeded
        s = r.tick(at + timedelta(seconds=60))  # replaced at once: never a dud
        assert len(s.started) == 1 and s.errors == []
        assert r.svc.status(WID)["progress"] == "working"
        done.add(w)
        at += timedelta(seconds=60)


def test_waiting_reason_names_the_worker_wait(tmp_path: Path) -> None:
    r = rig(tmp_path, windows=NIGHT)
    r.tick(SHORT)  # created this tick; no record says anything yet
    st = r.svc.status(WID)
    assert st["waiting_reason"] == "starting" and st["progress"] == "working"
    w1, _ = sorted(r.workers())
    r.tick(SHORT + timedelta(seconds=30))  # their records now say why they wait
    assert r.svc.status(WID)["waiting_reason"] == "waiting_for_window"
    rec = r.w.store.record(w1)
    rec.paused_reason = "gpu_cap"
    r.w.store.write_record(rec)
    r.tick(SHORT + timedelta(seconds=60))
    assert r.svc.status(WID)["waiting_reason"] == "gpu_cap"
    r.svc.pause(WID)
    assert r.svc.status(WID)["waiting_reason"] == "paused"


def test_waiting_reason_names_a_started_workers_quota_wait(tmp_path: Path) -> None:
    """A worker whose segment Job exists but whose pod the namespace quota refuses is not
    running: its record's own waiting_reason (the quota's) is the workload's."""
    r = rig(tmp_path, groups={"g1": 1}, max_workers=1)
    r.tick(T0)
    [w1] = r.workers()
    name = seg(w1)
    r.w.kube.set_phase(name, "pending")
    r.w.kube.fail_pod_create(name, "Error creating: " + QUOTA, T0 + timedelta(seconds=10))
    r.tick(T0 + timedelta(seconds=30))  # the tick finds why its pod does not exist
    assert r.w.store.record(w1).waiting_reason == QUOTA_SUMMARY
    r.tick(T0 + timedelta(seconds=60))
    st = r.svc.status(WID)
    assert st["waiting_reason"] == QUOTA_SUMMARY and st["workers"]["running"] == 1


# -- P2-R21: a lease outlives a restart; a gone worker's lease expires at once ----------------


def _pod_ends_holding_an_item(tmp_path: Path) -> tuple[Rig, str, dict[str, Any]]:
    """A worker claims g1/p0, then its pod ends without a word (its segment record written);
    the tick after sees the end and confirms the worker gone."""
    r = rig(tmp_path, groups={"g1": 2}, max_workers=1)
    r.tick(T0)
    [w1] = r.workers()
    r.w.kube.set_phase(seg(w1), "running")
    got = r.svc.claim(WID, w1, wait_s=0)["item"]
    record_segment(r.w.store, w1, 1, "failed", started=T0, entry_started=T0,
                   ended=T0 + timedelta(seconds=20))
    r.w.kube.set_phase(seg(w1), "failed")
    r.tick(T0 + timedelta(seconds=30))
    rec = r.w.store.record(w1)
    assert rec.state.value in ("failed", "succeeded") and rec.active_job is None, rec
    return r, w1, got


def test_a_gone_workers_lease_expires_at_the_next_tick_not_after_the_ttl(
        tmp_path: Path) -> None:
    r, w1, got = _pod_ends_holding_an_item(tmp_path)
    r.tick(T0 + timedelta(seconds=60))  # far inside the 300 s lease
    it = r.item("g1/p0")
    assert it["history"][0]["outcome"] == "lost" and it["state"] == "queued"
    r.tick(T0 + timedelta(seconds=90))  # the worker is gone, but the loss is 30 s old ...
    assert r.item("g1/p0")["fenced"]  # ... P2-R25: the fence holds the verify grace
    r.tick(T0 + timedelta(seconds=60 + VERIFY_GRACE_S))  # then it clears
    assert not r.item("g1/p0")["fenced"]


def test_a_gone_workers_lease_expires_at_the_first_tick_after_a_restart(
        tmp_path: Path) -> None:
    """The restart grace waits for heartbeats -- a gone worker sends none. Its lease must not
    hold the item for the whole grace: the first pass after the restart expires it."""
    r, w1, got = _pod_ends_holding_an_item(tmp_path)
    at = T0 + timedelta(seconds=60)
    new = restart(r, tmp_path, at, {})
    new.tick(at)
    it = item_of(new.svc, "g1/p0")
    assert it["history"][0]["outcome"] == "lost" and it["state"] == "queued", it
    assert any(v.job_id == w1 and v.gone for v in new.views[0])
    new.tick(at + timedelta(seconds=VERIFY_GRACE_S))  # P2-R25: the fence held the grace
    assert not item_of(new.svc, "g1/p0")["fenced"]


# ------------------------------------------------------------------------------ I2


def test_the_tick_removes_an_accepted_items_checkpoint_within_its_budget(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """I2: the controller's tick removes an accepted item's checkpoint (the service's queue),
    says a failure in its errors and carries on next tick; the time counts as a bounded budget
    (S-5), not as the tick's own cost."""
    from lab.openshift.workload import service as service_mod

    r = rig(tmp_path, groups={"g1": 1}, max_workers=1)
    r.tick(T0)
    [w1] = r.workers()
    r.w.kube.set_phase(seg(w1), "running")
    got = r.svc.claim(WID, w1, wait_s=0)["item"]
    ck = r.root / got["checkpoint_dir"]
    (ck / "sub").mkdir(parents=True)
    (ck / "sub" / "state").write_bytes(b"s")
    r.svc.checkpoint(WID, w1, got["lease_id"])
    assert r.svc.complete(WID, w1, got["lease_id"], commit(r.root, got, {"r": b"1"}))[
        "accepted"] is True

    def refused(root: Path, **kw: Any) -> bool:
        raise PermissionError(13, "Permission denied", str(root))

    monkeypatch.setattr(service_mod, "remove_tree", refused)
    s = r.tick(T0 + timedelta(seconds=30))
    assert [e for e in s.errors if e.startswith(f"workload {WID}: g1/p0: removing its "
                                                f"checkpoint")], s.errors
    assert ck.is_dir()
    monkeypatch.undo()
    clock = iter(float(n) for n in range(1000))
    r.w.c.monotonic = lambda: next(clock)  # each reading one second later
    s = r.tick(T0 + timedelta(seconds=60))
    assert not ck.exists() and s.errors == []
    assert r.w.c.last_tick_workspace_s is not None and r.w.c.last_tick_workspace_s >= 1.0


# ------------------------------------------------------------------------------ group 10


def test_a_nearly_full_volume_stops_claims_and_says_so(tmp_path: Path) -> None:
    """M4: the controller's last free-space reading below the storage margin -- what keeps a
    job from starting -- also keeps live workers from claiming more items, and the status
    says why."""
    from lab.openshift.decide import STORAGE_MARGIN_BYTES

    r = rig(tmp_path, groups={"g1": 1, "g2": 1}, max_workers=2)
    r.tick(T0)
    w1, w2 = sorted(r.workers())
    for jid in (w1, w2):
        r.w.kube.set_phase(seg(jid), "running")
    got = r.svc.claim(WID, w1, wait_s=0)["item"]
    r.w.store.free_bytes = lambda: STORAGE_MARGIN_BYTES - 1  # type: ignore[method-assign]
    r.tick(T0 + timedelta(seconds=30))
    assert r.svc.claim(WID, w2, wait_s=0) == {"item": None, "stop": False,
                                               "reason": "storage_full"}
    st = r.svc.status(WID)
    assert st["waiting_reason"] == "storage_full" and st["progress"] == "working"
    assert r.svc.heartbeat(WID, w1, got["lease_id"])["action"] == "continue"  # runs on
    r.w.store.free_bytes = lambda: 1 << 40  # type: ignore[method-assign]
    r.tick(T0 + timedelta(seconds=60))
    assert r.svc.claim(WID, w2, wait_s=0)["item"] is not None
    assert r.svc.status(WID)["waiting_reason"] is None


def test_blocked_is_not_the_progress_while_a_worker_still_runs_an_item(tmp_path: Path) -> None:
    """R10 (deferred from Task 4b): two workers in a row died before claiming, but a third
    still runs an item -- the workload is working, and the reason says both."""
    r = rig(tmp_path, groups={"g1": 1, "g2": 1, "g3": 1}, max_workers=3)
    r.tick(T0)
    w1, w2, w3 = sorted(r.workers())
    r.w.kube.set_phase(seg(w1), "running")
    assert r.svc.claim(WID, w1, wait_s=0)["item"] is not None
    r.tick(T0 + timedelta(seconds=30))  # its first claim seen
    for jid in (w2, w3):
        fail_unclaimed(r, jid)
    s = r.tick(T0 + timedelta(seconds=60))
    assert [m for m in s.errors if m.startswith(f"workload {WID}: blocked: ")], s.errors
    st = r.svc.status(WID)
    assert st["progress"] == "working"
    assert st["waiting_reason"] == f"blocked: {NEVER} (1 worker still running)"



# ------------------------------------------------------------------------------ P2-R26


def test_one_verification_deadline_spans_every_workload_of_a_tick(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-R26: the workload pass sets ONE verification deadline for the whole tick
    (VERIFY_BUDGET_S, 5 s): it never restarts per workload, and no workload's first check runs
    uncut past it. Two workloads, each with two results whose ``complete`` came before the
    volume showed them; each check takes 3 s. The tick verifies two and stops at the shared
    deadline; the next tick, with a fresh one, verifies the other workload's two."""
    r = rig(tmp_path, groups={"g1": 1, "g2": 1})
    r.svc.put_bundle(WID_B, [b"workload b"])
    assert r.svc.create(spec(workload_id=WID_B))[0] == 201
    append(r.svc, {"g1": 1, "g2": 1}, wid=WID_B)
    r.tick(T0)  # the window is read: claims may be granted
    held: list[tuple[str, dict[str, Any]]] = []
    for n, wid in enumerate((WID, WID, WID_B, WID_B)):
        w = f"20261207-12010{n}-a1a1a1"
        r.svc.register_worker(wid, w)
        got = r.svc.claim(wid, w, wait_s=0)["item"]
        files = {"r.txt": w.encode()}
        assert r.svc.complete(wid, w, got["lease_id"], listing(files))["pending"] is True
        commit(r.root, got, files)  # the volume shows it now
        held.append((wid, got))
    now = [0.0]
    r.svc.monotonic = lambda: now[0]
    calls = counting_verify(monkeypatch, tick_s=now)

    def states() -> list[str]:
        return [next(i for i in r.svc.items(wid, limit=50)["items"]
                     if i["key"] == got["key"])["state"] for wid, got in held]

    r.tick(T0 + timedelta(seconds=30))
    assert len(calls) == 2, calls  # 0 -> 3 -> 6 s: past the deadline, no third check begins
    assert states() == ["succeeded", "succeeded", "running", "running"]
    r.tick(T0 + timedelta(seconds=60))
    assert len(calls) == 4 and states() == ["succeeded"] * 4
