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
from fakes.ocp_world import World, make_spec, make_world, record_segment
from test_openshift_controller import OrderedStore
from test_workload_model import WID, spec
from test_workload_service_running import append

from lab.models import JobState
from lab.openshift import admin
from lab.openshift.controller import Controller, TickSummary
from lab.openshift.objects import OcpJobSpec, segment_job_name
from lab.openshift.server import make_server
from lab.openshift.state import JobExists, VolumeStore
from lab.openshift.workload.service import WorkloadError, WorkloadService

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
#: Always open (the merged interval runs to the lookahead edge); CPU workers count no GPUs.
ALWAYS = {"tz": "UTC", "windows": "00:00-24:00", "gpu_caps": "CPU=0", "grace_s": "600"}
#: 20:00-08:00 with a 600 s grace: stops at 07:50, and a first slice needs 1200 s before 08:00.
NIGHT = {"tz": "UTC", "windows": "20:00-08:00", "gpu_caps": "CPU=0", "grace_s": "600"}
#: Inside the night window, before close - grace, but too short a slice for any start.
SHORT = datetime(2026, 12, 8, 7, 45, tzinfo=UTC)
STOP_AT = datetime(2026, 12, 8, 7, 50, tzinfo=UTC)
WORKER_ENV = ("LAB_WORKLOAD_ID", "LAB_WORKER_ID", "LAB_CONTROLLER_URL", "LAB_WORKER_TOKEN_FILE")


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
    svc.put_bundle(WID, [b"workload code"])
    assert svc.create(spec(**spec_kw))[0] == 201
    append(svc, {"g1": 1, "g2": 1} if groups is None else groups)
    return Rig(w, svc, clock)


def env_of(manifest: dict[str, Any]) -> dict[str, str]:
    c = manifest["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e.get("value") for e in c["env"]}


def seg(jid: str, n: int = 1) -> str:
    return segment_job_name(jid, n, None)  # the workload has no project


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
    r.tick(T0 + timedelta(seconds=200))  # past the lease TTL and the record's grace
    it = r.item("g1/p0")
    assert it["state"] == "queued" and it["fenced"] and it["history"][0]["outcome"] == "lost"
    rec = r.w.store.record(w1)
    assert rec.state == JobState.failed and rec.end_reason == "pod lost: failed"
    assert rec.active_job == name  # its delete got no answer: not released, so not gone
    r.tick(T0 + timedelta(seconds=230))
    assert r.workers() == [w1] and r.item("g1/p0")["fenced"]  # held while its pods may live
    del r.w.kube.delete_errors[name]
    r.tick(T0 + timedelta(seconds=260))  # the release is confirmed: the worker job is gone
    assert r.w.store.record(w1).active_job is None and r.workers() == [w1]
    r.tick(T0 + timedelta(seconds=290))  # the pass sees it gone: the fence clears
    assert not r.item("g1/p0")["fenced"]
    s = r.tick(T0 + timedelta(seconds=320))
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
