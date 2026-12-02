"""Operator commands: setup, window set/show, controller wiring, gc. Fakes only — no cluster."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import lab.cli as cli
from lab.core import LabError
from lab.models import JobState
from lab.openshift import admin
from lab.openshift.client import ControllerUnavailable
from lab.openshift.objects import OcpSettings, namespace_objects
from lab.openshift.state import VolumeStore
from fakes.fake_kube import FakeKube

NS = "lab-ns"
JOB_A = "20261201-101500-a1b2c3"
JOB_B = "20261201-111500-b2c3d4"
JOB_C = "20261201-121500-c3d4e5"
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)  # Wednesday noon UTC


class FakeAdminOps:
    """An in-memory namespace: create-if-absent, patch, and what setup reads back."""

    def __init__(self, *, default_sc: tuple[str, str] | None = None) -> None:
        self.objs: dict[tuple[str, str], dict[str, Any]] = {}
        self.log: list[tuple[str, str, str]] = []  # (verb, kind, name)
        self.default_sc = default_sc
        self.pvc: dict[str, str | None] | None = None

    def create(self, obj: dict[str, Any]) -> bool:
        key = (obj["kind"], obj["metadata"]["name"])
        if key in self.objs:
            self.log.append(("conflict", *key))
            return False
        self.objs[key] = json.loads(json.dumps(obj))
        self.log.append(("create", *key))
        return True

    def patch(self, obj: dict[str, Any]) -> None:
        key = (obj["kind"], obj["metadata"]["name"])
        self.log.append(("patch", *key))
        self.objs[key] = json.loads(json.dumps(obj))

    def read_pvc(self, name: str) -> dict[str, str | None] | None:
        return self.pvc

    def default_storage_class(self) -> tuple[str, str] | None:
        return self.default_sc

    def read_configmap(self, name: str) -> dict[str, str] | None:
        obj = self.objs.get(("ConfigMap", name))
        return None if obj is None else dict(obj.get("data") or {})

    def apply_configmap(self, name: str, data: dict[str, str]) -> str:
        existed = ("ConfigMap", name) in self.objs
        self.objs[("ConfigMap", name)] = {"kind": "ConfigMap", "metadata": {"name": name},
                                          "data": dict(data)}
        return "patched" if existed else "created"


def settings(**kw: Any) -> OcpSettings:
    base: dict[str, Any] = {"namespace": NS, "storage_class": "cephfs",
                            "lab_spec": "laboratory @ x"}
    return OcpSettings(**{**base, **kw})


def token_of(ops: FakeAdminOps) -> str:
    return str(ops.objs[("Secret", "lab-controller-token")]["stringData"]["token"])


# ------------------------------------------------------------------ setup


def test_setup_is_idempotent_and_never_rotates_token() -> None:
    ops = FakeAdminOps()
    first = admin.setup(ops, settings(), size="300Gi", health=lambda: {"ok": True})
    assert first["controller"] == "ready" and first["namespace"] == NS
    assert "Secret/lab-controller-token" in first["applied"] and first["kept"] == []
    tok = token_of(ops)
    assert tok and tok not in json.dumps(first)
    ops.objs[("ConfigMap", "lab-cancel")]["data"] = {"20261201-101500-a1b2c3": "x"}
    ops.log.clear()

    second = admin.setup(ops, settings(), size="300Gi", health=lambda: {"ok": True})
    assert token_of(ops) == tok  # never rotated
    assert ops.objs[("ConfigMap", "lab-cancel")]["data"] == {"20261201-101500-a1b2c3": "x"}
    assert ("lab-schedule" not in {n for _, n in ops.objs})
    assert {"Secret/lab-controller-token", "ConfigMap/lab-cancel",
            "PersistentVolumeClaim/lab-data"} == set(second["kept"])
    patched = {(k, n) for v, k, n in ops.log if v == "patch"}
    assert ("Deployment", "lab-controller") in patched and ("ConfigMap", "lab-wrapper") in patched
    assert not {k for k, _ in patched} & {"Secret", "PersistentVolumeClaim"}
    assert first["applied"] and "Deployment/lab-controller" in second["applied"]
    assert "300Gi" in json.dumps(ops.objs[("PersistentVolumeClaim", "lab-data")])


def test_setup_reports_pvc_mismatch_without_touching_it() -> None:
    ops = FakeAdminOps()
    admin.setup(ops, settings(), size="200Gi")
    ops.pvc = {"storage_class": "other", "size": "50Gi"}
    out = admin.setup(ops, settings(), size="200Gi")
    assert any("immutable" in w for w in out["warnings"])
    assert ("patch", "PersistentVolumeClaim", "lab-data") not in ops.log


def test_setup_refuses_without_rwx_storage_class() -> None:
    bare = OcpSettings(namespace=NS, lab_spec="x")
    for default in (None, ("gp3", "ebs.csi.aws.com")):
        ops = FakeAdminOps(default_sc=default)
        with pytest.raises(LabError, match="--storage-class"):
            admin.setup(ops, bare, size="200Gi")
        assert ops.objs == {}  # nothing was created
    ops = FakeAdminOps(default_sc=("ocs-cephfs", "openshift-storage.cephfs.csi.ceph.com"))
    admin.setup(ops, bare, size="200Gi")
    pvc = ops.objs[("PersistentVolumeClaim", "lab-data")]
    assert pvc["spec"]["storageClassName"] == "ocs-cephfs"


def test_setup_waits_for_health_then_reports_not_ready() -> None:
    ops = FakeAdminOps()
    clock = [0.0]
    calls = []

    def health() -> dict[str, Any]:
        calls.append(clock[0])
        raise ControllerUnavailable("starting")

    def sleep(s: float) -> None:
        clock[0] += s

    out = admin.setup(ops, settings(), size="200Gi", health=health, health_timeout_s=20,
                      poll_s=5, sleep=sleep, clock=lambda: clock[0])
    assert out["controller"] == "not ready" and len(calls) >= 4

    n = [0]

    def eventually() -> dict[str, Any]:
        n[0] += 1
        if n[0] < 3:
            raise ControllerUnavailable("starting")
        return {"ok": True}

    out = admin.setup(ops, settings(), size="200Gi", health=eventually, health_timeout_s=60,
                      poll_s=1, sleep=sleep, clock=lambda: clock[0])
    assert out["controller"] == "ready" and n[0] == 3


def test_setup_lab_wheel_ships_a_configmap_and_sets_the_spec(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAB_OCP_LAB_SPEC", raising=False)
    wheel = tmp_path / "laboratory-0.14.0-py3-none-any.whl"
    wheel.write_bytes(b"PK\x03\x04wheel")
    ops = FakeAdminOps()
    out = admin.setup(ops, settings(), size="200Gi", lab_wheel=wheel)
    assert "ConfigMap/lab-wheel" in out["applied"]
    cm = ops.objs[("ConfigMap", "lab-wheel")]
    assert set(cm["binaryData"]) == {wheel.name}
    dep = ops.objs[("Deployment", "lab-controller")]["spec"]["template"]["spec"]
    c = dep["containers"][0]
    env = {e["name"]: e.get("value") for e in c["env"]}
    assert env["LAB_OCP_LAB_SPEC"] == f"laboratory[openshift] @ file:///lab-wheel/{wheel.name}"
    assert {"name": "lab-wheel", "mountPath": "/lab-wheel", "readOnly": True} in c["volumeMounts"]
    assert any(v.get("configMap", {}).get("name") == "lab-wheel" for v in dep["volumes"])

    # An explicit LAB_OCP_LAB_SPEC wins (the caller put it in the settings).
    monkeypatch.setenv("LAB_OCP_LAB_SPEC", "laboratory @ git+https://x@v9")
    ops2 = FakeAdminOps()
    admin.setup(ops2, settings(lab_spec="laboratory @ git+https://x@v9"), size="1Gi",
                lab_wheel=wheel)
    d2 = ops2.objs[("Deployment", "lab-controller")]["spec"]["template"]["spec"]
    env2 = {e["name"]: e.get("value") for e in d2["containers"][0]["env"]}
    assert env2["LAB_OCP_LAB_SPEC"] == "laboratory @ git+https://x@v9"


def test_setup_refuses_an_oversized_wheel(tmp_path: Path) -> None:
    wheel = tmp_path / "big-1-py3-none-any.whl"
    wheel.write_bytes(b"x" * (900 * 1024 + 1))
    ops = FakeAdminOps()
    with pytest.raises(LabError, match="900 KiB"):
        admin.setup(ops, settings(), size="200Gi", lab_wheel=wheel)
    assert ops.objs == {}


def test_namespace_objects_wheel_is_optional() -> None:
    plain = namespace_objects(settings(), token="t", wrapper_source="")
    assert "lab-wheel" not in {o["metadata"]["name"] for o in plain}
    with_wheel = namespace_objects(settings(), token="t", wrapper_source="",
                                   lab_wheel=("a-1-py3-none-any.whl", b"\x00\x01"))
    cm = [o for o in with_wheel if o["metadata"]["name"] == "lab-wheel"][0]
    assert cm["binaryData"] == {"a-1-py3-none-any.whl": "AAE="}


# ------------------------------------------------------------------ windows


def test_window_set_requires_gpus() -> None:
    res = CliRunner().invoke(cli.app, ["openshift", "window", "set", "20:00-08:00",
                                       "--tz", "Europe/Berlin"])
    assert res.exit_code == 2
    assert "--gpus" in res.output
    with pytest.raises(LabError, match="--gpus"):
        admin.set_window(FakeAdminOps(), NS, ranges="20:00-08:00", tz="UTC", gpus=None)


def test_window_set_writes_configmap_and_reports_next_open() -> None:
    ops = FakeAdminOps()
    out = admin.set_window(ops, NS, ranges="20:00-08:00", tz="UTC", gpus="h100=4,A100=2",
                           grace="15m", now=lambda: NOW)
    assert ops.read_configmap("lab-schedule") == {
        "tz": "UTC", "windows": "20:00-08:00", "gpu_caps": "H100=4,A100=2", "grace_s": "900"}
    assert out["open_now"] is False
    assert out["next_open"] == "2026-12-02T20:00:00+00:00"
    assert out["next_close"] == "2026-12-03T08:00:00+00:00"
    assert out["schedule"]["gpu_caps"] == {"H100": 4, "A100": 2}

    inside = admin.set_window(ops, NS, ranges="20:00-08:00", tz="UTC", gpus="H100=4",
                              now=lambda: datetime(2026, 12, 2, 22, 0, tzinfo=UTC))
    assert inside["open_now"] is True and inside["next_close"] == "2026-12-03T08:00:00+00:00"
    assert ops.read_configmap("lab-schedule")["grace_s"] == "600"


@pytest.mark.parametrize("kw", [
    dict(ranges="25:00-08:00", tz="UTC", gpus="H100=4"),
    dict(ranges="20:00-08:00", tz="Mars/Base", gpus="H100=4"),
    dict(ranges="20:00-08:00", tz="UTC", gpus="H100"),
    dict(ranges="20:00-08:00", tz="UTC", gpus="H100=4", grace="soon"),
    dict(ranges="", tz="UTC", gpus="H100=4"),
])
def test_window_set_rejects_bad_input_and_writes_nothing(kw: dict[str, Any]) -> None:
    ops = FakeAdminOps()
    with pytest.raises(LabError):
        admin.set_window(ops, NS, **kw)
    assert ops.objs == {}


class FakeSchedClient:
    def __init__(self, in_use: dict[str, int] | None, fail: bool = False) -> None:
        self.in_use, self.fail = in_use, fail

    def schedule(self) -> dict[str, Any]:
        if self.fail:
            raise ControllerUnavailable("down")
        return {"gpus_in_use": self.in_use}


def test_window_show_reads_the_configmap_and_the_controller() -> None:
    ops = FakeAdminOps()
    assert admin.show_window(ops, NS, None, now=lambda: NOW)["schedule"] is None
    admin.set_window(ops, NS, ranges="20:00-08:00", tz="UTC", gpus="H100=4", now=lambda: NOW)
    shown = admin.show_window(ops, NS, FakeSchedClient({"H100": 2}), now=lambda: NOW)
    assert shown["gpus_in_use"] == {"H100": 2} and shown["open_now"] is False
    assert shown["next_open"] == "2026-12-02T20:00:00+00:00"
    down = admin.show_window(ops, NS, FakeSchedClient(None, fail=True), now=lambda: NOW)
    assert down["gpus_in_use"] is None and down["schedule"]["tz"] == "UTC"


# ------------------------------------------------------------------ controller wiring


def _get(url: str, token: str | None) -> int:
    req = urllib.request.Request(url, headers={"X-Lab-Token": token} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_build_controller_refuses_without_token(tmp_path: Path) -> None:
    with pytest.raises(LabError, match="LAB_OCP_TOKEN"):
        admin.build_controller(NS, kube=FakeKube(), environ={"LAB_OCP_DATA": str(tmp_path)})


def test_build_controller_serves_the_store_with_the_token(tmp_path: Path) -> None:
    kube = FakeKube()
    kube.configmaps["lab-schedule"] = {"tz": "UTC", "windows": "20:00-08:00",
                                       "gpu_caps": "H100=4", "grace_s": "600"}
    controller, server = admin.build_controller(
        NS, kube=kube, environ={"LAB_OCP_TOKEN": "tok-123", "LAB_OCP_DATA": str(tmp_path)},
        port=0, host="127.0.0.1")
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        assert _get(base + "/healthz", None) == 200
        assert _get(base + "/v1/schedule", None) == 401
        assert _get(base + "/v1/schedule", "tok-123") == 200
        assert isinstance(controller.store, VolumeStore) and controller.store.root == tmp_path
    finally:
        server.shutdown()
        server.server_close()


def test_controller_cli_refuses_without_token(monkeypatch: pytest.MonkeyPatch,
                                              tmp_path: Path) -> None:
    monkeypatch.delenv("LAB_OCP_TOKEN", raising=False)
    monkeypatch.setattr(cli, "_ocp_real_kube", lambda ns: FakeKube())
    res = CliRunner().invoke(cli.app, ["openshift", "controller", "--namespace", NS])
    assert res.exit_code == 2 and "LAB_OCP_TOKEN" in res.output


# ------------------------------------------------------------------ gc


class FakeGcClient:
    def __init__(self) -> None:
        self.rows = [
            {"job_id": JOB_A, "state": "succeeded", "terminal_at": "x", "bytes": 1000},
            {"job_id": JOB_B, "state": "running", "terminal_at": None, "bytes": 5},
            {"job_id": JOB_C, "state": "failed", "terminal_at": "x", "bytes": 24},
        ]
        self.deleted: list[str] = []
        self.refuse: set[str] = set()

    def list_jobs(self) -> list[dict[str, Any]]:
        return list(self.rows)

    def delete_job(self, job_id: str) -> None:
        if job_id in self.refuse:
            raise LabError("HTTP 409: job is running")
        self.deleted.append(job_id)


def test_gc_refuses_without_tty_or_yes() -> None:
    c = FakeGcClient()
    out = admin.gc(c, yes=False, is_tty=lambda: False, confirm=lambda q: True)
    assert out["aborted"] and out["reason"] == "no tty" and c.deleted == []
    assert [r["job_id"] for r in out["would_delete"]] == [JOB_A, JOB_C]  # never the running one


def test_gc_cli_exits_4_without_tty_or_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    c = FakeGcClient()
    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: c)
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: (None, NS))
    monkeypatch.setattr(cli, "_stdin_is_a_tty", lambda: False)
    res = CliRunner().invoke(cli.app, ["openshift", "gc"])
    assert res.exit_code == 4 and c.deleted == []
    assert json.loads(res.stdout)["aborted"] is True
    res = CliRunner().invoke(cli.app, ["openshift", "gc", "--yes"])
    assert res.exit_code == 0 and c.deleted == [JOB_A, JOB_C]


def test_gc_confirms_and_declines() -> None:
    c = FakeGcClient()
    out = admin.gc(c, yes=False, is_tty=lambda: True, confirm=lambda q: False)
    assert out["reason"] == "declined" and c.deleted == []
    out = admin.gc(c, yes=False, is_tty=lambda: True, confirm=lambda q: True)
    assert out["deleted"] == [JOB_A, JOB_C] and out["freed_bytes"] == 1024


def test_gc_reports_a_refused_delete() -> None:
    c = FakeGcClient()
    c.refuse.add(JOB_A)
    out = admin.gc(c, yes=True, is_tty=lambda: False, confirm=lambda q: True)
    assert out["deleted"] == [JOB_C] and out["failed"][0]["job_id"] == JOB_A


def test_gc_with_nothing_terminal_deletes_nothing() -> None:
    c = FakeGcClient()
    c.rows = [c.rows[1]]
    assert admin.gc(c, yes=False, is_tty=lambda: False, confirm=lambda q: True) == {
        "deleted": [], "failed": [], "freed_bytes": 0}


# ------------------------------------------------------------------ client routes


class _Resp:
    def __init__(self, status: int, data: bytes) -> None:
        self.status, self.data = status, data

    def release_conn(self) -> None: ...


def test_controller_client_list_and_delete_routes() -> None:
    from lab.openshift.client import ControllerClient

    seen: list[tuple[str, str]] = []

    class Api:
        def call_api(self, path: str, method: str, **kw: Any) -> _Resp:
            seen.append((method, path))
            return _Resp(200, b'[{"job_id": "j"}]') if method == "GET" else _Resp(204, b"")

    c = ControllerClient(Api(), NS, "t")
    assert c.list_jobs() == [{"job_id": "j"}]
    c.delete_job(JOB_A)
    assert seen[0][0] == "GET" and seen[0][1].endswith("/proxy/v1/jobs")
    assert seen[1][0] == "DELETE" and seen[1][1].endswith(f"/proxy/v1/jobs/{JOB_A}")


def test_job_state_values_are_what_gc_treats_as_terminal() -> None:
    from lab.openshift.state import TERMINAL

    assert {s.value for s in TERMINAL} == {"succeeded", "failed", "cancelled", "timed_out",
                                           "preempted"}
    assert JobState.running not in TERMINAL
