"""Operator commands: setup, window set/show, controller wiring, gc. Fakes only — no cluster."""

from __future__ import annotations

import json
import re
import os
import shutil
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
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
from lab.openshift.kube import KubeError
from lab.openshift.state import VolumeStore
from fakes.fake_kube import APPLIED_AT, FakeControllerCluster, FakeKube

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
        self.sc_error: KubeError | None = None
        self.cluster = FakeControllerCluster()  # what setup watches while it waits (F18)
        # (kind, name) -> whether that PriorityClass/RuntimeClass exists (None: unreadable)
        self.classes: dict[tuple[str, str], bool | None] = {}
        # (kind, name) -> the error create raises, whether or not the object exists
        self.create_errors: dict[tuple[str, str], KubeError] = {}

    def controller_view(self, template_hash: str | None) -> Any:
        return self.cluster.controller_view(template_hash)

    def controller_log_tail(self, pod: str, *, lines: int, previous: bool) -> list[str] | None:
        return self.cluster.controller_log_tail(pod, lines=lines, previous=previous)

    def create(self, obj: dict[str, Any]) -> bool:
        key = (obj["kind"], obj["metadata"]["name"])
        if key in self.create_errors:
            self.log.append(("refused", *key))
            raise self.create_errors[key]
        if key in self.objs:
            self.log.append(("conflict", *key))
            return False
        self.objs[key] = json.loads(json.dumps(obj))
        self.log.append(("create", *key))
        return True

    def exists(self, kind: str, name: str) -> bool | None:
        return (kind, name) in self.objs

    def patch(self, obj: dict[str, Any]) -> None:
        key = (obj["kind"], obj["metadata"]["name"])
        self.log.append(("patch", *key))
        self.objs[key] = json.loads(json.dumps(obj))

    def replace(self, obj: dict[str, Any]) -> None:
        key = (obj["kind"], obj["metadata"]["name"])
        self.log.append(("replace", *key))
        self.objs[key] = json.loads(json.dumps(obj))

    def delete_configmap(self, name: str) -> bool:
        self.log.append(("delete", "ConfigMap", name))
        return self.objs.pop(("ConfigMap", name), None) is not None

    def read_pvc(self, name: str) -> dict[str, str | None] | None:
        return self.pvc

    def cluster_class_exists(self, kind: str, name: str) -> bool | None:
        return self.classes.get((kind, name), True)

    def default_storage_class(self) -> tuple[str, str] | None:
        if self.sc_error is not None:
            raise self.sc_error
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
    assert ("ConfigMap", "lab-wrapper") in patched
    assert ("Deployment", "lab-controller") in {(k, n) for v, k, n in ops.log if v == "replace"}
    touched = {k for v, k, _ in ops.log if v in ("patch", "replace")}
    assert not touched & {"Secret", "PersistentVolumeClaim"}
    assert first["applied"] and "Deployment/lab-controller" in second["applied"]
    assert "300Gi" in json.dumps(ops.objs[("PersistentVolumeClaim", "lab-data")])


def test_setup_reports_pvc_mismatch_without_touching_it() -> None:
    ops = FakeAdminOps()
    admin.setup(ops, settings(), size="200Gi")
    ops.pvc = {"storage_class": "other", "size": "50Gi"}
    out = admin.setup(ops, settings(), size="200Gi")
    assert any("immutable" in w for w in out["warnings"])
    assert ("patch", "PersistentVolumeClaim", "lab-data") not in ops.log


QUOTA_403 = KubeError(403, 'persistentvolumeclaims "lab-data" is forbidden: exceeded quota: '
                      "storage, requested: requests.storage=200Gi, used: requests.storage=5Gi, "
                      "limited: requests.storage=80Gi", reason="Forbidden")


def test_setup_rerun_keeps_an_existing_claim_a_quota_refuses_to_create() -> None:
    ops = FakeAdminOps()
    admin.setup(ops, settings(), size="5Gi")
    ops.pvc = {"storage_class": "cephfs", "size": "5Gi"}
    ops.create_errors[("PersistentVolumeClaim", "lab-data")] = QUOTA_403
    ops.log.clear()
    out = admin.setup(ops, settings(), size="200Gi")
    assert "PersistentVolumeClaim/lab-data" in out["kept"]
    assert any("immutable" in w and "'5Gi'" in w for w in out["warnings"])
    assert not {v for v, k, _ in ops.log if k == "PersistentVolumeClaim"} - {"refused"}


def test_setup_rerun_keeps_an_existing_secret_a_count_quota_refuses_to_create() -> None:
    ops = FakeAdminOps()
    admin.setup(ops, settings())
    tok = token_of(ops)
    ops.create_errors[("Secret", "lab-controller-token")] = KubeError(
        403, "exceeded quota: count/secrets", reason="Forbidden")
    out = admin.setup(ops, settings())
    assert "Secret/lab-controller-token" in out["kept"] and token_of(ops) == tok


def test_setup_still_fails_on_a_403_for_an_object_that_does_not_exist() -> None:
    ops = FakeAdminOps()
    ops.create_errors[("PersistentVolumeClaim", "lab-data")] = QUOTA_403
    with pytest.raises(KubeError, match="exceeded quota"):
        admin.setup(ops, settings(), size="200Gi")


def test_setup_cli_turns_a_kube_error_into_one_stderr_line(
        monkeypatch: pytest.MonkeyPatch) -> None:
    ops = FakeAdminOps()
    ops.create_errors[("PersistentVolumeClaim", "lab-data")] = QUOTA_403
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: ("ocp", NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: "api.cluster.invalid:6443")
    monkeypatch.setattr(cli, "_ocp_ops", lambda ns, ctx: ops)
    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: _HealthyClient())
    res = CliRunner().invoke(cli.app, ["openshift", "setup", "--storage-class", "cephfs"])
    assert res.exit_code == 2, res.output
    assert "Traceback" not in res.output and isinstance(res.exception, SystemExit)
    assert json.loads(res.stdout)["error"].startswith("HTTP 403")
    err = [ln for ln in res.stderr.splitlines() if ln.startswith("error:")]
    assert len(err) == 1 and "exceeded quota" in err[0]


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


def test_a_rerun_without_a_storage_class_keeps_the_existing_claims() -> None:
    """final2 M12: the upgrade notes say "re-run setup" -- and a re-run without
    ``--storage-class`` refused (exit 2) when the cluster default is not RWX, though lab-data
    exists and is Bound. It takes the claim's own class now (which cannot change anyway)."""
    bare = OcpSettings(namespace=NS, lab_spec="x")
    ops = FakeAdminOps(default_sc=("gp3", "ebs.csi.aws.com"))
    admin.setup(ops, bare.model_copy(update={"storage_class": "nfs-rwx"}), size="200Gi")
    ops.pvc = {"storage_class": "nfs-rwx", "size": "200Gi"}  # made, and bound, by that setup
    out = admin.setup(ops, bare, size="200Gi")
    assert "warnings" not in out  # the claim matches what was rendered: nothing to say
    assert "PersistentVolumeClaim/lab-data" in out["kept"]
    assert deployment_env(ops)["LAB_OCP_STORAGE_CLASS"] == "nfs-rwx"
    ops.pvc = None  # no claim yet (or it cannot be read): decided as a first setup is
    with pytest.raises(LabError, match="--storage-class"):
        admin.setup(FakeAdminOps(default_sc=("gp3", "ebs.csi.aws.com")), bare, size="200Gi")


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
    monkeypatch.setenv("LAB_OCP_LAB_SPEC", "laboratory @ git+https://github.invalid/o/laboratory@v9")
    ops2 = FakeAdminOps()
    admin.setup(ops2, settings(lab_spec="laboratory @ git+https://github.invalid/o/laboratory@v9"), size="1Gi",
                lab_wheel=wheel)
    d2 = ops2.objs[("Deployment", "lab-controller")]["spec"]["template"]["spec"]
    env2 = {e["name"]: e.get("value") for e in d2["containers"][0]["env"]}
    assert env2["LAB_OCP_LAB_SPEC"] == "laboratory @ git+https://github.invalid/o/laboratory@v9"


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
    # Typer forces color under GITHUB_ACTIONS/FORCE_COLOR and its highlighter splits an option
    # name ("\x1b[1;36m-\x1b[0m\x1b[1;36m-gpus"), so match the text with the escapes removed.
    assert "--gpus" in re.sub(r"\x1b\[[0-9;]*m", "", res.output)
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
    assert shown["schedule_error"] is None and down["schedule_error"] is None


class _UnreadableSchedule:
    """A controller at this version whose own read of the schedule fails (F19's 200 + error)."""

    def __init__(self, error: str) -> None:
        self.error = error

    def schedule(self) -> dict[str, Any]:
        return {"schedule": None, "schedule_error": self.error, "open": None,
                "next_open": None, "gpus_in_use": {"H100": 1}}

    def healthz(self) -> dict[str, Any]:
        return {"ok": True}


def test_window_show_says_when_the_controller_cannot_use_the_schedule(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Task 27 M5: the laptop reads a good lab-schedule, but the controller cannot (its API
    calls failing, or an older controller's parser): `window show` used to print the schedule
    as if all were well. It now carries the controller's `schedule_error` (masked again) and
    warns on stderr -- the controller starts and stops nothing meanwhile."""
    secret = "ghp_" + "A1b2C3d4" * 5
    error = (f"schedule unreadable: Unable to connect to proxy http://bob:{secret}@proxy.invalid "
             "(403)")
    ops = FakeAdminOps()
    admin.set_window(ops, NS, ranges="20:00-08:00", tz="UTC", gpus="H100=4", now=lambda: NOW)
    shown = admin.show_window(ops, NS, _UnreadableSchedule(error), now=lambda: NOW)
    assert shown["schedule"]["tz"] == "UTC" and shown["gpus_in_use"] == {"H100": 1}
    assert shown["schedule_error"].startswith("schedule unreadable: Unable to connect to proxy")
    assert secret not in shown["schedule_error"]

    monkeypatch.setattr(cli, "_ocp_target", lambda ns: ("ocp", NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: "api.cluster.invalid:6443")
    monkeypatch.setattr(cli, "_ocp_ops", lambda ns, ctx: ops)
    monkeypatch.setattr(cli, "_ocp_controller_client",
                        lambda ns, ctx: _UnreadableSchedule(error))
    res = CliRunner().invoke(cli.app, ["openshift", "window", "show"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout)["schedule_error"] == shown["schedule_error"]
    [warning] = [line for line in res.stderr.splitlines() if line.startswith("warning:")]
    assert warning.startswith("warning: the controller cannot use the schedule: schedule "
                              "unreadable: Unable to connect to proxy")
    assert "starts and stops nothing" in warning and secret not in res.output


class FakeListClient:
    def __init__(self, rows: list[dict[str, Any]] | None) -> None:
        self.rows = rows

    def list_jobs(self, *, sizes: bool = False, timeout: float = 60.0) -> list[dict[str, Any]]:
        if self.rows is None:
            raise ControllerUnavailable("down")
        return list(self.rows)


def test_window_set_lists_running_segments_that_keep_a_later_close(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """M3: a segment's pod close (the wrapper's) and its deadlines are fixed when it starts.
    Shortening the window under it is enforced by the controller alone, so `window set` names
    every running segment whose fixed close is later than the new one."""
    ops = FakeAdminOps()
    at = datetime(2026, 12, 2, 22, 0, tzinfo=UTC)
    rows = [
        {"job_id": JOB_A, "state": "running", "active_close_at": "2026-12-03T08:00:00+00:00"},
        {"job_id": JOB_B, "state": "running", "active_close_at": "2026-12-03T01:00:00+00:00"},
        {"job_id": JOB_C, "state": "paused", "active_close_at": None},
    ]
    out = admin.set_window(ops, NS, ranges="20:00-02:00", tz="UTC", gpus="H100=4",
                           now=lambda: at, client=FakeListClient(rows))
    assert out["segments_past_new_close"] == [
        {"job_id": JOB_A, "segment_close_at": "2026-12-03T08:00:00+00:00",
         "new_close_at": "2026-12-03T02:00:00+00:00"}]
    closed = admin.set_window(ops, NS, ranges="06:00-07:00", tz="UTC", gpus="H100=4",
                              now=lambda: at, client=FakeListClient(rows))
    assert [x["job_id"] for x in closed["segments_past_new_close"]] == [JOB_A, JOB_B]
    assert closed["segments_past_new_close"][0]["new_close_at"] == at.isoformat()
    down = admin.set_window(ops, NS, ranges="20:00-02:00", tz="UTC", gpus="H100=4",
                            now=lambda: at, client=FakeListClient(None))
    assert down["segments_past_new_close"] is None  # unknown, never "none"
    # final2 M1: a controller older than `active_close_at` cannot say -- unknown, not "none"
    older = [{k: v for k, v in r.items() if k != "active_close_at"} for r in rows]
    assert admin.set_window(ops, NS, ranges="20:00-02:00", tz="UTC", gpus="H100=4",
                            now=lambda: at, client=FakeListClient(older)
                            )["segments_past_new_close"] is None
    assert admin.set_window(ops, NS, ranges="20:00-02:00", tz="UTC", gpus="H100=4",
                            now=lambda: at, client=FakeListClient([])
                            )["segments_past_new_close"] == []  # nothing listed: none
    assert "segments_past_new_close" not in admin.set_window(
        ops, NS, ranges="20:00-02:00", tz="UTC", gpus="H100=4", now=lambda: at)


def test_window_set_warns_about_ranges_too_short_to_start_anything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F8b (live): a 7-minute window with a 60 s grace was accepted silently, and no job could
    ever start in it (the minimum slice is grace + 10 min). Each such range is a warning in the
    JSON and on stderr; the schedule is still written (the operator may mean it)."""
    ops = FakeAdminOps()
    out = admin.set_window(ops, NS, ranges="20:00-20:07, 22:00-23:00", tz="UTC", gpus="H100=1",
                           grace="60s", now=lambda: NOW)
    [w] = out["warnings"]
    assert "20:00-20:07" in w and "11 min" in w and "no job can start" in w
    assert ops.read_configmap("lab-schedule")["windows"] == "20:00-20:07, 22:00-23:00"
    fine = admin.set_window(ops, NS, ranges="20:00-08:00", tz="UTC", gpus="H100=1",
                            now=lambda: NOW)
    assert "warnings" not in fine

    monkeypatch.setattr(cli, "_ocp_target", lambda ns: ("ocp", NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: "")
    monkeypatch.setattr(cli, "_ocp_ops", lambda ns, ctx: ops)
    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: FakeListClient([]))
    res = CliRunner().invoke(cli.app, ["openshift", "window", "set", "20:00-20:07", "--tz", "UTC",
                                       "--gpus", "H100=1", "--grace", "60s"])
    assert res.exit_code == 0, res.output
    assert len(json.loads(res.stdout)["warnings"]) == 1
    assert "warning: window range 20:00-20:07" in res.stderr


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


def test_build_controller_serves_the_controllers_failing_ticks(tmp_path: Path) -> None:
    """F16, wired end to end: the real controller's ticks that cannot read the schedule show on
    its /healthz, which stays 200."""
    kube = FakeKube()
    kube.configmap_errors["lab-schedule"] = KubeError(None, "no answer: Unable to connect to proxy")
    controller, server = admin.build_controller(
        NS, kube=kube, environ={"LAB_OCP_TOKEN": "tok-123", "LAB_OCP_DATA": str(tmp_path)},
        port=0, host="127.0.0.1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        t0 = datetime.now(UTC)
        for n in range(3):
            controller.tick(t0 + timedelta(seconds=n))
        url = f"http://127.0.0.1:{server.server_address[1]}/healthz"
        with urllib.request.urlopen(url, timeout=10) as resp:
            assert resp.status == 200
            body = json.loads(resp.read())
        assert body["consecutive_failed_ticks"] == 3
        assert body["last_tick_error"] == ("schedule unreadable: nothing started or stopped this "
                                           "tick: no answer: Unable to connect to proxy")
    finally:
        server.shutdown()
        server.server_close()


def test_controller_cli_refuses_without_token(monkeypatch: pytest.MonkeyPatch,
                                              tmp_path: Path) -> None:
    monkeypatch.delenv("LAB_OCP_TOKEN", raising=False)
    monkeypatch.setattr(cli, "_ocp_real_kube", lambda ns: FakeKube())
    res = CliRunner().invoke(cli.app, ["openshift", "controller", "--namespace", NS])
    assert res.exit_code == 2 and "LAB_OCP_TOKEN" in res.output


# ------------------------------------------------------------------ F18: an unwritable volume

UNWRITABLE_HINT = ("the RWX volume must be writable by the pod's UID/GID 0 — see the guide's "
                   "storage section")


def test_controller_refuses_a_volume_it_cannot_write(tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """F18: a random OpenShift UID on an NFS export owned by someone else. The controller says
    so in one line (the errno, the remedy, its uid/gid) and exits 2, instead of failing later
    on its first job with a traceback; the CLI repeats the line last, on stderr (the pod log's
    tail is what `lab openshift setup` shows)."""
    import errno
    import os

    def refused(self: Path, data: bytes) -> int:
        raise PermissionError(errno.EACCES, "Permission denied", str(self))

    monkeypatch.setattr(Path, "write_bytes", refused)
    want = (f"cannot write to {tmp_path} (EACCES: Permission denied): {UNWRITABLE_HINT} "
            f"(uid {os.getuid()}, gid {os.getgid()})")
    with pytest.raises(LabError) as e:
        admin.build_controller(NS, kube=FakeKube(),
                               environ={"LAB_OCP_TOKEN": "tok", "LAB_OCP_DATA": str(tmp_path)})
    assert str(e.value) == want

    monkeypatch.setenv("LAB_OCP_TOKEN", "tok")
    monkeypatch.setenv("LAB_OCP_DATA", str(tmp_path))
    monkeypatch.setattr(cli, "_ocp_real_kube", lambda ns: FakeKube())
    res = CliRunner().invoke(cli.app, ["openshift", "controller", "--namespace", NS])
    assert res.exit_code == 2
    assert res.stderr.strip().splitlines()[-1] == f"lab-controller: {want}"
    assert json.loads(res.stdout)["error"] == want


@pytest.mark.parametrize("name, text", [
    ("EIO", "Input/output error"), ("ESTALE", "Stale file handle"),
    ("EROFS", "Read-only file system"), ("ENOSPC", "No space left on device")])
def test_a_volume_error_that_is_no_permission_problem_never_claims_ownership(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, text: str) -> None:
    """Task 27 M1: a soft NFS mount's EIO/ESTALE, a read-only or full volume. No UID/GID fix
    cures those, so the line says the volume is not usable, with the errno -- never the
    ownership advice (the controller retries on its next restart)."""
    import errno

    def failing(self: Path, data: bytes) -> int:
        raise OSError(getattr(errno, name), text, str(self))

    monkeypatch.setattr(Path, "write_bytes", failing)
    with pytest.raises(LabError) as e:
        admin.require_writable(tmp_path)
    assert str(e.value) == (f"cannot write to {tmp_path}: the volume is not usable ({name}: "
                            f"{text}) — see the guide's storage section")
    assert "UID/GID" not in str(e.value) and "(uid " not in str(e.value)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="root writes through a read-only mode")
def test_controller_refuses_a_read_only_directory(tmp_path: Path) -> None:
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    try:
        with pytest.raises(LabError, match=r"^cannot write to .*/ro \(EACCES: Permission "
                                           r"denied\): the RWX volume must be writable"):
            admin.require_writable(ro)
        admin.require_writable(tmp_path / "fresh" / "dir")  # created, then writable: fine
        assert not list((tmp_path / "fresh" / "dir").iterdir())  # the probe is gone
    finally:
        ro.chmod(0o755)


def _controller_command() -> str:
    from lab.openshift.objects import namespace_objects as objs

    dep = [o for o in objs(settings(), token="t", wrapper_source="w") if o["kind"] == "Deployment"]
    [container] = dep[0]["spec"]["template"]["spec"]["containers"]
    assert container["command"][:2] == ["sh", "-c"]
    return str(container["command"][2])


def _k8s_expand(text: str, env: dict[str, str]) -> str:
    """Kubernetes' expansion of a container command (``third_party/forked/golang/expansion``):
    ``$$`` -> ``$``; ``$(NAME)`` -> the env var's value when it is one, else left as written."""
    out, i = [], 0
    while i < len(text):
        if text[i] == "$" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt == "$":
                out.append("$")
                i += 2
                continue
            if nxt == "(":
                end = text.find(")", i + 2)
                if end >= 0:
                    name = text[i + 2:end]
                    out.append(env[name] if name in env else f"$({name})")
                    i = end + 1
                    continue
            out.append("$")
            i += 1
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def test_the_controllers_command_checks_its_volume_before_installing() -> None:
    """`uv tool install` writes its cache and tools to the volume first, so the controller's own
    check would never run: the container command checks the volume before anything else, and
    survives Kubernetes' own `$` expansion of a command unchanged."""
    from lab.openshift.objects import DATA_MOUNT, trust_volume_repos, write_check

    cmd = _controller_command()
    assert cmd.startswith(write_check(DATA_MOUNT) + "; " + trust_volume_repos()
                          + "; uv tool install ")
    env = {"LAB_OCP_LAB_SPEC": "x", "HOME": "/tmp/home", "UV_CACHE_DIR": "/lab-data/uv-cache"}
    assert _k8s_expand(cmd, env) == cmd


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_controller_trusts_the_volumes_git_repositories_before_installing(
        tmp_path: Path) -> None:
    """The default lab spec is a git+https URL, and uv clones it inside UV_CACHE_DIR on the
    volume. On a volume that shows every file as one fixed owner (an EFS access point) git
    refused that clone as "dubious ownership" and the controller crash-looped: v0.15.0's
    roll-forward on the sandbox. The command writes $HOME/.gitconfig trusting the volume's
    repositories before it installs; HOME need not exist yet, and a restarted container (same
    /tmp) writes it again unchanged."""
    import subprocess

    from lab.openshift.objects import trust_volume_repos

    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(tmp_path / "home"), XDG_CONFIG_HOME=str(tmp_path / "xdg"))
    for _ in range(2):
        r = subprocess.run(["sh", "-c", trust_volume_repos()], env=env, capture_output=True,
                           text=True, timeout=30)
        assert (r.returncode, r.stderr) == (0, "")
    got = subprocess.run(["git", "config", "--global", "--get-all", "safe.directory"], env=env,
                         capture_output=True, text=True, timeout=30)
    assert got.stdout.split() == ["*"]


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="root writes through a read-only mode")
def test_the_volume_check_says_why_in_one_line_and_exits_1(tmp_path: Path) -> None:
    """The check itself, run by `sh` against a read-only directory and a writable one."""
    import subprocess

    from lab.openshift.objects import write_check

    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    try:
        r = subprocess.run(["sh", "-c", write_check(str(ro)) + "; echo installing"],
                           capture_output=True, text=True, timeout=30)
    finally:
        ro.chmod(0o755)
    assert r.returncode == 1 and "installing" not in r.stdout
    *_, last = r.stderr.strip().splitlines()
    assert last.startswith(f"cannot write to {ro} (Permission denied): {UNWRITABLE_HINT} (uid ")
    assert "Permission denied" in r.stderr.splitlines()[0]  # the system's own words first
    ok = subprocess.run(["sh", "-c", write_check(str(tmp_path)) + "; echo installing"],
                        capture_output=True, text=True, timeout=30)
    assert (ok.returncode, ok.stdout, ok.stderr) == (0, "installing\n", "")
    assert list(tmp_path.iterdir()) == [ro]  # no probe left behind


@pytest.mark.parametrize("shell", [s for s in ("sh", "dash", "bash") if shutil.which(s)])
def test_the_volume_check_words_any_other_error_without_ownership(tmp_path: Path,
                                                                    shell: str) -> None:
    """Task 27 M1, in the shell check: an error that is not "Permission denied" (here the probe
    path is a directory: "Is a directory") says the volume is not usable, in the system's words,
    with no UID/GID advice."""
    import subprocess

    from lab.openshift.objects import write_check

    (tmp_path / ".lab-write-probe").mkdir()
    r = subprocess.run([shell, "-c", write_check(str(tmp_path)) + "; echo installing"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 1 and "installing" not in r.stdout
    *_, last = r.stderr.strip().splitlines()
    assert last == (f"cannot write to {tmp_path}: the volume is not usable (Is a directory) — "
                    "see the guide's storage section")


# ------------------------------------------------------------------ F18: why it is not ready

POD = "lab-controller-7d9f8-abcde"


def _wait(ops: FakeAdminOps, *, timeout: float = 300.0, poll: float = 5.0,
          health: Any = None) -> tuple[dict[str, Any], list[float]]:
    """Run setup against a controller that never answers (unless ``health`` does), on a fake
    clock: returns the report and the sleeps setup took (their sum is the time it waited)."""
    clock, sleeps = [0.0], []

    def sleep(s: float) -> None:
        sleeps.append(s)
        clock[0] += s

    def never() -> dict[str, Any]:
        raise ControllerUnavailable("reading the controller's health: no ready controller pod")

    out = admin.setup(ops, settings(), size="1Gi", health=health or never,
                      health_timeout_s=timeout, poll_s=poll, sleep=sleep,
                      clock=lambda: clock[0], wall=lambda: APPLIED_AT)
    return out, sleeps


def _problem_keys(problem: dict[str, Any]) -> set[str]:
    return set(problem)


PROBLEM_KEYS = {"reason", "message", "log_tail", "pod_phase", "container_state", "exit_code"}


@pytest.mark.parametrize("reason", sorted(admin.CANNOT_START - admin.TRANSIENT_CANNOT_START))
def test_setup_stops_at_once_when_the_controller_image_cannot_be_pulled_or_started(
        reason: str) -> None:
    """F18: an image the cluster cannot pull (no mirror, no pull secret) used to mean 5 silent
    minutes and "not ready". The first read that shows it ends the wait, naming the cluster's
    reason and message and what to check -- no sleep at all."""
    ops = FakeAdminOps()
    pulled = (f'Back-off pulling image "registry.mirror.invalid/uv@sha256:{"ab" * 32}": '
              "pull access denied")
    ops.cluster.cannot_start(reason, pulled)
    out, sleeps = _wait(ops)
    assert sleeps == []  # returned on the first read, long before the 300 s deadline
    p = out["controller_problem"]
    assert out["controller"] == "not ready" and _problem_keys(p) == PROBLEM_KEYS
    assert p["reason"] == "cannot_start"
    assert p["message"].startswith(
        f"the controller image cannot be pulled/started: {reason}: {pulled} (check LAB_OCP_IMAGE")
    assert "pull secret" in p["message"]
    assert (p["pod_phase"], p["container_state"], p["exit_code"]) == (
        "Pending", f"waiting: {reason}", None)
    assert p["log_tail"] == [] and ops.cluster.log_reads == []  # nothing ran: no log to read
    assert ops.cluster.view_reads[0] == admin._template_hash(  # asked about what it applied
        [o for o in ops.objs.values() if o["kind"] == "Deployment"])


def test_setup_shows_a_crash_loops_exit_code_and_its_masked_log_tail() -> None:
    """A controller that keeps exiting: its exit code and the last 20 lines of its log (the
    crashed instance's), masked (FR-J1) -- e.g. the volume it cannot write (item 4's line)."""
    ops = FakeAdminOps()
    ops.cluster.crash_loop(exit_code=1, restarts=4)
    secret = "Zk4" * 12
    lines = [f"Resolved {i} packages" for i in range(28)] + [
        f"error: GET https://bob:{secret}@pypi.mirror.invalid/simple/ refused",
        "cannot write to /lab-data (Permission denied): " + UNWRITABLE_HINT + " (uid 1000680000, "
        "gid 0)"]
    ops.cluster.logs[(POD, False)] = "\n".join(lines)
    out, sleeps = _wait(ops)
    p = out["controller_problem"]
    assert sleeps == [] and p["reason"] == "crash_loop" and p["exit_code"] == 1
    assert p["message"] == ("the controller keeps exiting: exit code 1, 4 restarts; the last "
                            "lines of its log say why")
    assert ops.cluster.log_reads == [(POD, admin.SETUP_LOG_TAIL, False)]
    assert len(p["log_tail"]) == 20 and p["log_tail"][0] == "Resolved 10 packages"
    assert p["log_tail"][-1].startswith("cannot write to /lab-data (Permission denied): the RWX "
                                        "volume must be writable by the pod's UID/GID 0")
    assert secret not in json.dumps(out) and "error: GET" in p["log_tail"][-2]
    assert p["container_state"] == ("waiting: CrashLoopBackOff; last terminated (Error, exit 1); "
                                    "4 restarts")


def test_a_crashed_controller_in_back_off_names_the_crash() -> None:
    ops = FakeAdminOps()
    ops.cluster.crash_loop(exit_code=137, restarts=2, reason="OOMKilled")
    ops.cluster.logs[(POD, False)] = "loading\nKilled"
    out, sleeps = _wait(ops)
    p = out["controller_problem"]
    assert sleeps == [] and p["reason"] == "crash_loop" and p["exit_code"] == 137
    assert "exit code 137 (OOMKilled), 2 restarts" in p["message"]
    assert ops.cluster.log_reads == [(POD, 20, False)] and p["log_tail"] == ["loading", "Killed"]


def test_a_ready_controller_with_past_restarts_is_never_a_crash_loop() -> None:
    """Task 27 review I1: a long-lived pod keeps its restart count and last termination for
    life. Ready and running, one failed health poll (a tunnel blip) used to read as a crash loop
    -- exit 5 with a stale log tail -- although the controller was fine."""
    ops = FakeAdminOps()
    ops.cluster.pod(phase="Running", running=True, ready=True, restarts=2,
                    last_terminated=("Error", 1), age_s=7 * 86400)
    answers = [False, True]  # the tunnel blips once, then the controller answers

    def health() -> dict[str, Any]:
        if not answers.pop(0):
            raise ControllerUnavailable("reading the controller's health: the tunnel closed")
        return {"ok": True}

    out, sleeps = _wait(ops, health=health)
    assert out["controller"] == "ready" and out["controller_problem"] is None
    assert sleeps == [5.0] and ops.cluster.log_reads == []
    assert admin.controller_finding(ops.cluster.controller_view(None)) is None


def test_a_huge_log_line_is_cut_before_it_is_masked_and_never_leaves_half_a_secret(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Task 27 M3: the log read is not preloaded, so one line can be megabytes: it is cut to a
    bound before masking (never masked whole), and the word that cut splits is dropped -- a
    secret cut in half no longer looks like one to the masker."""
    masked_lengths: list[int] = []
    real = admin.mask_text

    def recording(text: str) -> str:
        masked_lengths.append(len(text))
        return real(text)

    monkeypatch.setattr(admin, "mask_text", recording)
    secret = "Zk4" * 12
    # A long masked value first (it shrinks to a placeholder), then a URL whose password the
    # 2000-character bound cuts in half, then megabytes.
    line = ("password=" + "Q" * 1950 + f" https://bob:{secret}@pypi.mirror.invalid/simple/ "
            + "y" * 3_000_000)
    half = line[:2000]
    assert half.endswith(secret[:28]) and secret[:28] in real(half)[:500]  # the hazard
    ops = FakeAdminOps()
    ops.cluster.crash_loop()
    ops.cluster.logs[(POD, False)] = line
    out, _ = _wait(ops)
    [shown] = out["controller_problem"]["log_tail"]
    assert len(shown) <= 500 and max(masked_lengths) <= 2000
    assert shown.startswith("password=") and "https://bob:" not in shown
    assert secret[:6] not in json.dumps(out)


def test_the_container_state_is_masked() -> None:
    """Task 27 M4: built from kubelet reason codes today -- masked anyway."""
    secret = "ghp_" + "A1b2C3d4" * 5
    ops = FakeAdminOps()
    ops.cluster.pod(waiting=(f"Odd token={secret}", ""))
    out, _ = _wait(ops, timeout=10)
    assert out["controller_problem"]["container_state"].startswith("waiting: Odd token=")
    assert secret not in json.dumps(out)


def test_a_controller_that_runs_then_crashes_is_a_crash_loop_with_its_previous_log() -> None:
    """D11 (Task 28 review I2): running (not Ready) after two non-zero exits -- ``uv tool
    install`` against an unreachable index runs tens of seconds, then exits -- is caught running
    at most polls. Seen so on two sightings a minute apart, it is a crash loop, and its log tail
    is the *previous* instance's (the crash), not the current one that has just started."""
    ops = FakeAdminOps()
    ops.cluster.pod(phase="Running", running=True, restarts=2,
                    last_terminated=("OOMKilled", 137))
    ops.cluster.logs[(POD, True)] = "Resolving laboratory[openshift]\nerror: index refused"
    ops.cluster.logs[(POD, False)] = "Resolving laboratory[openshift]"
    out, sleeps = _wait(ops)
    p = out["controller_problem"]
    assert sum(sleeps) == admin.PERSIST_S and p["reason"] == "crash_loop"
    assert p["exit_code"] == 137 and p["message"] == (
        "the controller runs, then exits: exit code 137 (OOMKilled), 2 restarts; the last lines "
        "of its previous run's log say why")
    assert p["log_tail"] == ["Resolving laboratory[openshift]", "error: index refused"]
    assert ops.cluster.log_reads == [(POD, 20, True)]
    assert p["container_state"] == ("running, not ready; last terminated (OOMKilled, exit 137); "
                                    "2 restarts")


def test_crash_history_from_before_this_apply_is_not_a_crash_loop() -> None:
    """m-6: a long-lived controller that crashed twice last week (restarts and lastState last
    the pod's life) and is merely not Ready now is not "runs, then exits" -- and its week-old
    previous log is not shown as why. A crash from this apply on still is one."""
    from fakes.fake_kube import APPLIED_AT

    ops = FakeAdminOps()
    ops.cluster.pod(phase="Running", running=True, restarts=2,
                    last_terminated=("Error", 1, APPLIED_AT - timedelta(days=7)))
    out, _ = _wait(ops, timeout=120)
    p = out["controller_problem"]
    assert p["reason"] == "timeout"
    assert ops.cluster.log_reads == [(POD, 20, False)]  # the current log, never last week's
    ops = FakeAdminOps()
    ops.cluster.pod(phase="Running", running=True, restarts=2,
                    last_terminated=("Error", 1, APPLIED_AT + timedelta(seconds=20)))
    out, _ = _wait(ops)
    assert out["controller_problem"]["reason"] == "crash_loop"


def test_a_crashed_runs_previous_log_falls_back_to_the_current_one() -> None:
    """One crash, running again: perhaps a blip, so the wait goes on -- and at the deadline the
    tail is still the crashed instance's (``previous``), or the current one's when that cannot
    be read."""
    ops = FakeAdminOps()
    ops.cluster.pod(phase="Running", running=True, restarts=1, last_terminated=("Error", 1))
    ops.cluster.logs[(POD, True)] = "crashed here"
    out, sleeps = _wait(ops, timeout=20)
    p = out["controller_problem"]
    assert sum(sleeps) >= 20 and p["reason"] == "timeout" and p["log_tail"] == ["crashed here"]
    ops = FakeAdminOps()
    ops.cluster.pod(phase="Running", running=True, restarts=1, last_terminated=("Error", 1))
    ops.cluster.logs[(POD, False)] = "Resolved 61 packages"  # no previous log readable
    out, _ = _wait(ops, timeout=20)
    assert out["controller_problem"]["log_tail"] == ["Resolved 61 packages"]
    assert ops.cluster.log_reads == [(POD, 20, True), (POD, 20, False)]
    ops = FakeAdminOps()  # never crashed: the current log, asked once
    ops.cluster.installing()
    ops.cluster.logs[(POD, False)] = "Resolved 61 packages"
    out, _ = _wait(ops, timeout=20)
    assert ops.cluster.log_reads == [(POD, 20, False)]


def test_two_non_zero_exits_are_a_crash_loop_and_one_is_not_yet() -> None:
    ops = FakeAdminOps()  # ended non-zero, restarted, ended non-zero again: not waiting it out
    ops.cluster.pod(phase="Running", terminated=("Error", 2), last_terminated=("Error", 2),
                    restarts=1)
    out, sleeps = _wait(ops)
    assert sleeps == [] and out["controller_problem"]["reason"] == "crash_loop"
    assert out["controller_problem"]["exit_code"] == 2

    ops = FakeAdminOps()  # one crash, running again: maybe a blip, so the wait goes on
    ops.cluster.pod(phase="Running", running=True, restarts=1, last_terminated=("Error", 1))
    out, sleeps = _wait(ops, timeout=20)
    assert sum(sleeps) >= 20 and out["controller_problem"]["reason"] == "timeout"


def test_setup_names_the_schedulers_reason_for_a_pod_it_cannot_place() -> None:
    ops = FakeAdminOps()
    why = ("0/6 nodes are available: 3 node(s) had untolerated taint {gpu: true}, 3 node(s) "
           "didn't match Pod's node affinity/selector.")
    ops.cluster.unschedulable(why)
    out, sleeps = _wait(ops)
    p = out["controller_problem"]
    assert sleeps == [] and p["reason"] == "unschedulable" and p["pod_phase"] == "Pending"
    assert p["message"].startswith(f"the controller pod cannot be scheduled: {why} (a quota")
    assert f"oc describe pod {POD}" in p["message"]


#: Conditions that can clear on their own (Task 27 concern 1 / review I2): a registry blip, a
#: slow node's CRI-O, a cluster autoscaler adding the CPU.
_TRANSIENT = {
    "ErrImagePull": lambda c: c.cannot_start("ErrImagePull", "rpc error: i/o timeout"),
    "CreateContainerError": lambda c: c.cannot_start(
        "CreateContainerError", 'failed to reserve container name "controller": name is '
        "reserved"),
    "Insufficient": lambda c: c.unschedulable(
        "0/6 nodes are available: 3 Insufficient cpu, 3 node(s) didn't match Pod's node "
        "affinity/selector."),
}


@pytest.mark.parametrize("kind", sorted(_TRANSIENT))
def test_a_condition_that_can_clear_is_definitive_only_after_a_minute(kind: str) -> None:
    """R10: seen once, it is not a verdict -- setup keeps waiting; seen without a break for 60 s
    (two sightings that far apart), it is."""
    ops = FakeAdminOps()
    _TRANSIENT[kind](ops.cluster)
    out, sleeps = _wait(ops, poll=5)
    p = out["controller_problem"]
    assert sum(sleeps) == admin.PERSIST_S == 60  # the 13th read, 60 s after the first
    assert len(ops.cluster.view_reads) == 13
    assert p["reason"] == ("unschedulable" if kind == "Insufficient" else "cannot_start")


@pytest.mark.parametrize("kind", sorted(_TRANSIENT))
def test_a_condition_that_clears_is_never_reported(kind: str) -> None:
    """Seen for 40 s, then the pod moves on (pulled, created, scheduled) and comes up: no
    verdict."""
    ops = FakeAdminOps()
    _TRANSIENT[kind](ops.cluster)
    ops.cluster.on_read = [lambda c: None] * 9 + [lambda c: c.starting()] + [
        lambda c: c.installing()] * 3
    answers = [False] * 12 + [True]

    def health() -> dict[str, Any]:
        if not answers.pop(0):
            raise ControllerUnavailable("no ready controller pod")
        return {"ok": True}

    out, sleeps = _wait(ops, health=health)
    assert out["controller"] == "ready" and out["controller_problem"] is None
    assert len(sleeps) == 12


@pytest.mark.parametrize("kind", sorted(_TRANSIENT))
def test_a_flapping_condition_is_definitive_after_a_minute(kind: str) -> None:
    """D12 (Task 28 m4): a state that alternates with ``ContainerCreating`` between the
    kubelet's retries never lasted a whole unbroken minute, so it was never a verdict and setup
    waited to its deadline. Two sightings 60 s apart, with no gap of a minute between them, are
    one now -- however often it blinked."""
    ops = FakeAdminOps()
    _TRANSIENT[kind](ops.cluster)
    ops.cluster.on_read = ([lambda c: None] * 3 + [lambda c: c.starting()]
                           + [lambda c: _TRANSIENT[kind](c)] * 2) * 3
    out, sleeps = _wait(ops, poll=5)
    p = out["controller_problem"]
    assert sum(sleeps) == 60 and p["reason"] == ("unschedulable" if kind == "Insufficient"
                                                 else "cannot_start")


def test_a_condition_gone_for_a_minute_starts_its_minute_afresh() -> None:
    ops = FakeAdminOps()
    _TRANSIENT["ErrImagePull"](ops.cluster)
    ops.cluster.on_read = ([lambda c: None] * 2 + [lambda c: c.starting()] * 13
                           + [lambda c: _TRANSIENT["ErrImagePull"](c)] * 13)
    out, sleeps = _wait(ops, poll=5)
    # first seen at 0-5 s; gone 10-70 s (a minute); seen again from 75 s: definitive at 135 s
    assert sum(sleeps) == 135 and out["controller_problem"]["reason"] == "cannot_start"


def test_a_condition_that_can_clear_is_named_at_the_deadline() -> None:
    ops = FakeAdminOps()
    _TRANSIENT["ErrImagePull"](ops.cluster)
    out, sleeps = _wait(ops, timeout=20)
    p = out["controller_problem"]
    assert sum(sleeps) == 20 and p["reason"] == "timeout"
    assert ("for the last 20 s (less than the 60 s that makes it definitive) the cluster said: "
            "the controller image cannot be pulled/started: ErrImagePull: rpc error: i/o "
            "timeout") in p["message"]
    assert p["container_state"] == "waiting: ErrImagePull"


def test_a_pod_waiting_for_its_claim_to_bind_is_waited_for() -> None:
    """A fresh claim binds within seconds: "unbound immediate PersistentVolumeClaims" while it
    is provisioned is no verdict (the claim's own Events are)."""
    ops = FakeAdminOps()
    ops.cluster.unschedulable("0/6 nodes are available: pod has unbound immediate "
                              "PersistentVolumeClaims. preemption: 0/6 nodes are available")
    ops.cluster.pvc_phase = "Pending"
    out, sleeps = _wait(ops, timeout=30)
    assert sum(sleeps) >= 30 and out["controller_problem"]["reason"] == "timeout"


def test_setup_says_the_volume_cannot_be_provisioned() -> None:
    ops = FakeAdminOps()
    ops.cluster.unschedulable("0/6 nodes are available: pod has unbound immediate "
                              "PersistentVolumeClaims.")
    ops.cluster.provisioning_failed("an earlier claim's failure", uid="uid-of-a-deleted-claim",
                                    age_s=5)
    ops.cluster.provisioning_failed("failed to provision volume with StorageClass \"gp3\": "
                                    "ReadWriteMany is not supported", age_s=30)
    ops.cluster.provisioning_failed("rpc error: ReadWriteMany is not supported by gp3", age_s=20)
    out, sleeps = _wait(ops)
    p = out["controller_problem"]
    assert sleeps == [] and p["reason"] == "volume_not_provisioned"
    assert p["message"].startswith("volume lab-data cannot be provisioned: rpc error: "
                                   "ReadWriteMany is not supported by gp3 (`--storage-class` "
                                   "must name a ReadWriteMany class")


QUOTA = ('pods "lab-controller-7d9f8-x2k4p" is forbidden: exceeded quota: compute, '
         "requested: requests.cpu=100m, used: requests.cpu=4, limited: requests.cpu=4")


def test_setup_says_the_controller_pod_cannot_be_created() -> None:
    quota = QUOTA
    ops = FakeAdminOps()
    ops.cluster.replica_failure(quota)
    out, sleeps = _wait(ops)
    p = out["controller_problem"]
    assert sleeps == [] and p["reason"] == "pod_not_created"
    assert p["message"].startswith(f"the controller pod cannot be created: {quota}")
    assert (p["pod_phase"], p["container_state"]) == (None, None)

    ops = FakeAdminOps()  # the Deployment has not acted on the new spec: its condition is stale
    ops.cluster.replica_failure(quota)
    ops.cluster.generation, ops.cluster.observed_generation = 2, 1
    out, sleeps = _wait(ops, timeout=10)
    assert sum(sleeps) >= 10 and out["controller_problem"]["reason"] == "timeout"
    assert "the Deployment has not acted on the new spec yet" in \
        out["controller_problem"]["message"]


def test_a_replica_failure_from_before_this_setup_is_not_reported_as_news() -> None:
    """Item 8: a re-run right after fixing a quota. The Deployment keeps the old ReplicaFailure
    (set minutes before this apply) until its ReplicaSet retries: not judged -- setup waits, and
    the pod comes up; or, at the deadline, it is named as possibly stale."""
    ops = FakeAdminOps()
    ops.cluster.replica_failure(QUOTA, at=APPLIED_AT - timedelta(minutes=4))
    answers = [False, False, True]

    def health() -> dict[str, Any]:
        if not answers.pop(0):
            raise ControllerUnavailable("no ready controller pod")
        return {"ok": True}

    ops.cluster.on_read = [lambda c: None, lambda c: c.installing()]
    out, sleeps = _wait(ops, health=health)
    assert out["controller"] == "ready" and len(sleeps) == 2

    ops = FakeAdminOps()  # the ReplicaSet has not retried yet within the deadline
    ops.cluster.replica_failure(QUOTA, at=APPLIED_AT - timedelta(minutes=4))
    out, sleeps = _wait(ops, timeout=20)
    p = out["controller_problem"]
    assert sum(sleeps) == 20 and p["reason"] == "timeout"
    assert ("the Deployment still reports a ReplicaFailure set before this setup (since "
            "2026-12-03T08:56:00+00:00), which may be stale until its ReplicaSet retries: "
            f"{QUOTA}") in p["message"]

    ops = FakeAdminOps()  # a few seconds of clock skew still count as this setup's
    ops.cluster.replica_failure(QUOTA, at=APPLIED_AT - timedelta(seconds=5))
    out, sleeps = _wait(ops)
    assert sleeps == [] and out["controller_problem"]["reason"] == "pod_not_created"


def test_setup_says_the_controller_pod_cannot_mount_its_volume() -> None:
    """Item 7: a pod stuck in ContainerCreating says why only in its Events. A FailedMount (or
    FailedAttachVolume) seen for a minute ends the wait, with the Event's message and where to
    look; another pod's Events are not this one's."""
    ops = FakeAdminOps()
    ops.cluster.mount_failed("an older pod's mount failure", pod=POD, uid="uid-another-pod")
    ops.cluster.mount_failed(
        "MountVolume.SetUp failed for volume \"pvc-1\" : mount failed: exit status 32 ... "
        "mount.nfs: access denied by server while mounting nfs.example.invalid:/export",
        age_s=3)
    out, sleeps = _wait(ops)
    p = out["controller_problem"]
    assert sum(sleeps) == 60 and p["reason"] == "volume_not_mounted"
    assert p["message"] == (
        "the controller pod cannot mount its volume: MountVolume.SetUp failed for volume "
        '"pvc-1" : mount failed: exit status 32 ... mount.nfs: access denied by server while '
        "mounting nfs.example.invalid:/export (claim lab-data must be a ReadWriteMany volume "
        f"this node can mount -- an NFS export may refuse it: `oc describe pod {POD}`, "
        "`oc describe pvc lab-data`)")
    assert (p["pod_phase"], p["container_state"]) == ("Pending", "waiting: ContainerCreating")

    ops = FakeAdminOps()  # FailedAttachVolume, and a pod that then starts: no verdict
    ops.cluster.mount_failed("AttachVolume.Attach failed: timed out", reason="FailedAttachVolume")
    ops.cluster.on_read = [lambda c: None] * 3 + [lambda c: c.installing()]
    out, sleeps = _wait(ops, timeout=30)
    assert out["controller_problem"]["reason"] == "timeout" and sum(sleeps) == 30


def test_an_older_templates_crashing_pod_is_not_the_news() -> None:
    """A re-run after a fix: the previous template's pod still crash-loops on its way out. Only
    a pod of the template just applied is judged; the fixed one comes up and setup is ready."""
    ops = FakeAdminOps()
    ops.cluster.pod("lab-controller-old-11111", current=False, phase="Running",
                    waiting=("CrashLoopBackOff", "back-off"), restarts=9,
                    last_terminated=("Error", 1))
    ops.cluster.pod("lab-controller-old-22222", current=True, deleting=True,
                    waiting=("ImagePullBackOff", "an earlier attempt"))
    answers = [False, False, True]

    def health() -> dict[str, Any]:
        if not answers.pop(0):
            raise ControllerUnavailable("no ready controller pod")
        return {"ok": True}

    ops.cluster.on_read = [lambda c: None, lambda c: c.installing()]
    out, sleeps = _wait(ops, health=health)
    assert out["controller"] == "ready" and out["controller_problem"] is None
    assert len(sleeps) == 2 and ops.cluster.log_reads == []


@pytest.mark.parametrize("state", ["no pod", "creating", "installing"])
def test_a_controller_that_is_merely_starting_is_waited_for_until_the_deadline(
        state: str) -> None:
    """No pod yet, its container being created, or `uv tool install` running (Running, not
    Ready): the wait goes on to the deadline as before -- then the report says where it stood:
    the pod phase, the container's state and the log tail."""
    ops = FakeAdminOps()
    if state == "creating":
        ops.cluster.starting()
    elif state == "installing":
        ops.cluster.installing()
        ops.cluster.logs[(POD, False)] = "Resolved 61 packages in 2.10s\nDownloading torch"
    out, sleeps = _wait(ops, timeout=20, poll=5)
    p = out["controller_problem"]
    assert sum(sleeps) == 20 and len(ops.cluster.view_reads) == 5
    assert p["reason"] == "timeout" and p["exit_code"] is None
    assert p["message"].startswith("the controller did not become ready within 20 s: ")
    assert p["message"].endswith("the last health check said: reading the controller's "
                                 "health: no ready controller pod")
    if state == "no pod":
        assert "no controller pod exists yet" in p["message"]
        assert (p["pod_phase"], p["container_state"], p["log_tail"]) == (None, None, [])
    elif state == "creating":
        assert f"pod {POD} is Pending (waiting: ContainerCreating)" in p["message"]
        assert (p["pod_phase"], p["container_state"]) == ("Pending", "waiting: ContainerCreating")
    else:
        assert f"pod {POD} is Running (running, not ready)" in p["message"]
        assert "it may still be starting" in p["message"]
        assert p["log_tail"] == ["Resolved 61 packages in 2.10s", "Downloading torch"]
        assert ops.cluster.log_reads == [(POD, 20, False)]  # the current instance's


def test_a_cluster_that_cannot_be_read_never_fails_setup() -> None:
    ops = FakeAdminOps()
    ops.cluster.view_error = RuntimeError("boom")
    out, _ = _wait(ops, timeout=10)
    assert out["controller_problem"]["reason"] == "timeout"
    assert "the cluster could not be read" in out["controller_problem"]["message"]

    ops = FakeAdminOps()  # some reads refused: said, on the timeout path
    ops.cluster.unreadable = ("the controller's pods (HTTP 403: pods is forbidden)",)
    out, _ = _wait(ops, timeout=10)
    assert "could not read: the controller's pods (HTTP 403: pods is forbidden)" in \
        out["controller_problem"]["message"]

    class Bare(FakeAdminOps):  # an AdminOps with no watch at all: setup as before
        controller_view = None  # type: ignore[assignment]

    out, _ = _wait(Bare(), timeout=10)
    assert out["controller_problem"]["reason"] == "timeout"


def test_a_ready_controller_has_no_problem_and_no_watch() -> None:
    ops = FakeAdminOps()
    out, sleeps = _wait(ops, health=lambda: {"ok": True})
    assert out["controller"] == "ready" and out["controller_problem"] is None
    assert sleeps == [] and ops.cluster.view_reads == []
    out = admin.setup(FakeAdminOps(), settings(), size="1Gi")  # not asked to wait at all
    assert out["controller"] == "not ready"
    assert out["controller_problem"]["reason"] == "not_checked"


def test_setup_cli_exits_5_and_says_why_on_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    """Applied, but the controller is not ready: exit 5 (not 0), `controller_problem` in the
    JSON, and the diagnosis -- the log tail included -- on stderr. A ready controller exits 0
    with `controller_problem: null`."""
    ops = FakeAdminOps()
    ops.cluster.crash_loop(exit_code=1, restarts=2)
    ops.cluster.logs[(POD, False)] = "installing\ncannot write to /lab-data (Permission denied)"

    class Down(_HealthyClient):
        def healthz(self) -> dict[str, Any]:
            raise ControllerUnavailable("no ready controller pod")

    clock = [0.0]  # a fake clock: a regression that waits fails here, not after 5 real minutes
    real_setup = admin.setup
    monkeypatch.setattr(admin, "setup", lambda *a, **kw: real_setup(
        *a, **kw, sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0]))
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: ("ocp", NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: "api.cluster.invalid:6443")
    monkeypatch.setattr(cli, "_ocp_ops", lambda ns, ctx: ops)
    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: Down())
    res = CliRunner().invoke(cli.app, ["openshift", "setup", "--storage-class", "cephfs"])
    assert res.exit_code == 5, res.output
    assert clock[0] == 0.0  # the crash loop ended the wait on the first read
    out = json.loads(res.stdout)
    assert out["controller"] == "not ready" and "Deployment/lab-controller" in out["applied"]
    assert out["controller_problem"]["reason"] == "crash_loop"
    err = res.stderr.splitlines()
    assert err[1] == ("error: the controller is not ready: the controller keeps exiting: exit "
                      "code 1, 2 restarts; the last lines of its log say why")
    assert err[2] == ("  pod: Running; container: waiting: CrashLoopBackOff; last terminated "
                      "(Error, exit 1); 2 restarts")
    assert err[3:6] == ["  last 2 line(s) of its log:", "    installing",
                        "    cannot write to /lab-data (Permission denied)"]
    assert "stays applied" in err[6] and "re-run `lab openshift setup`" in err[6]

    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: _HealthyClient())
    res = CliRunner().invoke(cli.app, ["openshift", "setup", "--storage-class", "cephfs"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout)["controller_problem"] is None


# ------------------------------------------------------------------ F17: setup's settings reach the pods

#: A cluster with no internet: an image mirror, an internal index (no credentials), a proxy.
MIRROR = ("registry.mirror.invalid/astral-sh/uv:python3.12-bookworm@sha256:"
          "85d4cb1afa769a7338e095b927bee941cf5ec92266c7424b3f6c0f2748567248")
MIRROR_2 = "registry.mirror.invalid/astral-sh/uv:python3.12-bookworm-v2"
INDEX = "https://pypi.mirror.invalid/simple/"
PROXY = "http://proxy.mirror.invalid:3128"
WINDOW_OPEN = datetime(2026, 12, 2, 21, 0, tzinfo=UTC)  # inside 20:00-08:00 UTC


def deployment_env(ops: FakeAdminOps) -> dict[str, str]:
    """The applied controller Deployment's literal env (the token is a ``valueFrom``)."""
    dep = ops.objs[("Deployment", "lab-controller")]
    [c] = dep["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e["value"] for e in c["env"] if "value" in e}


def test_rerunning_setup_updates_the_settings_and_drops_an_unset_one() -> None:
    """Changing the image, index or proxy means re-running setup: the re-run must change the
    existing Deployment's env -- and a setting given the first time but not the second must be
    gone, which only a wholesale replace does (a merge patch keeps every old env entry by name;
    the real ``replace`` is a PUT: ``test_real_admin_ops_dispatch_per_kind``)."""
    ops = FakeAdminOps()
    admin.setup(ops, settings(image=MIRROR, index_url=INDEX, https_proxy=PROXY), size="1Gi")
    env = deployment_env(ops)
    assert (env["LAB_OCP_IMAGE"], env["LAB_OCP_INDEX_URL"], env["LAB_OCP_HTTPS_PROXY"]) == (
        MIRROR, INDEX, PROXY)
    assert (env["UV_DEFAULT_INDEX"], env["HTTPS_PROXY"]) == (INDEX, PROXY)  # its own install

    ops.log.clear()
    admin.setup(ops, settings(image=MIRROR_2), size="1Gi")
    assert ("replace", "Deployment", "lab-controller") in ops.log
    assert not {v for v, k, _ in ops.log if k == "Deployment"} & {"patch"}
    env = deployment_env(ops)
    assert env["LAB_OCP_IMAGE"] == MIRROR_2
    gone = {"LAB_OCP_INDEX_URL", "LAB_OCP_HTTPS_PROXY", "UV_DEFAULT_INDEX", "HTTPS_PROXY",
            "NO_PROXY"}
    assert not gone & set(env), gone & set(env)
    back = OcpSettings.from_env(NS, environ=env)
    assert (back.image, back.index_url, back.https_proxy) == (MIRROR_2, None, None)


@pytest.mark.parametrize("raw", ["abc", "-1", "inf", "7d", "3651", "1e9", "9999999999"])
def test_setup_refuses_a_checkpoint_ttl_the_controller_could_not_use(raw: str) -> None:
    """``LAB_OCP_CHECKPOINT_TTL_DAYS`` is read at setup and carried to the controller like the
    image (it used to be read only in the controller's pod, where setup never put it). A value
    the controller would ignore is refused before anything is applied -- and so is one above
    ten years: ``1e9`` ("keep forever") used to pass here and crash the controller at start."""
    ops = FakeAdminOps(default_sc=("cephfs", "openshift-storage.cephfs.csi.ceph.com"))
    with pytest.raises(LabError, match="LAB_OCP_CHECKPOINT_TTL_DAYS") as err:
        admin.setup(ops, settings(checkpoint_ttl_days=raw), size="1Gi")
    assert ops.objs == {} and ops.log == []
    if raw in ("3651", "1e9", "9999999999"):
        assert str(err.value) == (
            f"LAB_OCP_CHECKPOINT_TTL_DAYS={raw!r} is more than 3650 days (ten years), the most "
            "the controller accepts: unset it, or give the days a finished job's checkpoints "
            "stay on the volume")


def test_setup_accepts_a_checkpoint_ttl_of_ten_years() -> None:
    ops = FakeAdminOps()
    admin.setup(ops, settings(checkpoint_ttl_days="3650"), size="1Gi")
    assert deployment_env(ops)["LAB_OCP_CHECKPOINT_TTL_DAYS"] == "3650"


def test_setup_cli_reads_the_settings_from_the_laptop_and_refuses_a_bad_ttl(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """``lab openshift setup`` takes the settings from the laptop's env into the Deployment; a
    TTL it would refuse exits 2 with nothing applied."""
    ops = FakeAdminOps()
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: ("ocp", NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: "api.cluster.invalid:6443")
    monkeypatch.setattr(cli, "_ocp_ops", lambda ns, ctx: ops)
    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: _HealthyClient())
    for var, value in (("LAB_OCP_IMAGE", MIRROR), ("LAB_OCP_INDEX_URL", INDEX),
                       ("LAB_OCP_HTTPS_PROXY", PROXY), ("LAB_OCP_STORAGE_CLASS", "cephfs"),
                       ("LAB_OCP_CHECKPOINT_TTL_DAYS", "seven")):
        monkeypatch.setenv(var, value)
    res = CliRunner().invoke(cli.app, ["openshift", "setup"])
    assert res.exit_code == 2 and "LAB_OCP_CHECKPOINT_TTL_DAYS" in res.stdout
    assert ops.objs == {}

    monkeypatch.setenv("LAB_OCP_CHECKPOINT_TTL_DAYS", "14")
    res = CliRunner().invoke(cli.app, ["openshift", "setup"])
    assert res.exit_code == 0, res.output
    env = deployment_env(ops)
    assert {k: env[k] for k in ("LAB_OCP_IMAGE", "LAB_OCP_INDEX_URL", "LAB_OCP_HTTPS_PROXY",
                                "LAB_OCP_CHECKPOINT_TTL_DAYS")} == {
        "LAB_OCP_IMAGE": MIRROR, "LAB_OCP_INDEX_URL": INDEX, "LAB_OCP_HTTPS_PROXY": PROXY,
        "LAB_OCP_CHECKPOINT_TTL_DAYS": "14"}


#: A credential-shaped secret: never echoed back by setup.
_PW = "Zq8" * 11


@pytest.mark.parametrize("field, var", [("index_url", "LAB_OCP_INDEX_URL"),
                                        ("https_proxy", "LAB_OCP_HTTPS_PROXY")])
@pytest.mark.parametrize("value", [
    f"https://bob:{_PW}@pypi.mirror.invalid/simple/",
    f"https://{_PW}@pypi.mirror.invalid/simple/",  # a token as the user name
    f"http://bob:{_PW}@proxy.mirror.invalid:3128",
    f"bob:{_PW}@proxy.mirror.invalid:3128",  # no scheme
])
def test_setup_refuses_credentials_in_the_index_or_the_proxy(field: str, var: str,
                                                             value: str) -> None:
    """m2: the index and the proxy are rendered as plain env into the controller's Deployment
    and every segment Job: a `user:password@` there is readable by anyone who may read pods in
    the namespace. Setup refuses it before anything is applied, names the variable and the
    guide's recipe, and never repeats the value."""
    ops = FakeAdminOps()
    with pytest.raises(LabError) as err:
        admin.setup(ops, settings(**{field: value}), size="1Gi")
    text = str(err.value)
    assert text.startswith(f"{var} carries credentials (user@ or user:password@ in the URL)")
    assert "--secret-env" in text and "Quotas and egress" in text
    assert _PW not in text and "bob" not in text
    assert ops.objs == {} and ops.log == []


def test_an_at_sign_outside_the_host_is_no_credential() -> None:
    ops = FakeAdminOps()
    admin.setup(ops, settings(index_url="https://pypi.mirror.invalid/simple/@scope/",
                              https_proxy=PROXY), size="1Gi")
    assert deployment_env(ops)["LAB_OCP_INDEX_URL"] == "https://pypi.mirror.invalid/simple/@scope/"


@pytest.mark.parametrize(("field", "var"), [("index_url", "LAB_OCP_INDEX_URL"),
                                            ("https_proxy", "LAB_OCP_HTTPS_PROXY")])
@pytest.mark.parametrize(("value", "what"), [
    # An unencoded / in the password ends the authority early (at ``bob:pa``): still refused.
    (f"http://bob:pa/{_PW}@proxy.mirror.invalid:3128", "user@ or user:password@ in the URL"),
    (f"bob:pa/{_PW}@proxy.mirror.invalid:3128", "user@ or user:password@ in the URL"),
    (f"https://pypi.mirror.invalid/simple/?token={_PW}", "a token or password in the URL's query"),
    (f"https://pypi.mirror.invalid/simple/?a=1&access_token={_PW}",
     "a token or password in the URL's query"),
    (f"https://pypi.mirror.invalid/simple/?password={_PW}",
     "a token or password in the URL's query"),
])
def test_setup_refuses_a_password_with_a_slash_and_a_token_in_the_query(
        field: str, var: str, value: str, what: str) -> None:
    """Task 28 m2: the userinfo check stopped at the first ``/``, so ``user:pa/ss@proxy`` and a
    ``?token=`` passed. Both are refused now, the value never repeated."""
    ops = FakeAdminOps()
    with pytest.raises(LabError) as err:
        admin.setup(ops, settings(**{field: value}), size="1Gi")
    text = str(err.value)
    assert text.startswith(f"{var} carries credentials ({what})")
    assert _PW not in text and "bob" not in text and ops.objs == {}


@pytest.mark.parametrize("spec", [
    f"laboratory[openshift] @ git+https://x-access-token:{_PW}@github.com/o/laboratory@v0.14.0",
    f"laboratory[openshift] @ git+https://{_PW}@github.com/o/laboratory@v0.14.0",
    f"laboratory[openshift] @ git+https://bob:pa/{_PW}@github.com/o/laboratory@v0.14.0",
    f"laboratory[openshift] @ https://wheels.mirror.invalid/laboratory.whl?token={_PW}",
])
def test_setup_refuses_credentials_in_the_lab_spec(spec: str,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """final2 I3: ``LAB_OCP_LAB_SPEC`` is rendered as plain env into the controller's Deployment
    -- and a private lab repo's natural form is ``git+https://<token>@github.com/...``. Refused,
    never echoed, pointing at ``--lab-wheel``."""
    monkeypatch.setenv("LAB_OCP_LAB_SPEC", spec)
    ops = FakeAdminOps()
    with pytest.raises(LabError) as err:
        admin.setup(ops, settings(lab_spec=spec), size="1Gi")
    text = str(err.value)
    assert text.startswith("LAB_OCP_LAB_SPEC carries credentials (")
    assert "--lab-wheel" in text and _PW not in text and "bob" not in text
    assert ops.objs == {} and ops.log == []


@pytest.mark.parametrize("spec", [
    "laboratory[openshift] @ git+https://github.com/spicysauce1955-stack/laboratory@v0.14.0",
    "laboratory[openshift] @ git+https://github.com:443/o/laboratory@v0.14.0",
    "laboratory[openshift] @ file:///lab-wheel/laboratory-0.14.0-py3-none-any.whl",
    'laboratory[openshift] @ git+https://github.com/o/laboratory@v0.14.0 ; python_version >= "3"',
    "laboratory[openshift]==0.14.0",
])
def test_a_pep508_at_and_a_git_ref_are_no_credential(spec: str) -> None:
    """PEP 508's `` @ `` and a git ``@ref`` stay legal: only an ``@`` in a URL's authority is."""
    ops = FakeAdminOps()
    admin.setup(ops, settings(lab_spec=spec), size="1Gi")
    assert deployment_env(ops)["LAB_OCP_LAB_SPEC"] == spec


@pytest.mark.parametrize("overrides, said", [
    ('{"activeDeadlineSeconds": 99999}', "cannot set 'activeDeadlineSeconds': the allowed keys "
                                         "are labels, annotations, nodeSelector"),
    ('{"containers": []}', "cannot set 'containers'"),
    ("{nope", "LAB_OCP_POD_OVERRIDES is not JSON"),
    ('{"labels": {"batch.kubernetes.io/job-name": "x"}}',
     "labels key 'batch.kubernetes.io/job-name' is not ours to set: Kubernetes owns job-name"),
])
def test_setup_refuses_pod_overrides_outside_the_allow_list(overrides: str, said: str) -> None:
    """C10: anything but the allow-list -- above all what bounds a segment by the close -- is
    refused before anything is applied, listing the allowed keys."""
    ops = FakeAdminOps()
    with pytest.raises(LabError, match=re.escape(said)) as err:
        admin.setup(ops, settings(pod_overrides=overrides), size="1Gi")
    assert "Pod overrides" in str(err.value) and ops.objs == {} and ops.log == []


def test_setup_checks_the_ca_bundle_configmap_it_is_given() -> None:
    """D13: every pod mounts it, so one that is missing (or empty) would leave the controller and
    every segment pod waiting in ContainerCreating: refused before anything is applied, with the
    OpenShift recipe. A name that cannot be a ConfigMap's is refused; one that cannot be read is
    not judged."""
    for prepare, said in ((lambda ops: None, "does not exist in namespace"),
                          (lambda ops: ops.apply_configmap("trusted-ca", {}),
                           "has no ca-bundle.crt (yet")):
        ops = FakeAdminOps()
        prepare(ops)
        with pytest.raises(LabError, match=re.escape(said)) as err:
            admin.setup(ops, settings(ca_bundle_configmap="trusted-ca"), size="1Gi")
        assert "inject-trusted-cabundle=true" in str(err.value)
        assert not any(k == "Deployment" for k, _ in ops.objs)
    with pytest.raises(LabError, match="not a ConfigMap name"):
        admin.setup(FakeAdminOps(), settings(ca_bundle_configmap="Bad_Name"), size="1Gi")
    ops = FakeAdminOps()
    ops.apply_configmap("trusted-ca", {"ca-bundle.crt": "-----BEGIN CERTIFICATE-----\n"})
    admin.setup(ops, settings(ca_bundle_configmap="trusted-ca"), size="1Gi")
    assert deployment_env(ops)["LAB_OCP_CA_BUNDLE_CONFIGMAP"] == "trusted-ca"
    assert deployment_env(ops)["SSL_CERT_FILE"] == "/lab-ca/ca-bundle.crt"

    class Unreadable(FakeAdminOps):
        def read_configmap(self, name: str) -> dict[str, str] | None:
            raise KubeError(403, "forbidden")

    admin.setup(Unreadable(), settings(ca_bundle_configmap="trusted-ca"), size="1Gi")


@pytest.mark.parametrize("key, kind", [("priorityClassName", "PriorityClass"),
                                       ("runtimeClassName", "RuntimeClass")])
def test_setup_refuses_an_override_naming_a_class_that_does_not_exist(key: str, kind: str) -> None:
    """m-2: admission would refuse every segment pod. Read-only and best effort: refused only
    when the cluster says the class is absent; one it cannot read (403) is not judged."""
    ov = json.dumps({key: "research-lo"})
    ops = FakeAdminOps()
    ops.classes[(kind, "research-lo")] = False
    with pytest.raises(LabError, match=re.escape(
            f"{key} 'research-lo' names a {kind} that does not exist on this cluster")):
        admin.setup(ops, settings(pod_overrides=ov), size="1Gi")
    assert ops.objs == {} and ops.log == []
    for answer in (None, True):
        ops = FakeAdminOps()
        ops.classes[(kind, "research-lo")] = answer
        admin.setup(ops, settings(pod_overrides=ov), size="1Gi")
        assert any(k == "Deployment" for k, _ in ops.objs)


def test_real_cluster_class_exists_reads_one_object_and_only_404_is_an_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    calls: list[tuple[str, str]] = []
    answers: dict[str, Exception | None] = {}

    class Api:
        def __init__(self, api: Any) -> None: ...

        def read_priority_class(self, name: str, **kw: Any) -> Any:
            calls.append(("priority", name))
            if answers.get(name):
                raise answers[name]  # type: ignore[misc]

        def read_runtime_class(self, name: str, **kw: Any) -> Any:
            calls.append(("runtime", name))
            if answers.get(name):
                raise answers[name]  # type: ignore[misc]

    class _Err(Exception):
        def __init__(self, status: int) -> None:
            self.status = status

    pkg, client = types.ModuleType("kubernetes"), types.ModuleType("kubernetes.client")
    client.SchedulingV1Api = client.NodeV1Api = Api  # type: ignore[attr-defined]
    pkg.client = client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "kubernetes", pkg)
    monkeypatch.setitem(sys.modules, "kubernetes.client", client)
    from lab.openshift.kube import _RealAdminOps

    ops = _RealAdminOps(object(), "ns1")
    answers.update({"gone": _Err(404), "hidden": _Err(403)})
    assert ops.cluster_class_exists("PriorityClass", "there") is True
    assert ops.cluster_class_exists("PriorityClass", "gone") is False
    assert ops.cluster_class_exists("RuntimeClass", "hidden") is None
    assert ops.cluster_class_exists("Other", "x") is None
    assert calls == [("priority", "there"), ("priority", "gone"), ("runtime", "hidden")]


def test_setup_carries_pod_overrides_and_a_rerun_without_them_drops_them() -> None:
    ops = FakeAdminOps()
    ov = '{"priorityClassName": "research-low"}'
    admin.setup(ops, settings(pod_overrides=ov), size="1Gi")
    assert deployment_env(ops)["LAB_OCP_POD_OVERRIDES"] == ov
    admin.setup(ops, settings(), size="1Gi")
    assert "LAB_OCP_POD_OVERRIDES" not in deployment_env(ops)


def test_setup_cli_refuses_a_credentialed_index_with_exit_2(
        monkeypatch: pytest.MonkeyPatch) -> None:
    ops = FakeAdminOps()
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: ("ocp", NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: "api.cluster.invalid:6443")
    monkeypatch.setattr(cli, "_ocp_ops", lambda ns, ctx: ops)
    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: _HealthyClient())
    monkeypatch.setenv("LAB_OCP_INDEX_URL", f"https://bob:{_PW}@pypi.mirror.invalid/simple/")
    res = CliRunner().invoke(cli.app, ["openshift", "setup", "--storage-class", "cephfs"])
    assert res.exit_code == 2
    assert "LAB_OCP_INDEX_URL carries credentials" in json.loads(res.stdout)["error"]
    assert _PW not in res.output and ops.objs == {}


def test_setup_carries_the_checkpoint_ttl_and_a_rerun_without_it_drops_it() -> None:
    ops = FakeAdminOps()
    admin.setup(ops, settings(checkpoint_ttl_days="14"), size="1Gi")
    assert deployment_env(ops)["LAB_OCP_CHECKPOINT_TTL_DAYS"] == "14"
    admin.setup(ops, settings(), size="1Gi")
    assert "LAB_OCP_CHECKPOINT_TTL_DAYS" not in deployment_env(ops)


class _EgressOf:
    """``lab doctor``'s controller client, answering with what the real server said."""

    def __init__(self, body: dict[str, Any]) -> None:
        self.body = body

    def egress(self) -> dict[str, Any]:
        return self.body


@pytest.mark.parametrize("status", [200, 503])
def test_a_controller_set_up_behind_a_mirror_uses_it_for_jobs_and_the_egress_probe(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """F17 end to end, through the controller's own wiring: setup renders the Deployment, the
    controller is built from exactly that env (``lab openshift controller`` ->
    ``build_controller``), and its tick creates a segment Job with setup's image, index and
    proxy. ``lab doctor``'s ``ocp_egress`` asks that controller, so it probes -- and names -- the
    configured index, not pypi.org (it used to check public PyPI behind an internal index)."""
    from lab.models import ResourceRequest
    from lab.openshift.checks import check_ocp_egress
    from lab.openshift.gpus import FAMILY_PRODUCTS, GpuChoice
    from lab.openshift.objects import NO_PROXY, SETTINGS_ENV, OcpJobSpec

    for var in SETTINGS_ENV.values():
        monkeypatch.delenv(var, raising=False)  # the controller gets only what the Deployment has
    ops = FakeAdminOps()
    overrides = json.dumps({"labels": {"kueue.x-k8s.io/queue-name": "gpu-queue"},
                            "tolerations": [{"key": "dedicated", "operator": "Exists"}],
                            "gpuProductLabelValues": {"H100": ["NVIDIA-H100-80GB-HBM3-SHARED"]}})
    ops.apply_configmap("trusted-ca", {"ca-bundle.crt": "-----BEGIN CERTIFICATE-----"})
    admin.setup(ops, settings(image=MIRROR, index_url=INDEX, https_proxy=PROXY,
                              pod_overrides=overrides, ca_bundle_configmap="trusted-ca"),
                size="1Gi")
    env = {**deployment_env(ops), "LAB_OCP_TOKEN": "tok-123", "LAB_OCP_DATA": str(tmp_path)}
    assert env["LAB_OCP_POD_OVERRIDES"] == overrides
    assert env["LAB_OCP_CA_BUNDLE_CONFIGMAP"] == "trusted-ca"

    fetched: list[str] = []

    def fetch(url: str, timeout: float) -> int:
        fetched.append(url)
        return status

    real_make_server = admin.make_server
    monkeypatch.setattr(admin, "make_server",
                        lambda *a, **kw: real_make_server(*a, egress_fetch=fetch, **kw))
    from lab.openshift import server as server_mod

    monkeypatch.setattr(server_mod, "EGRESS_RETRY_DELAY_S", 0.0)  # a 503 is asked twice
    kube = FakeKube(configmaps={"lab-schedule": {"tz": "UTC", "windows": "20:00-08:00",
                                                 "gpu_caps": "H100=4", "grace_s": "600"},
                                "lab-cancel": {}})
    controller, server = admin.build_controller(NS, kube=kube, environ=env, port=0,
                                                host="127.0.0.1")
    s = controller.settings
    assert (s.image, s.index_url, s.https_proxy, s.lab_spec, s.pod_overrides,
            s.ca_bundle_configmap) == (MIRROR, INDEX, PROXY, "laboratory @ x", overrides,
                                       "trusted-ca")

    store = controller.store
    store.free_bytes = lambda: 100 << 30  # type: ignore[method-assign]
    store.put_bundle(JOB_A, b"code bundle")
    store.put_spec(OcpJobSpec(
        job_id=JOB_A, project="myproj", runs_dir_hash="abcd1234abcd1234",
        command="uv run python train.py", gpu=GpuChoice("H100", FAMILY_PRODUCTS["H100"], 1),
        expires_at=WINDOW_OPEN + timedelta(days=7), submitted_at=WINDOW_OPEN - timedelta(hours=1),
        lab_version="0.14.0"))
    assert JOB_A in controller.tick(WINDOW_OPEN).started
    [job] = kube.created
    [run] = job["spec"]["template"]["spec"]["containers"]
    jenv = {e["name"]: e.get("value") for e in run["env"]}
    assert run["image"] == MIRROR
    assert jenv["UV_DEFAULT_INDEX"] == INDEX
    assert (jenv["HTTPS_PROXY"], jenv["NO_PROXY"]) == (PROXY, NO_PROXY)
    # C10: the overrides setup was given reach every segment Job and pod through the same path.
    pod = job["spec"]["template"]["spec"]
    assert job["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] == "gpu-queue"
    assert {"key": "dedicated", "operator": "Exists"} in pod["tolerations"]
    assert jenv["SSL_CERT_FILE"] == "/lab-ca/ca-bundle.crt"  # D13: the CA bundle too
    [term] = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"][
        "nodeSelectorTerms"]
    assert term["matchExpressions"][0]["values"] == ["NVIDIA-H100-80GB-HBM3-SHARED"]

    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/v1/probe/egress",
            headers={"X-Lab-Token": "tok-123"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read())
    finally:
        server.shutdown()
        server.server_close()
    r = check_ocp_egress(ResourceRequest(cloud="openshift"),
                         {"ocp_controller": _EgressOf(body)})
    assert INDEX in r.detail and "pypi.org" not in r.detail
    if status == 200:
        assert fetched == [INDEX] and r.status == "ok"
    else:  # a 503 is not a definitive answer: asked twice, then a warning, never a refusal
        assert fetched == [INDEX, INDEX] and body["attempts"] == 2
        assert r.status == "warn" and "doctor" in (r.fix or "")


class _LocalHttp:
    """A :class:`~lab.openshift.client.Transport` straight to a controller on 127.0.0.1."""

    def __init__(self, port: int) -> None:
        self.port = port

    def request(self, method: str, path: str, *, body: bytes | None = None,
                headers: dict[str, str] | None = None, timeout: float = 60.0) -> Any:
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        conn.request(method, path, body=body, headers=headers or {})
        return conn.getresponse()  # read() and close() are all the egress probe uses

    def permission(self, method: str) -> str:
        return "create pods/portforward"


def test_a_lock_host_probe_round_trip_through_the_real_controller(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """E1 end to end: ``ocp_egress`` reads the project's uv.lock, the real ``ControllerClient``
    asks the controller's real API (built by ``build_controller``) about each host, which asks
    each host's root once (stubbed here: never the network), and the verdict names the one the
    cluster cannot reach."""
    from lab.models import ResourceRequest
    from lab.openshift.checks import check_ocp_egress
    from lab.openshift.client import ControllerClient

    asked: list[str] = []

    def reach(url: str, timeout: float) -> int:
        asked.append(url)
        if url == "https://files.pythonhosted.org/":
            raise urllib.error.URLError(OSError("Tunnel connection failed: 403 Forbidden"))
        return 404

    real_make_server = admin.make_server
    monkeypatch.setattr(admin, "make_server", lambda *a, **kw: real_make_server(
        *a, egress_fetch=lambda url, timeout: 200, host_fetch=reach, **kw))
    env = {"LAB_OCP_TOKEN": "tok-123", "LAB_OCP_DATA": str(tmp_path / "volume"),
           "LAB_OCP_INDEX_URL": INDEX, "LAB_OCP_HTTPS_PROXY": PROXY}
    _, server = admin.build_controller(NS, kube=FakeKube(), environ=env, port=0,
                                       host="127.0.0.1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "uv.lock").write_text(
        'version = 1\n\n[[package]]\nname = "idna"\nversion = "3.10"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        'wheels = [{ url = "https://files.pythonhosted.org/packages/idna-3.10-py3-none-any.whl" },'
        ' { url = "https://files.pythonhosted.org/packages/idna-3.10-py2-none-any.whl" }]\n')
    try:
        client = ControllerClient(object(), NS, "tok-123",
                                  transport=_LocalHttp(server.server_address[1]))
        r = check_ocp_egress(ResourceRequest(cloud="openshift"),
                             {"ocp_controller": client, "repo": repo})
    finally:
        server.shutdown()
        server.server_close()
    assert sorted(asked) == ["https://files.pythonhosted.org/", "https://pypi.org/"]
    assert r.status == "fail"
    assert r.detail.startswith(
        "the cluster cannot reach https://files.pythonhosted.org (wheel: URLError: <urlopen "
        "error Tunnel connection failed: 403 Forbidden>) -- the project's uv.lock downloads "
        "from there")
    assert "pypi.org (" not in r.detail  # it answered (a 404 is an answer)
    # The proxy refused the tunnel: the remedy is the proxy's policy, not a re-lock (item 5).
    assert (r.fix or "").startswith("the egress proxy refused the connection (403/407)")


# ------------------------------------------------------------------ gc

JOB_D = "20261201-131500-d4e5f6"
JOB_E = "20261201-141500-e5f6a7"
JOB_F = "20261201-151500-f6a7b8"


def _gc_store(tmp_path: Path) -> Any:
    """This project's job store: JOB_A and JOB_C finished here with their outputs fetched."""
    from helpers import make_manifest

    from lab.models import BackendInfo, OpenShiftRuntime
    from lab.store import JobStore

    store = JobStore(tmp_path / "runs")
    for jid, state in ((JOB_A, JobState.succeeded), (JOB_C, JobState.failed)):
        m = make_manifest(jid, "python exp.py").model_copy(update={
            "backend": BackendInfo(provisioner="openshift"), "status": state,
            "openshift": OpenShiftRuntime(namespace=NS, outputs_fetched_at=NOW)})
        store.create(m)
    return store


class FakeGcClient:
    def __init__(self, mine: str = "") -> None:
        self.rows = [
            {"job_id": JOB_A, "state": "succeeded", "terminal_at": "x", "bytes": 1000,
             "runs_dir_hash": mine, "project": "proj"},
            {"job_id": JOB_B, "state": "running", "terminal_at": None, "bytes": 5,
             "runs_dir_hash": mine, "project": "proj"},
            {"job_id": JOB_C, "state": "failed", "terminal_at": "x", "bytes": 24,
             "runs_dir_hash": mine, "project": "proj"},
        ]
        self.deleted: list[str] = []
        self.refuse: set[str] = set()
        self.listings: list[tuple[bool, float]] = []  # (sizes, timeout) of each list_jobs

    def list_jobs(self, *, sizes: bool = False, timeout: float = 60.0) -> list[dict[str, Any]]:
        self.listings.append((sizes, timeout))
        return list(self.rows)

    def delete_job(self, job_id: str) -> None:
        if job_id in self.refuse:
            raise LabError("HTTP 409: job is running")
        self.deleted.append(job_id)


def _gc_rig(tmp_path: Path) -> tuple[Any, FakeGcClient]:
    from lab.openshift.objects import runs_dir_hash

    store = _gc_store(tmp_path)
    return store, FakeGcClient(runs_dir_hash(store.home))


def test_gc_refuses_without_tty_or_yes(tmp_path: Path) -> None:
    store, c = _gc_rig(tmp_path)
    out = admin.gc(c, store=store, yes=False, is_tty=lambda: False, confirm=lambda q: True)
    assert out["aborted"] and out["reason"] == "no tty" and c.deleted == []
    assert [r["job_id"] for r in out["would_delete"]] == [JOB_A, JOB_C]  # never the running one


def test_gc_cli_exits_4_without_tty_or_yes(monkeypatch: pytest.MonkeyPatch,
                                           tmp_path: Path) -> None:
    store, c = _gc_rig(tmp_path)
    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: c)
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: (None, NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: "")
    monkeypatch.setattr(cli, "_ocp_job_store", lambda: store)
    monkeypatch.setattr(cli, "_stdin_is_a_tty", lambda: False)
    res = CliRunner().invoke(cli.app, ["openshift", "gc"])
    assert res.exit_code == 4 and c.deleted == []
    assert json.loads(res.stdout)["aborted"] is True
    res = CliRunner().invoke(cli.app, ["openshift", "gc", "--yes"])
    assert res.exit_code == 0 and c.deleted == [JOB_A, JOB_C]


def test_gc_asks_for_sizes_with_a_long_timeout(tmp_path: Path) -> None:
    """F6: only gc needs the bytes, and sizing finished jobs on EFS takes a while -- so it asks
    for them (``?sizes=1``) with a timeout far above an ordinary request's 60 s."""
    store, c = _gc_rig(tmp_path)
    admin.gc(c, store=store, yes=False, is_tty=lambda: False, confirm=lambda q: True)
    [(sizes, timeout)] = c.listings
    assert sizes is True and timeout >= 300


def test_gc_confirms_and_declines(tmp_path: Path) -> None:
    store, c = _gc_rig(tmp_path)
    out = admin.gc(c, store=store, yes=False, is_tty=lambda: True, confirm=lambda q: False)
    assert out["reason"] == "declined" and c.deleted == []
    out = admin.gc(c, store=store, yes=False, is_tty=lambda: True, confirm=lambda q: True)
    assert out["deleted"] == [JOB_A, JOB_C] and out["freed_bytes"] == 1024


def test_gc_reports_a_refused_delete(tmp_path: Path) -> None:
    store, c = _gc_rig(tmp_path)
    c.refuse.add(JOB_A)
    out = admin.gc(c, store=store, yes=True, is_tty=lambda: False, confirm=lambda q: True)
    assert out["deleted"] == [JOB_C] and out["failed"][0]["job_id"] == JOB_A


def test_gc_with_nothing_terminal_deletes_nothing(tmp_path: Path) -> None:
    store, c = _gc_rig(tmp_path)
    c.rows = [c.rows[1]]
    out = admin.gc(c, store=store, yes=False, is_tty=lambda: False, confirm=lambda q: True)
    assert (out["deleted"], out["failed"], out["freed_bytes"]) == ([], [], 0)


def test_gc_never_deletes_another_projects_or_an_unattributed_job(tmp_path: Path) -> None:
    """C1: the volume is namespace-wide; the job store is this project's. A finished job with
    another runs-dir hash (another project, a colleague's laptop) or none at all is reported,
    never deleted -- even with --yes, even when it is the only candidate."""
    store, c = _gc_rig(tmp_path)
    c.rows = [
        {"job_id": JOB_D, "state": "succeeded", "terminal_at": "x", "bytes": 7,
         "runs_dir_hash": "ffffffffffffffff", "project": "theirs"},
        {"job_id": JOB_E, "state": "failed", "terminal_at": "x", "bytes": 9,
         "runs_dir_hash": None, "project": None},
    ]
    out = admin.gc(c, store=store, yes=True, is_tty=lambda: False, confirm=lambda q: True)
    assert c.deleted == [] and out["deleted"] == [] and out["freed_bytes"] == 0
    assert out["other_projects"] == [{"job_id": JOB_D, "state": "succeeded", "project": "theirs",
                                      "runs_dir_hash": "ffffffffffffffff"}]
    assert out["unattributed"] == [{"job_id": JOB_E, "state": "failed"}]


def test_gc_says_an_older_controller_is_why_nothing_is_attributed(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """final2 M2: a controller older than the ownership fields sends ``runs_dir_hash`` on no
    row. Nothing is deleted (the safe direction), and the reason names the cause: its version,
    not the jobs."""
    store, c = _gc_rig(tmp_path)
    c.rows = [{k: v for k, v in r.items() if k not in ("runs_dir_hash", "project")}
              for r in c.rows]
    out = admin.gc(c, store=store, yes=True, is_tty=lambda: False, confirm=lambda q: True)
    assert c.deleted == [] and [u["job_id"] for u in out["unattributed"]] == [JOB_A, JOB_C]
    assert {u["reason"] for u in out["unattributed"]} == {
        "the controller predates ownership fields: re-run `lab openshift setup`"}
    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: c)
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: (None, NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: "")
    monkeypatch.setattr(cli, "_ocp_job_store", lambda: store)
    res = CliRunner().invoke(cli.app, ["openshift", "gc", "--yes"])
    assert res.exit_code == 0
    assert f"unattributed: {JOB_A} — the controller predates ownership fields" in res.stderr


def test_gc_never_deletes_this_projects_unfetched_results(tmp_path: Path) -> None:
    """C1: ours by hash, but its outputs never reached this machine -- no local manifest (another
    clone at the same path), a manifest still running here, or one finished here without its
    outputs (a cancel) -- the volume holds the only copy: reported, never deleted."""
    from helpers import make_manifest

    from lab.models import BackendInfo, OpenShiftRuntime

    store, c = _gc_rig(tmp_path)
    mine = c.rows[0]["runs_dir_hash"]
    for jid, state in ((JOB_E, JobState.running), (JOB_F, JobState.cancelled)):
        store.create(make_manifest(jid, "python exp.py").model_copy(update={
            "backend": BackendInfo(provisioner="openshift"), "status": state,
            "openshift": OpenShiftRuntime(namespace=NS)}))
    c.rows = [{"job_id": jid, "state": "succeeded", "terminal_at": "x", "bytes": 3,
               "runs_dir_hash": mine, "project": "proj"} for jid in (JOB_D, JOB_E, JOB_F)]
    out = admin.gc(c, store=store, yes=True, is_tty=lambda: False, confirm=lambda q: True)
    assert c.deleted == [] and out["deleted"] == []
    unfetched = {u["job_id"]: u["reason"] for u in out["unfetched"]}
    assert set(unfetched) == {JOB_D, JOB_E, JOB_F}
    assert "no manifest" in unfetched[JOB_D]
    assert f"lab status {JOB_E}" in unfetched[JOB_E]
    assert f"lab fetch {JOB_F}" in unfetched[JOB_F]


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


def test_list_jobs_asks_for_sizes_only_when_told() -> None:
    """F6: the plain listing sends no ``sizes`` and keeps the ordinary timeout; ``sizes=True``
    sends ``sizes=1`` with the caller's (long) timeout."""
    from lab.openshift.client import ControllerClient

    seen: list[tuple[str, Any, Any]] = []

    class Api:
        def call_api(self, path: str, method: str, **kw: Any) -> _Resp:
            seen.append((path, kw.get("query_params"), kw.get("_request_timeout")))
            return _Resp(200, b"[]")

    c = ControllerClient(Api(), NS, "t")
    assert c.list_jobs() == []
    assert c.list_jobs(sizes=True, timeout=300.0) == []
    (p0, q0, t0), (p1, q1, t1) = seen
    assert p0.endswith("/proxy/v1/jobs") and p1.endswith("/proxy/v1/jobs")
    assert not q0 and t0[1] == 60.0
    assert q1 == [("sizes", "1")] and t1[1] == 300.0


def test_job_state_values_are_what_gc_treats_as_terminal() -> None:
    from lab.openshift.state import TERMINAL

    assert {s.value for s in TERMINAL} == {"succeeded", "failed", "cancelled", "timed_out",
                                           "preempted"}
    assert JobState.running not in TERMINAL


# ------------------------------------------------------------------ fix round 1


def _wheel(tmp_path: Path, name: str, body: bytes = b"PK") -> Path:
    p = tmp_path / name
    p.write_bytes(body)
    return p


def test_setup_replaces_lab_wheel_and_drops_it_when_rerun_without(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAB_OCP_LAB_SPEC", raising=False)
    ops = FakeAdminOps()
    admin.setup(ops, settings(), size="1Gi", lab_wheel=_wheel(tmp_path, "lab-1-py3-none-any.whl"))
    ops.log.clear()
    out = admin.setup(ops, settings(), size="1Gi",
                      lab_wheel=_wheel(tmp_path, "lab-2-py3-none-any.whl"))
    assert ("replace", "ConfigMap", "lab-wheel") in ops.log  # never merged into the old keys
    assert set(ops.objs[("ConfigMap", "lab-wheel")]["binaryData"]) == {"lab-2-py3-none-any.whl"}
    assert "ConfigMap/lab-wheel" in out["applied"] and "removed" not in out

    ops.log.clear()
    out = admin.setup(ops, settings(), size="1Gi")  # no --lab-wheel
    assert ("ConfigMap", "lab-wheel") not in ops.objs and out["removed"] == ["ConfigMap/lab-wheel"]
    spec = ops.objs[("Deployment", "lab-controller")]["spec"]["template"]["spec"]
    assert all(v["name"] != "lab-wheel" for v in spec["volumes"])
    assert all(m["name"] != "lab-wheel" for m in spec["containers"][0]["volumeMounts"])
    assert ("replace", "Deployment", "lab-controller") in ops.log
    out = admin.setup(ops, settings(), size="1Gi")
    assert "removed" not in out  # already gone


def test_config_hash_annotation_rolls_the_controller(tmp_path: Path) -> None:
    from lab.openshift.objects import CONFIG_HASH_ANNOTATION

    def ann(wrapper: str, wheel: tuple[str, bytes] | None) -> str:
        items = namespace_objects(settings(), token="t", wrapper_source=wrapper, lab_wheel=wheel)
        dep = [o for o in items if o["kind"] == "Deployment"][0]
        return str(dep["spec"]["template"]["metadata"]["annotations"][CONFIG_HASH_ANNOTATION])

    base = ann("w", ("a.whl", b"1"))
    assert base == ann("w", ("a.whl", b"1"))
    assert base != ann("w", ("a.whl", b"2"))  # same file name, rebuilt wheel
    assert base != ann("w2", ("a.whl", b"1"))  # new wrapper
    assert base != ann("w", None)


def test_setup_says_when_storage_classes_cannot_be_listed() -> None:
    ops = FakeAdminOps()
    ops.sc_error = KubeError(403, "forbidden")
    with pytest.raises(LabError, match="forbidden") as e:
        admin.setup(ops, OcpSettings(namespace=NS, lab_spec="x"), size="1Gi")
    assert "--storage-class" in str(e.value)
    ops.sc_error = None
    with pytest.raises(LabError) as e2:
        admin.setup(ops, OcpSettings(namespace=NS, lab_spec="x"), size="1Gi")
    assert "forbidden" not in str(e2.value)


def test_pvc_drift_compares_quantities_not_strings() -> None:
    ops = FakeAdminOps()
    admin.setup(ops, settings(), size="1Ti")
    ops.pvc = {"storage_class": "cephfs", "size": "1024Gi"}
    assert "warnings" not in admin.setup(ops, settings(), size="1Ti")
    ops.pvc = {"storage_class": "cephfs", "size": "512Gi"}
    assert "warnings" in admin.setup(ops, settings(), size="1Ti")


# --- _RealAdminOps against a stub `kubernetes.client`


class _ApiErr(Exception):
    def __init__(self, status: int, reason: str = "") -> None:
        super().__init__(reason)
        self.status, self.reason, self.body = status, reason, None


def _stub(monkeypatch: pytest.MonkeyPatch, replies: dict[str, Any]) -> list[tuple[str, str, tuple, dict]]:
    import sys
    import types

    calls: list[tuple[str, str, tuple, dict]] = []

    class Group:
        def __init__(self, name: str) -> None:
            self._name = name

        def __getattr__(self, method: str) -> Any:
            def call(*a: Any, **kw: Any) -> Any:
                calls.append((self._name, method, a, kw))
                r = replies.get(method)
                if isinstance(r, Exception):
                    raise r
                return r
            return call

    pkg = types.ModuleType("kubernetes")
    client = types.ModuleType("kubernetes.client")
    for g in ("CoreV1Api", "RbacAuthorizationV1Api", "AppsV1Api", "StorageV1Api"):
        setattr(client, g, lambda api, g=g: Group(g))
    pkg.client = client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "kubernetes", pkg)
    monkeypatch.setitem(sys.modules, "kubernetes.client", client)
    return calls


def test_real_admin_ops_dispatch_per_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace as NS_

    from lab.openshift import kube

    calls = _stub(monkeypatch, {})
    ops = kube._RealAdminOps(object(), "ns1")
    kinds = {
        "PersistentVolumeClaim": ("CoreV1Api", "persistent_volume_claim"),
        "ServiceAccount": ("CoreV1Api", "service_account"),
        "Secret": ("CoreV1Api", "secret"),
        "ConfigMap": ("CoreV1Api", "config_map"),
        "Service": ("CoreV1Api", "service"),
        "Role": ("RbacAuthorizationV1Api", "role"),
        "RoleBinding": ("RbacAuthorizationV1Api", "role_binding"),
        "Deployment": ("AppsV1Api", "deployment"),
    }
    for kind, (group, noun) in kinds.items():
        obj = {"kind": kind, "metadata": {"name": "n"}}
        assert ops.create(obj) is True
        ops.patch(obj)
        ops.replace(obj)
        assert calls[-3:] == [
            (group, f"create_namespaced_{noun}", ("ns1",), {"body": obj}),
            (group, f"patch_namespaced_{noun}", ("n", "ns1"), {"body": obj}),
            (group, f"replace_namespaced_{noun}", ("n", "ns1"), {"body": obj}),
        ]
    del NS_


def test_real_admin_ops_conflict_errors_and_configmaps(monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.openshift import kube

    calls = _stub(monkeypatch, {"create_namespaced_secret": _ApiErr(409, "exists"),
                                "patch_namespaced_role": _ApiErr(403, "Forbidden"),
                                "delete_namespaced_config_map": _ApiErr(404, "gone")})
    ops = kube._RealAdminOps(object(), "ns1")
    assert ops.create({"kind": "Secret", "metadata": {"name": "s"}}) is False  # 409
    with pytest.raises(KubeError) as e:
        ops.patch({"kind": "Role", "metadata": {"name": "r"}})
    assert e.value.status == 403
    assert ops.delete_configmap("lab-wheel") is False  # already absent
    assert calls[-1][:3] == ("CoreV1Api", "delete_namespaced_config_map", ("lab-wheel", "ns1"))


def test_real_admin_ops_apply_configmap_create_then_patch(monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.openshift import kube

    replies: dict[str, Any] = {}
    calls = _stub(monkeypatch, replies)
    ops = kube._RealAdminOps(object(), "ns1")
    assert ops.apply_configmap("lab-schedule", {"tz": "UTC"}) == "created"
    replies["create_namespaced_config_map"] = _ApiErr(409)
    assert ops.apply_configmap("lab-schedule", {"tz": "UTC"}) == "patched"
    assert calls[-1][1] == "patch_namespaced_config_map" and calls[-1][2] == ("lab-schedule", "ns1")


def test_real_admin_ops_read_pvc_and_default_class(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace as S

    from lab.openshift import kube

    pvc = S(spec=S(storage_class_name="cephfs", resources=S(requests={"storage": "200Gi"})))

    def sc(name: str, prov: str, ann: dict[str, str] | None) -> S:
        return S(metadata=S(name=name, annotations=ann), provisioner=prov)

    replies: dict[str, Any] = {
        "read_namespaced_persistent_volume_claim": pvc,
        "list_storage_class": S(items=[sc("a", "ebs", None),
                                       sc("b", "cephfs.csi.ceph.com", {
                                           "storageclass.kubernetes.io/is-default-class": "true"})]),
    }
    calls = _stub(monkeypatch, replies)
    ops = kube._RealAdminOps(object(), "ns1")
    assert ops.read_pvc("lab-data") == {"storage_class": "cephfs", "size": "200Gi"}
    assert calls[-1][1:3] == ("read_namespaced_persistent_volume_claim", ("lab-data", "ns1"))
    assert ops.default_storage_class() == ("b", "cephfs.csi.ceph.com")
    replies["list_storage_class"] = S(items=[sc("legacy", "nfs", {
        "storageclass.beta.kubernetes.io/is-default-class": "true"})])
    assert ops.default_storage_class() == ("legacy", "nfs")
    replies["list_storage_class"] = S(items=[sc("a", "ebs", None)])
    assert ops.default_storage_class() is None
    replies["list_storage_class"] = _ApiErr(403, "Forbidden")
    with pytest.raises(KubeError) as e:
        ops.default_storage_class()
    assert e.value.status == 403
    replies["read_namespaced_persistent_volume_claim"] = _ApiErr(404)
    assert ops.read_pvc("lab-data") is None


# --- the controller tolerates gc removing a job under it


def test_tick_skips_a_job_directory_removed_by_gc(tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.openshift.controller import Controller

    store = VolumeStore(tmp_path)
    monkeypatch.setattr(store, "job_ids", lambda: [JOB_A])  # listed, then gone: dir never exists
    summary = Controller(store, FakeKube(), OcpSettings(namespace=NS, lab_spec="x")).tick(NOW)
    assert summary.errors == []


# ------------------------------------------------------------------ naming the target (R29)

HOST = "api.sandbox.example.com:6443"


class _HealthyClient(FakeGcClient, FakeSchedClient):
    """A controller client for every operator command: healthz, schedule, list/delete."""

    def __init__(self) -> None:
        FakeGcClient.__init__(self)
        FakeSchedClient.__init__(self, {"H100": 1})

    def healthz(self) -> dict[str, Any]:
        return {"ok": True}


@pytest.mark.parametrize("argv", [
    ["openshift", "setup", "--storage-class", "cephfs"],
    ["openshift", "window", "set", "20:00-08:00", "--tz", "UTC", "--gpus", "H100=4"],
    ["openshift", "window", "show"],
    ["openshift", "gc", "--yes"],
], ids=["setup", "window-set", "window-show", "gc"])
def test_setup_output_names_context_and_cluster(monkeypatch: pytest.MonkeyPatch,
                                                argv: list[str], tmp_path: Path) -> None:
    """R29: the machine-global current-context was switched by something else mid-test. Every
    operator command names what it acts on: in its JSON, and as the first line on stderr."""
    ops, client, asked = FakeAdminOps(), _HealthyClient(), []
    monkeypatch.setattr(cli, "_ocp_job_store", lambda: _gc_store(tmp_path))
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: ("ocp", NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: (asked.append(ctx), HOST)[1])
    monkeypatch.setattr(cli, "_ocp_ops", lambda ns, ctx: ops)
    monkeypatch.setattr(cli, "_ocp_controller_client", lambda ns, ctx: client)
    res = CliRunner().invoke(cli.app, argv)
    assert res.exit_code == 0, res.output
    out = json.loads(res.stdout)
    assert (out["context"], out["cluster"], out["namespace"]) == ("ocp", HOST, NS)
    assert res.stderr.splitlines()[0] == f"[lab] target: context ocp ({HOST}), namespace {NS}"
    assert asked == ["ocp"]


class _RefusingOps(FakeAdminOps):
    """The namespace refuses the operator's ConfigMap calls (RBAC, a quota, an admission hook)."""

    def read_configmap(self, name: str) -> dict[str, str] | None:
        raise KubeError(403, f'configmaps "{name}" is forbidden: User "bob" cannot get resource',
                        reason="Forbidden")

    def apply_configmap(self, name: str, data: dict[str, str]) -> str:
        raise KubeError(403, f'configmaps "{name}" is forbidden: User "bob" cannot patch resource',
                        reason="Forbidden")


def _refusing_client(ns: str, ctx: str | None) -> Any:
    raise KubeError(403, 'secrets "lab-controller-token" is forbidden: User "bob" cannot get '
                    "resource", reason="Forbidden")


@pytest.mark.parametrize(("argv", "ops", "client"), [
    (["openshift", "window", "set", "20:00-08:00", "--tz", "UTC", "--gpus", "H100=4"],
     _RefusingOps, None),
    (["openshift", "window", "show"], _RefusingOps, None),
    (["openshift", "gc", "--yes"], FakeAdminOps, _refusing_client),
], ids=["window-set", "window-show", "gc"])
def test_operator_commands_turn_a_kube_error_into_one_stderr_line(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: list[str], ops: type[FakeAdminOps],
        client: Any) -> None:
    """F-1's sibling commands: a refused API call used to escape as a traceback with an empty
    stdout. It is the structured error setup gives: JSON on stdout, one `error:` line, exit 2."""
    monkeypatch.setattr(cli, "_ocp_job_store", lambda: _gc_store(tmp_path))
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: ("ocp", NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: HOST)
    monkeypatch.setattr(cli, "_ocp_ops", lambda ns, ctx: ops())
    monkeypatch.setattr(cli, "_ocp_controller_client", client or (lambda ns, ctx: _HealthyClient()))
    res = CliRunner().invoke(cli.app, argv)
    assert res.exit_code == 2, res.output
    assert "Traceback" not in res.output and isinstance(res.exception, SystemExit)
    assert json.loads(res.stdout)["error"].startswith("HTTP 403")
    err = [ln for ln in res.stderr.splitlines() if ln.startswith("error:")]
    assert len(err) == 1 and "is forbidden" in err[0]


@pytest.mark.parametrize("argv", [
    ["openshift", "window", "set", "20:00-08:00", "--tz", "UTC", "--gpus", "H100=4"],
    ["openshift", "window", "show"],
], ids=["window-set", "window-show"])
def test_window_commands_work_without_a_controller_client_that_cannot_authenticate(
        monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    """The controller is optional to `window set`/`show` (the ConfigMap is the truth): a client
    that cannot authenticate (production raises `OcpAuthError` when it cannot read the token
    Secret) is no controller, as an unreachable one already was -- not a failed command."""
    from lab.openshift.client import OcpAuthError

    def _unauthenticated(ns: str, ctx: str | None) -> Any:
        raise OcpAuthError("cannot read the controller token Secret; run `oc login`")

    ops = FakeAdminOps()
    admin.set_window(ops, NS, ranges="20:00-08:00", tz="UTC", gpus="H100=4", now=lambda: NOW)
    monkeypatch.setattr(cli, "_ocp_target", lambda ns: ("ocp", NS))
    monkeypatch.setattr(cli, "_ocp_cluster", lambda ctx: HOST)
    monkeypatch.setattr(cli, "_ocp_ops", lambda ns, ctx: ops)
    monkeypatch.setattr(cli, "_ocp_controller_client", _unauthenticated)
    res = CliRunner().invoke(cli.app, argv)
    assert res.exit_code == 0, res.output
    out = json.loads(res.stdout)
    assert "error" not in out and out["schedule"]["tz"] == "UTC"
    assert ops.read_configmap("lab-schedule") == {
        "tz": "UTC", "windows": "20:00-08:00", "gpu_caps": "H100=4", "grace_s": "600"}


def test_target_pins_the_current_context_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no LAB_OCP_CONTEXT the current-context is read once, by name, and used for every
    later call: a switch of the machine-global kubeconfig mid-command cannot split it."""
    import sys
    import types

    from lab.openshift import client as ocp_client

    contexts = [
        {"name": "ocp", "context": {"cluster": "sandbox", "namespace": "team-a"}},
        {"name": "gcp-gpu", "context": {"cluster": "gke", "namespace": "gpu-ns"}},
    ]
    current = {"name": "ocp"}
    config = types.ModuleType("kubernetes.config")
    config.list_kube_config_contexts = (  # type: ignore[attr-defined]
        lambda: (contexts, next(c for c in contexts if c["name"] == current["name"])))
    pkg = types.ModuleType("kubernetes")
    pkg.config = config  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "kubernetes", pkg)
    monkeypatch.setitem(sys.modules, "kubernetes.config", config)
    monkeypatch.delenv("LAB_OCP_CONTEXT", raising=False)
    monkeypatch.delenv("LAB_OCP_NAMESPACE", raising=False)

    assert cli._ocp_target(None) == ("ocp", "team-a")
    current["name"] = "gcp-gpu"  # switched behind our back
    assert ocp_client.ocp_namespace("ocp") == "team-a"  # the pinned name still means ocp
    monkeypatch.setenv("LAB_OCP_CONTEXT", "ocp")
    assert cli._ocp_target("explicit-ns") == ("ocp", "explicit-ns")
    monkeypatch.delenv("LAB_OCP_CONTEXT")
    assert cli._ocp_target(None) == ("gcp-gpu", "gpu-ns")


@pytest.mark.parametrize("raw, host", [
    ("https://api.sandbox.example.com:6443", "api.sandbox.example.com:6443"),
    ("https://user:s3cret@api.x.example.com:6443/k8s/clusters/c-1?token=abc", "api.x.example.com:6443"),
    ("https://api.x.example.com", "api.x.example.com"),
    ("api.x.example.com:443", "api.x.example.com:443"),
    ("https://[2001:db8::1]:6443", "[2001:db8::1]:6443"),
    ("", ""),
    ("https://api.x.example.com:notaport", ""),
])
def test_cluster_is_the_api_server_host_only(raw: str, host: str) -> None:
    from types import SimpleNamespace

    from lab.openshift.client import api_host

    got = api_host(SimpleNamespace(configuration=SimpleNamespace(host=raw)))
    assert got == host
    assert "s3cret" not in got and "token" not in got and "/" not in got


def test_cluster_host_reads_the_pinned_context(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types
    from types import SimpleNamespace

    from lab.openshift import kube

    seen: list[str | None] = []
    monkeypatch.setitem(sys.modules, "kubernetes", types.ModuleType("kubernetes"))
    monkeypatch.setattr(kube, "api_client", lambda *, context=None, in_cluster=False: (
        seen.append(context), SimpleNamespace(configuration=SimpleNamespace(
            host="https://api.sandbox.example.com:6443")))[1])
    assert cli._ocp_cluster("ocp") == HOST and seen == ["ocp"]
