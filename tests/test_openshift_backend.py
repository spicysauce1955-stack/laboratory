"""The laptop side of the OpenShift backend: the controller client, `OpenShiftBackend`, and its
wiring into submit / status / wait / cancel / fetch on both surfaces.

Nothing here reaches a cluster: the backend gets a :class:`FakeControllerClient` through
``client_factory`` (or by monkeypatching ``lab.openshift.client.default_client``, which
``tests/conftest.py`` otherwise refuses), the HTTP mapping is tested against a fake
``ApiClient``, and ``cancel_via_api`` against stub ``kubernetes`` modules.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import time
import types
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from core_fixtures import make_repo
from fastmcp import Client
from fastmcp.exceptions import ToolError
from helpers import make_manifest
from typer.testing import CliRunner

from lab.backends.local import LocalBackend
from lab.backends.openshift import OpenShiftBackend
from lab.cli import app
from lab.core import Lab, LabError, build_backend, job_status_view, resolve_backend_profile
from lab.mcp_server import build_server
from lab.models import (
    BackendInfo,
    CodeRef,
    CostInfo,
    GpuRelease,
    JobManifest,
    JobSpec,
    JobState,
    OpenShiftRequest,
    OpenShiftRuntime,
    ResourceRequest,
    RunSpec,
)
from lab.openshift import client as ocp_client
from lab.openshift.client import (
    ControllerClient,
    ControllerError,
    ControllerUnavailable,
    OcpAuthError,
)
from lab.openshift.gpus import resolve
from lab.openshift.objects import OcpJobSpec, runs_dir_hash
from lab.openshift.state import JobRecord
from lab.store import JobStore

JID = "20261202-101500-a1b2c3"
NS = "lab-ns"
T0 = datetime(2026, 12, 2, 20, 0, tzinfo=UTC)
runner = CliRunner()


# ------------------------------------------------------------------ fakes


def _record(job_id: str, state: str, **extra: Any) -> dict[str, Any]:
    """What ``GET /v1/jobs/{id}`` returns: a JobRecord plus the server's two additions."""
    rec = JobRecord(job_id=job_id, state=JobState(state)).model_dump(mode="json")
    rec["volume_free_bytes"] = 10 << 30
    rec["next_window_at"] = None
    rec.update(extra)
    return rec


def _row(rec: dict[str, Any], *, records: bool = False) -> dict[str, Any]:
    """What ``GET /v1/jobs`` lists for a record (the server's ``_list_jobs``): a summary --
    ``active_close_at`` only while the job holds a segment (``active_job``) -- plus, with
    ``records``, the job's whole ``GET /v1/jobs/{id}`` answer under ``record``."""
    row = {
        "job_id": rec["job_id"], "state": rec["state"], "terminal_at": rec.get("terminal_at"),
        "bytes": None, "runs_dir_hash": None, "project": None,
        "active_close_at": rec.get("active_close_at") if rec.get("active_job") else None,
    }
    if records:
        row["record"] = dict(rec)
    return row


class FakeControllerClient:
    """In-memory stand-in for :class:`ControllerClient`, one method per controller route."""

    def __init__(self, namespace: str = NS) -> None:
        self.namespace = namespace
        self.bundles: dict[str, bytes] = {}
        self.specs: dict[str, OcpJobSpec] = {}
        self.records: dict[str, dict[str, Any]] = {}
        self.job_files: dict[str, dict[str, bytes]] = {}
        self.log_lines: dict[str, list[str]] = {}
        self.points: dict[str, list[dict[str, Any]]] = {}
        self.errors: dict[str, list[BaseException]] = {}
        self.lost_reply: set[str] = set()  # the call lands, then its reply is lost
        self.calls: list[str] = []
        self.hooks: dict[str, Any] = {}  # method -> callable run once when it is entered
        self.log_timeouts: list[float | None] = []  # each logs() call's timeout (None: default)
        self.record_timeouts: list[float | None] = []  # each record() call's (None: default)

    def _enter(self, method: str) -> None:
        self.calls.append(method)
        queued = self.errors.get(method)
        if queued:
            raise queued.pop(0)
        hook = self.hooks.pop(method, None)
        if hook is not None:
            hook()

    def _leave(self, method: str) -> None:
        if method in self.lost_reply:
            self.lost_reply.discard(method)
            raise ControllerUnavailable("connection reset by peer")

    def upload_bundle(self, job_id: str, data: bytes) -> None:
        self._enter("upload_bundle")
        self.bundles[job_id] = bytes(data)
        self._leave("upload_bundle")

    def put_spec(self, spec: OcpJobSpec) -> None:
        self._enter("put_spec")
        self.specs[spec.job_id] = spec
        self.records.setdefault(spec.job_id, _record(spec.job_id, "queued"))
        self._leave("put_spec")

    def record(self, job_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        self.record_timeouts.append(timeout)
        self._enter("record")
        if job_id not in self.records:
            raise ControllerError(404, "no such job")
        return dict(self.records[job_id])

    def logs(self, job_id: str, tail: int | None, *, timeout: float | None = None) -> list[str]:
        self._enter("logs")
        self.log_timeouts.append(timeout)
        lines = self.log_lines.get(job_id, [])
        return list(lines if tail is None else lines[-tail:] if tail > 0 else [])

    def metrics(
        self, job_id: str, names: list[str] | None, since_step: int | None
    ) -> list[dict[str, Any]]:
        self._enter("metrics")
        return [
            p for p in self.points.get(job_id, [])
            if (names is None or p["name"] in names)
            and (since_step is None or p["step"] > since_step)
        ]

    def files(self, job_id: str, include_checkpoints: bool) -> list[dict[str, Any]]:
        self._enter("files")
        out = []
        for path, data in sorted(self.job_files.get(job_id, {}).items()):
            if path.startswith("checkpoint/") and not include_checkpoints:
                continue
            out.append({"path": path, "bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest()})
        return out

    def download(self, job_id: str, path: str, dest: Path) -> None:
        self._enter("download")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.job_files[job_id][path])

    def schedule(self, *, timeout: float | None = None) -> dict[str, Any]:
        return {"schedule": None}

    def list_jobs(self, *, sizes: bool = False, records: bool = False,
                  timeout: float | None = None) -> list[dict[str, Any]]:
        self._enter("list_jobs")
        return [_row(rec, records=records) for rec in self.records.values()]

    def storage(self) -> dict[str, Any]:
        return {"free_bytes": 1, "total_bytes": 2}

    def egress(self, hosts: Any = ()) -> dict[str, Any]:
        return {"index": True, "detail": "ok"}

    def healthz(self) -> dict[str, Any]:
        return {"ok": True}


def _ocp_manifest(
    job_id: str = JID, *, status: JobState = JobState.queued, **run: Any
) -> JobManifest:
    m = make_manifest(job_id, "python exp.py")
    return m.model_copy(update={
        "status": status,
        "backend": BackendInfo(provisioner="openshift"),
        "openshift": OpenShiftRuntime(namespace=NS),
        "run": RunSpec(entrypoint_command="python exp.py", seed=0, **run),
    })


def _seeded(tmp_path: Path, manifest: JobManifest | None = None) -> tuple[
    JobStore, FakeControllerClient, OpenShiftBackend
]:
    home = tmp_path / "runs"
    store = JobStore(home)
    store.create(manifest or _ocp_manifest())
    fake = FakeControllerClient()
    return store, fake, OpenShiftBackend(home, tmp_path, client_factory=lambda: fake)


def _members(data: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        return t.getnames()


def _finished(fake: FakeControllerClient, state: str = "succeeded", **files: bytes) -> None:
    fake.records[JID] = _record(
        JID, state, exit_code=0 if state == "succeeded" else 1, segments=2,
        started_at=T0.isoformat(), ended_at=(T0 + timedelta(hours=1)).isoformat(),
        run_seconds=3000.0, gpu_seconds=6200.0,
        end_reason=None if state == "succeeded" else "exited 1",
    )
    fake.job_files[JID] = {f"run/{k.replace('__', '.')}": v for k, v in files.items()}
    fake.log_lines[JID] = ["== lab segment 1 ==", "hello", "== lab segment 2 ==", "done"]


# ------------------------------------------------------------------ submit


def test_submit_uploads_bundle_without_dotenv_and_records_zero_cost(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {
        "exp.py": "print(1)\n",
        ".env": "LAB_R2_BUCKET=real-bucket\n",
        "sub/.env": "TOKEN=abc\n",
        ".env.example": "LAB_R2_BUCKET=\n",
    })
    (repo / ".env.local").write_text("TOKEN=s3cret\n")  # untracked, not ignored: a dirty tree
    monkeypatch.chdir(repo)
    fake = FakeControllerClient()
    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: fake), repo=repo,
              home=home)
    provisioner, res = resolve_backend_profile("openshift", ResourceRequest(
        accelerators="H100:2", timeout="2h", cpus=8, memory="64GB",
        openshift=OpenShiftRequest(mounts=["datasets:/data:ro"], secret_env=["hf-token"]),
    ))
    assert provisioner == "openshift"

    job_id = lab.submit(JobSpec(command="python exp.py", seed=7, resources=res), preflight=False)

    names = _members(fake.bundles[job_id])
    assert "./exp.py" in names and "./uv.lock" in names
    assert "./.env.example" in names  # placeholders only; kept
    leaked = [n for n in names if Path(n).name in (".env", ".env.local")]
    assert leaked == [], f".env files reached the bundle: {leaked}"
    spec = fake.specs[job_id]
    assert spec.job_id == job_id
    assert spec.project == "repo"  # R24: always set, from current_project()
    assert spec.runs_dir_hash == runs_dir_hash(home)
    assert spec.gpu == resolve("H100:2")
    assert (spec.cpus, spec.memory, spec.timeout_s) == (8, "64GB", 7200)
    assert spec.mounts == ["datasets:/data:ro"] and spec.secret_env == ["hf-token"]
    # The pod gets the experiment contract's seed and run id, as every other backend gives them,
    # as env — the stored command is exactly the manifest's entrypoint.
    assert spec.env == {"LAB_SEED": "7", "LAB_RUN_ID": job_id}
    assert spec.command == "python exp.py"
    m = lab.manifest(job_id)
    assert m.backend.provisioner == "openshift" and m.status is JobState.queued
    assert m.code.git_dirty and m.code.git_commit
    assert m.cost == CostInfo(
        hourly_usd=0.0, compute_hourly_usd=0.0, hourly_basis="openshift internal (not billed)"
    )
    assert m.openshift == OpenShiftRuntime(namespace=NS)
    assert abs(spec.expires_at - (m.created_at + timedelta(days=7))) < timedelta(seconds=5)
    assert fake.calls == ["upload_bundle", "put_spec"]


def test_a_big_bundle_warns_with_its_largest_files(tmp_path, monkeypatch, capsys):
    """P3 (live): a 150 MB bundle took 255 s through the tunnel. Over the warning size, one
    stderr line names the bundle's size and its three largest files, and says to git-ignore
    data; the job is still submitted."""
    import os

    import lab.backends.openshift as backend_mod

    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    data = repo / "data"
    data.mkdir()
    for name, size in (("a.bin", 30_000), ("b.bin", 20_000), ("c.bin", 10_000),
                       ("d.bin", 5_000)):
        (data / name).write_bytes(os.urandom(size))  # random: it does not compress away
    monkeypatch.chdir(repo)
    monkeypatch.setattr(backend_mod, "BUNDLE_WARN_BYTES", 40_000)
    fake = FakeControllerClient()
    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: fake), repo=repo,
              home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest())
    job_id = lab.submit(JobSpec(command="python exp.py", resources=res), preflight=False)
    assert job_id in fake.specs  # a warning, never a refusal
    out = capsys.readouterr()
    lines = [ln for ln in out.err.splitlines() if "code bundle" in ln]
    assert len(lines) == 1, out.err
    [line] = lines
    assert line.startswith(f"[lab] {job_id}: ")
    assert re.search(r"code bundle is [\d.]+ KiB", line), line
    assert line.index("data/a.bin") < line.index("data/b.bin") < line.index("data/c.bin")
    assert "d.bin" not in line and "git-ignore" in line
    assert "code bundle" not in out.out

    monkeypatch.setattr(backend_mod, "BUNDLE_WARN_BYTES", 50 << 20)  # the real threshold
    lab.submit(JobSpec(command="python exp.py", resources=res), preflight=False)
    assert "code bundle" not in capsys.readouterr().err


def test_a_big_bundle_warning_that_cannot_list_its_files_still_warns_and_submits(
    tmp_path, monkeypatch, capsys
):
    """Task 15 review: naming the largest files re-reads the bundle; if that fails, the warning
    degrades to the size alone and the submit goes ahead -- a warning never fails a job."""
    import os
    import tarfile as tarfile_mod

    import lab.backends.openshift as backend_mod

    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    (repo / "data.bin").write_bytes(os.urandom(50_000))
    monkeypatch.chdir(repo)
    monkeypatch.setattr(backend_mod, "BUNDLE_WARN_BYTES", 40_000)

    def unreadable(bundle: Path, k: int) -> list[tuple[str, int]]:
        raise tarfile_mod.ReadError("unexpected end of data")

    monkeypatch.setattr(backend_mod, "_largest", unreadable)
    fake = FakeControllerClient()
    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: fake), repo=repo,
              home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest())
    job_id = lab.submit(JobSpec(command="python exp.py", resources=res), preflight=False)
    assert job_id in fake.specs and job_id in fake.bundles
    assert lab.manifest(job_id).status is not JobState.failed
    [line] = [ln for ln in capsys.readouterr().err.splitlines() if "code bundle" in ln]
    assert line.startswith(f"[lab] {job_id}: ") and re.search(r"code bundle is [\d.]+ KiB", line)
    assert "largest files" not in line and "git-ignore" in line


def test_the_bundle_warning_threshold_is_50_mib():
    import lab.backends.openshift as backend_mod

    assert backend_mod.BUNDLE_WARN_BYTES == 50 << 20


def test_submit_from_a_snapshot_directory_tars_it_without_dotenv(tmp_path):
    """`confirm` / a pinned code_ref launches from an extracted tree under runs/_code_ref,
    which is not a work tree of its own (it sits inside the project's): tar the directory."""
    outer = make_repo(tmp_path)
    tree = outer / "runs" / "_code_ref" / ("a" * 40)
    tree.mkdir(parents=True)
    (tree / "exp.py").write_text("print(2)\n")
    (tree / ".env").write_text("SECRET=1\n")
    (tree / "uv.lock").write_text("lock\n")
    fake = FakeControllerClient()
    b = OpenShiftBackend(outer / "runs", tree, client_factory=lambda: fake)
    store = JobStore(outer / "runs")
    m = _ocp_manifest()
    store.create(m)
    b.submit(m)
    names = _members(fake.bundles[JID])
    assert "./exp.py" in names and not [n for n in names if Path(n).name == ".env"]


@pytest.mark.parametrize("where, exc", [
    ("upload_bundle", ControllerUnavailable("HTTP 503: no endpoints available")),
    ("put_spec", ControllerError(400, "invalid spec: gpu: field required")),
    ("factory", OcpAuthError("HTTP 401 from the API server")),
])
def test_a_failed_submit_leaves_the_manifest_failed_never_queued(tmp_path, monkeypatch, where,
                                                                 exc):
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    fake = FakeControllerClient()
    if where != "factory":
        fake.errors[where] = [exc]

    def factory() -> FakeControllerClient:
        if where == "factory":
            raise exc
        return fake

    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo, client_factory=factory), repo=repo, home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest())
    with pytest.raises(LabError) as raised:
        lab.submit(JobSpec(command="python exp.py", resources=res), preflight=False)
    [job_id] = JobStore(home).list_job_ids()
    assert job_id in str(raised.value)
    m = JobStore(home).read_manifest(job_id)
    assert m.status is JobState.failed and m.ended_at is not None
    assert m.end_reason and "openshift" in m.end_reason.lower()
    assert not fake.specs


def test_a_lost_spec_reply_is_checked_against_the_controller(tmp_path, monkeypatch):
    """The spec landed but its reply did not: the controller has the job, so it was accepted —
    marking it failed would leave a job running on the cluster that nothing here tracks."""
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    fake = FakeControllerClient()
    fake.lost_reply.add("put_spec")
    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: fake), repo=repo,
              home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest())
    job_id = lab.submit(JobSpec(command="python exp.py", resources=res), preflight=False)
    assert lab.manifest(job_id).status is JobState.queued
    assert "record" in fake.calls


def test_a_lost_spec_reply_that_cannot_be_checked_is_cancelled_on_the_cluster(tmp_path,
                                                                             monkeypatch):
    """Reply lost AND the read-back cannot answer: the spec may have landed. Recorded as failed
    here, so it is also marked cancelled on the cluster — it must never run untracked."""
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    fake = FakeControllerClient()
    fake.lost_reply.add("put_spec")
    fake.errors["record"] = [ControllerUnavailable("HTTP 503: no endpoints available")]
    cancelled: list[str] = []
    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed",
                        lambda j: cancelled.append(j) or ocp_client.CancelResult("confirmed", ""))
    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: fake), repo=repo,
              home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest())
    with pytest.raises(LabError):
        lab.submit(JobSpec(command="python exp.py", resources=res), preflight=False)
    [job_id] = JobStore(home).list_job_ids()
    assert cancelled == [job_id]
    m = JobStore(home).read_manifest(job_id)
    assert m.status is JobState.failed and "marked cancelled" in (m.end_reason or "")


def test_submit_preflight_runs_the_openshift_checks_not_the_vast_ones(tmp_path, monkeypatch):
    seen: list[Any] = []

    def fake_preflight(cloud: str | None, res: ResourceRequest, *, home: Path | None = None,
                       repo: Path | None = None, ocp_context: str | None = None):
        seen.append(cloud)
        return []

    monkeypatch.setattr("lab.doctor.preflight", fake_preflight)
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    fake = FakeControllerClient()
    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: fake), repo=repo,
              home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest())
    lab.submit(JobSpec(command="python exp.py", resources=res))
    assert seen == ["openshift"]


def test_preflight_and_submit_use_one_context_resolved_once(tmp_path, monkeypatch):
    """final2 M9: with LAB_OCP_CONTEXT unset, preflight and submit each read the machine-global
    current context -- a switch in between checked cluster A and submitted to cluster B. The
    backend resolves it once; the preflight is given that context and the submit's client is
    built on it, whatever the current context says by then."""
    monkeypatch.delenv("LAB_OCP_CONTEXT", raising=False)
    answers = iter(["ctx-a", "ctx-b", "ctx-b"])
    monkeypatch.setattr(ocp_client, "current_context", lambda: next(answers))
    seen: list[str | None] = []
    monkeypatch.setattr("lab.doctor.preflight",
                        lambda *a, ocp_context=None, **k: (seen.append(ocp_context), [])[1])
    fake = FakeControllerClient()
    built: list[str | None] = []
    monkeypatch.setattr(ocp_client, "default_client",
                        lambda context=None: (built.append(context), fake)[1])
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo), repo=repo, home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest())
    lab.submit(JobSpec(command="python exp.py", resources=res))
    assert seen == ["ctx-a"] and built == ["ctx-a"]
    monkeypatch.setenv("LAB_OCP_CONTEXT", "pinned")  # the setting wins, as it always has
    assert OpenShiftBackend(home, repo).context_pin() == "pinned"


def test_the_doctors_connection_uses_the_pinned_context(monkeypatch):
    from lab.openshift import checks

    asked: list[str | None] = []
    monkeypatch.setattr(ocp_client, "connect",
                        lambda context=None: (asked.append(context), "conn")[1])
    assert checks._conn({"ocp_context": "ctx-a"}) == "conn"
    assert checks._conn({}) == "conn"
    assert asked == ["ctx-a", None]


# ------------------------------------------------------------------ status


def test_paused_record_maps_to_paused_manifest_with_reason_and_next_window(tmp_path):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    nxt = T0 + timedelta(hours=20)
    fake.records[JID] = _record(
        JID, "paused", paused_reason="window_closed", segments=1, run_seconds=3400.0,
        gpu_seconds=7000.0, started_at=T0.isoformat(), next_window_at=nxt.isoformat(),
        last_checkpoint_bytes=123, volume_free_bytes=5 << 30,
        gpu_release=[{"segment": 1, "at": T0.isoformat(), "outcome": "confirmed"}],
    )
    assert b.status(JID) is JobState.paused
    m = store.read_manifest(JID)
    assert m.status is JobState.paused and m.ended_at is None
    assert m.started_at == T0
    o = m.openshift
    assert o is not None and o.namespace == NS
    assert (o.paused_reason, o.next_window_at, o.segments) == ("window_closed", nxt, 1)
    assert (o.run_seconds, o.gpu_seconds) == (3400.0, 7000.0)
    assert (o.checkpoint_bytes, o.volume_free_bytes) == (123, 5 << 30)
    assert [r.outcome for r in o.gpu_release] == ["confirmed"]
    # and back to running at the next window, with the reason cleared
    fake.records[JID] = _record(JID, "running", segments=2, started_at=T0.isoformat())
    assert b.status(JID) is JobState.running
    m = store.read_manifest(JID)
    assert m.openshift is not None and m.openshift.paused_reason is None
    assert m.openshift.segments == 2


def test_an_unrecognised_controller_state_keeps_the_recorded_one(tmp_path):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    fake.records[JID] = _record(JID, "running", segments=3)
    fake.records[JID]["state"] = "hibernating"  # a newer controller's state
    assert b.status(JID) is JobState.running
    assert store.read_manifest(JID).openshift.segments == 3  # type: ignore[union-attr]


def test_terminal_fetches_outputs_before_writing_status(tmp_path):
    """The success transition audits output/effective_config.json; were the status written
    first, the audit would see no file and a run that ignored a config key would read green."""
    manifest = _ocp_manifest(
        status=JobState.running, resolved_config={"alpha": 1}, config_overrides=["alpha"]
    )
    store, fake, b = _seeded(tmp_path, manifest)
    _finished(fake, __lab_success=b"", effective_config__json=b'{"beta": 2}')
    assert b.status(JID) is JobState.failed
    m = store.read_manifest(JID)
    assert m.unconsumed_config == ["alpha"]
    assert m.end_reason and "unconsumed config keys" in m.end_reason
    assert (store.output_dir(JID) / "effective_config.json").exists()


def test_a_clean_finish_lands_outputs_logs_metrics_and_cost(tmp_path):
    manifest = _ocp_manifest(
        status=JobState.running, resolved_config={"alpha": 1}, config_overrides=["alpha"]
    )
    store, fake, b = _seeded(tmp_path, manifest)
    _finished(
        fake,
        __lab_success=b"",
        effective_config__json=b'{"alpha": 1}',
        results__csv=b"seed,x\n0,1\n",
        metrics__jsonl=b'{"name": "loss", "value": 0.5, "step": 1}\n',
    )
    assert b.status(JID) is JobState.succeeded
    m = store.read_manifest(JID)
    out = store.output_dir(JID)
    assert (out / "results.csv").read_text() == "seed,x\n0,1\n"
    assert m.final_metrics == {"loss": 0.5}
    assert m.exit_code == 0 and m.ended_at == T0 + timedelta(hours=1)
    assert store.logs_path(JID).read_text().splitlines()[-1] == "done"
    assert sorted(a.name for a in m.artifacts) == [
        "effective_config.json", "metrics.jsonl", "results.csv"
    ]  # sentinels are not artifacts
    assert m.cost is not None and m.cost.hourly_usd == 0.0 and m.cost.actual_usd == 0.0
    assert m.cost.duration_seconds == 3000.0
    assert m.openshift is not None and m.openshift.gpu_seconds == 6200.0
    calls_before = list(fake.calls)
    assert b.status(JID) is JobState.succeeded
    assert fake.calls == calls_before  # terminal: no more controller round trips


def test_success_without_its_sentinel_is_not_success(tmp_path):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _finished(fake, results__csv=b"seed\n0\n")  # no run/.lab_success came back
    assert b.status(JID) is JobState.failed
    assert ".lab_success" in (store.read_manifest(JID).end_reason or "")


def test_a_failed_output_fetch_defers_the_terminal_state(tmp_path, capsys):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _finished(fake, __lab_success=b"")
    fake.errors["files"] = [ControllerUnavailable("HTTP 503: no endpoints available")]
    assert b.status(JID) is JobState.running  # not terminal until the outputs are here
    assert "could not be fetched" in capsys.readouterr().err
    assert store.read_manifest(JID).status is JobState.running
    assert b.status(JID) is JobState.succeeded  # the next poll retries


def test_controller_unavailable_keeps_recorded_state(tmp_path, capsys):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    fake.errors["record"] = [ControllerUnavailable("HTTP 503: no endpoints available")]
    before = store.read_manifest(JID)
    assert b.status(JID) is JobState.running
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1 and "unavailable" in err
    assert store.read_manifest(JID) == before


def test_status_auth_expiry_says_log_in_again(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    store = JobStore(repo / "runs")
    store.create(_ocp_manifest(status=JobState.running))
    fake = FakeControllerClient()
    fake.records[JID] = _record(JID, "running")
    fake.errors["record"] = [OcpAuthError("HTTP 401 Unauthorized from the API server")]
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    result = runner.invoke(app, ["status", JID])
    assert result.exit_code == 1, result.output
    assert "oc login" in result.stderr
    assert store.read_manifest(JID).status is JobState.running


def test_auth_error_always_names_oc_login():
    assert "oc login" in str(OcpAuthError("HTTP 403"))


def test_wait_survives_auth_expiry(tmp_path, capsys):
    """Review Focus #5: a token expiring during a long `lab wait` is "no news yet" — the wait
    neither exits early nor misreports; it warns on stderr, at most once per 10 minutes."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _finished(fake, __lab_success=b"")
    fake.errors["record"] = [OcpAuthError("HTTP 401"), OcpAuthError("HTTP 401")]
    lab = Lab(backend=b, repo=tmp_path, home=tmp_path / "runs")
    summary = lab.wait_summary([JID], interval=0.01, timeout=30)
    assert summary["all_terminal"] and summary["jobs"][0]["state"] == "succeeded"
    assert summary["teardown_unconfirmed"] == [] and summary["teardown_leaks"] == []
    assert fake.calls.count("record") == 3
    err = capsys.readouterr().err
    assert err.count("oc login") == 1


def test_wait_survives_a_kubeconfig_that_no_longer_reaches_the_jobs_cluster(tmp_path, capsys):
    """final2 M3: the refusal of a job-scoped call whose recorded context is gone or repointed
    (R29/I3) used to escape ``wait_summary`` -- a traceback and exit 1, the "gave up on
    --timeout" code. It is "no news yet" now, like an expired login, said on stderr once per
    10 minutes; the wait goes on and sees the job finish once the kubeconfig is fixed."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _finished(fake, __lab_success=b"")
    refusal = ocp_client.OcpContextError(
        f"job {JID} was submitted to {HOST_A} through kubeconfig context 'ocp-a', namespace "
        f"{NS}; your kubeconfig context 'ocp-a' now points at {HOST_B} -- fix the kubeconfig, "
        f"or set LAB_OCP_CONTEXT to a context that points at {HOST_A}")
    fake.errors["record"] = [refusal, refusal]
    lab = Lab(backend=b, repo=tmp_path, home=tmp_path / "runs")
    summary = lab.wait_summary([JID], interval=0.01, timeout=30)
    assert summary["all_terminal"] and summary["jobs"][0]["state"] == "succeeded"
    err = capsys.readouterr().err
    assert err.count("now points at") == 1 and "kubeconfig reaches that cluster again" in err
    assert isinstance(refusal, LabError)


def test_cli_wait_survives_auth_expiry_and_exits_0(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    JobStore(repo / "runs").create(_ocp_manifest(status=JobState.paused))
    fake = FakeControllerClient()
    _finished(fake, __lab_success=b"")
    fake.errors["record"] = [OcpAuthError("HTTP 401"), OcpAuthError("HTTP 401")]
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    result = runner.invoke(app, ["wait", JID, "--interval", "0.01", "--timeout", "30"])
    assert result.exit_code == 0, result.output
    assert result.stderr.count("oc login") == 1
    assert json.loads(result.stdout)["jobs"][0]["state"] == "succeeded"


# ------------------------------------------------------------------ logs / metrics


def test_logs_and_metrics_of_a_live_job_come_from_the_controller(tmp_path):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    fake.log_lines[JID] = ["a", "b", "c"]
    fake.points[JID] = [
        {"name": "loss", "value": 1.0, "step": 1, "wall_time": 1.0},
        {"name": "loss", "value": 0.5, "step": 2, "wall_time": 2.0},
        {"name": "acc", "value": 0.1, "step": 2, "wall_time": 2.0},
    ]
    lab = Lab(backend=b, repo=tmp_path, home=tmp_path / "runs")
    assert lab.logs(JID, tail=2) == ["b", "c"]
    view = lab.metrics_view(JID, names=["loss"], since_step=1)
    assert view["series"] == {"loss": [{"step": 2, "value": 0.5, "wall_time": 2.0}]}
    assert lab.metrics(JID)["acc"][0]["value"] == 0.1


# ------------------------------------------------------------------ cancel


def test_cancel_records_release_outcome(tmp_path, monkeypatch):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    store.update_manifest(JID, openshift=OpenShiftRuntime(namespace=NS, segments=2))
    asked: list[str] = []

    def fake_cancel(job_id: str) -> ocp_client.CancelResult:
        asked.append(job_id)
        return ocp_client.CancelResult("unknown", "1 pod(s) still present after 60s")

    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", fake_cancel)
    assert b.cancel(JID) is JobState.cancelled
    assert asked == [JID]
    m = store.read_manifest(JID)
    assert m.status is JobState.cancelled and m.end_reason == "cancelled by user"
    assert m.teardown_status is None  # nothing rented: no FR-C2 alarm
    [rel] = m.openshift.gpu_release  # type: ignore[union-attr]
    assert (rel.segment, rel.outcome) == (2, "unknown") and "still present" in (rel.detail or "")
    lab = Lab(backend=b, repo=tmp_path, home=tmp_path / "runs")
    summary = lab.wait_summary([JID], interval=0.01, timeout=5)
    assert summary["teardown_unconfirmed"] == [] and summary["teardown_unknown"] == []
    assert b.cancel(JID) is JobState.cancelled and asked == [JID]  # terminal: idempotent


def test_cancel_of_locally_terminal_job_still_cancels_a_live_controller_record(
    tmp_path, monkeypatch, capsys
):
    """F3: `lab cancel` of a job already terminal here returned at once -- while the controller's
    own record of it could still be live (e.g. `paused` after a reconcile deleted its Job), and
    would have been started again at the next window. It now asks the controller, cancels a live
    record there, and says so on stderr; the local verdict never changes."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.failed))
    store.update_manifest(JID, end_reason="pod lost: failed",
                          openshift=OpenShiftRuntime(namespace=NS, segments=2))
    fake.records[JID] = _record(JID, "paused", segments=2, paused_reason="window_closed")
    asked: list[str] = []

    def fake_cancel(job_id: str) -> ocp_client.CancelResult:
        asked.append(job_id)
        return ocp_client.CancelResult("confirmed", "no segment Job existed; nothing held a GPU")

    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", fake_cancel)
    assert b.cancel(JID) is JobState.failed
    assert asked == [JID]
    m = store.read_manifest(JID)
    assert (m.status, m.end_reason) == (JobState.failed, "pod lost: failed")  # unchanged
    [rel] = m.openshift.gpu_release  # type: ignore[union-attr]
    assert (rel.segment, rel.outcome) == (2, "confirmed") and "paused" in (rel.detail or "")
    err = capsys.readouterr().err
    assert f"[lab] {JID}:" in err and "paused" in err and "cancelled it on the cluster" in err
    assert capsys.readouterr().out == ""  # stdout carries only JSON

    # The controller's record is terminal too: nothing to send.
    fake.records[JID] = _record(JID, "cancelled")
    assert b.cancel(JID) is JobState.failed and asked == [JID]
    # The controller cannot answer: best effort -- nothing sent, nothing raised.
    fake.errors["record"] = [ControllerUnavailable("no running lab-controller pod")]
    assert b.cancel(JID) is JobState.failed and asked == [JID]
    fake.errors["record"] = [OcpAuthError("HTTP 401")]
    assert b.cancel(JID) is JobState.failed and asked == [JID]
    # No record at all (another namespace, a wiped volume): nothing to send.
    del fake.records[JID]
    assert b.cancel(JID) is JobState.failed and asked == [JID]
    assert len(store.read_manifest(JID).openshift.gpu_release) == 1  # type: ignore[union-attr]


def test_a_late_cancel_that_cannot_ask_the_controller_says_so(tmp_path, monkeypatch, capsys):
    """Task 15 review: a late cancel whose read of the controller's record fails -- for any
    reason but a 404, which means there is no record to cancel -- says so in one stderr line:
    the controller may hold a live record it starts again. The local verdict stands, and the
    read is short (a dead controller must not hold `lab cancel` for a whole request's 60 s)."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.failed))
    fake.records[JID] = _record(JID, "paused", segments=1)
    asked: list[str] = []
    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed",
                        lambda job_id: asked.append(job_id))  # never reached: nothing to send
    for exc in (ControllerUnavailable("no running lab-controller pod"),
                OcpAuthError("HTTP 401 Unauthorized"),
                ControllerError(500, "internal error"),
                RuntimeError("a bug")):
        fake.errors["record"] = [exc]
        assert b.cancel(JID) is JobState.failed
        out = capsys.readouterr()
        assert out.out == ""  # stdout carries only JSON
        [line] = out.err.splitlines()
        assert line.startswith(f"[lab] could not ask the controller whether {JID} is still live (")
        assert ocp_client.without_login_hint(str(exc)) in line
        assert line.count("oc login") == 1  # the hint is said once, at the end
        assert line.endswith(") — if it restarts, cancel again after `oc login`")
    assert asked == []
    assert store.read_manifest(JID).status is JobState.failed
    assert fake.record_timeouts and all(
        t is not None and t <= 10 for t in fake.record_timeouts)

    del fake.records[JID]  # a 404: no record on the controller, nothing to cancel, nothing said
    assert b.cancel(JID) is JobState.failed
    assert capsys.readouterr().err == ""


def test_cli_late_cancel_without_a_controller_exits_0_with_the_local_state(tmp_path,
                                                                           monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    store = JobStore(repo / "runs")
    store.create(_ocp_manifest(status=JobState.succeeded))
    fake = FakeControllerClient()
    fake.errors["record"] = [ControllerUnavailable("no running lab-controller pod")]
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    result = runner.invoke(app, ["cancel", JID])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["state"] == "succeeded"
    assert "could not ask the controller whether" in result.stderr
    assert store.read_manifest(JID).status is JobState.succeeded


def test_a_late_cancel_the_cluster_refuses_is_said_not_raised(tmp_path, monkeypatch, capsys):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.succeeded))
    fake.records[JID] = _record(JID, "running", segments=1)

    def refused(job_id: str) -> ocp_client.CancelResult:
        raise OcpAuthError("the cluster forbade recording the cancel (HTTP 403)")

    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", refused)
    assert b.cancel(JID) is JobState.succeeded
    err = capsys.readouterr().err
    assert "running" in err and "HTTP 403" in err and "could not" in err
    assert store.read_manifest(JID).status is JobState.succeeded


def test_a_cancel_the_cluster_refuses_leaves_the_job_alone(tmp_path, monkeypatch):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))

    def refused(job_id: str) -> ocp_client.CancelResult:
        raise OcpAuthError("HTTP 401")

    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", refused)
    with pytest.raises(OcpAuthError):
        b.cancel(JID)
    assert store.read_manifest(JID).status is JobState.running


# ------------------------------------------------------------------ profile


@pytest.mark.parametrize("field, value, flag", [
    ("cloud", "gcp", "--cloud"),
    ("region", "us-east1", "--region"),
    ("zone", "us-east1-b", "--zone"),
    ("use_spot", True, "--spot"),
    ("max_hourly_usd", 1.5, "--price-cap"),
    ("price_cap_strict", True, "--price-cap-strict"),
    ("accelerator_pool", "H100:1,A100:1", "--accelerator-pool"),
    ("max_launch_attempts", 3, "--max-launch-attempts"),
    ("provision_timeout", "10m", "--provision-timeout"),
    ("disk_size", 100, "--disk-size"),
])
def test_profile_refuses_cloud_flags_for_openshift(field, value, flag):
    with pytest.raises(LabError) as e:
        resolve_backend_profile("openshift", ResourceRequest(**{field: value}))
    assert flag in str(e.value)


def test_profile_refuses_gpus_without_accelerators():
    with pytest.raises(LabError, match="--accelerators H100:N"):
        resolve_backend_profile("openshift", ResourceRequest(gpus=2))
    with pytest.raises(LabError, match="--gpus"):
        resolve_backend_profile("openshift", ResourceRequest(gpus=2, accelerators="H100:4"))
    _, res = resolve_backend_profile("openshift", ResourceRequest(gpus=2, accelerators="H100:2"))
    assert res.accelerators == "H100:2"


@pytest.mark.parametrize("res, match", [
    (ResourceRequest(accelerators="Q9000:1"), "unknown GPU"),
    (ResourceRequest(accelerators="H100:0"), "bad GPU count"),
    (ResourceRequest(openshift=OpenShiftRequest(mounts=["data:relative"])), "absolute"),
    (ResourceRequest(openshift=OpenShiftRequest(mounts=["a:/d", "b:/d"])), "same path"),
    (ResourceRequest(openshift=OpenShiftRequest(secret_env=["Not_A_Name"])), "--secret-env"),
    (ResourceRequest(openshift=OpenShiftRequest(expires="soon")), "--expires"),
    (ResourceRequest(memory="8+"), "memory"),
    (ResourceRequest(timeout="3h30"), "timeout"),
])
def test_profile_validates_openshift_requests(res, match):
    with pytest.raises(LabError, match=match):
        resolve_backend_profile("openshift", res)


def test_profile_defaults_for_openshift():
    provisioner, res = resolve_backend_profile("openshift", ResourceRequest())
    assert provisioner == "openshift"
    assert res.accelerators is None  # R12: CPU-only, still windowed
    assert res.openshift == OpenShiftRequest(expires="7d")
    _, res = resolve_backend_profile("openshift", ResourceRequest(
        accelerators="H100:1", openshift=OpenShiftRequest(expires="+2d", mounts=["d:/d"])))
    assert res.openshift == OpenShiftRequest(mounts=["d:/d"], expires="+2d")


@pytest.mark.parametrize("backend", ["local", "skypilot", "cpu"])
@pytest.mark.parametrize("req", [
    OpenShiftRequest(mounts=["data:/data"]),
    OpenShiftRequest(secret_env=["hf"]),
    OpenShiftRequest(expires="3d"),
])
def test_profile_refuses_openshift_flags_for_other_backends(backend, req):
    with pytest.raises(LabError, match="--backend openshift"):
        resolve_backend_profile(backend, ResourceRequest(openshift=req))
    resolve_backend_profile(backend, ResourceRequest(openshift=OpenShiftRequest()))  # empty: fine


def test_build_backend_maps_openshift(tmp_path):
    assert isinstance(build_backend("openshift", home=tmp_path, repo=tmp_path), OpenShiftBackend)


@pytest.mark.parametrize("command", ["submit", "sweep"])
def test_cli_submit_and_sweep_refuse_cloud_flags_with_openshift(tmp_path, monkeypatch, command):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    args = [command, "-c", "true", "--backend", "openshift", "--region", "x"]
    if command == "sweep":
        args += ["--seeds", "0-1"]
    result = runner.invoke(app, args)
    assert result.exit_code == 1 and "--region" in result.output
    assert not (repo / "runs").exists() or not any((repo / "runs").iterdir())


def test_cli_submit_passes_openshift_options_through(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    fake = FakeControllerClient()
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    monkeypatch.setattr("lab.doctor.preflight", lambda *a, **k: [])
    result = runner.invoke(app, [
        "submit", "-c", "python exp.py", "--backend", "openshift", "--accelerators", "H100:1",
        "--mount", "data:/data:ro", "--mount", "w:/weights", "--secret-env", "hf",
        "--expires", "3d",
    ])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    spec = fake.specs[payload["job_id"]]
    assert spec.mounts == ["data:/data:ro", "w:/weights"] and spec.secret_env == ["hf"]
    m = JobStore(repo / "runs").read_manifest(payload["job_id"])
    assert m.resources.openshift == OpenShiftRequest(
        mounts=["data:/data:ro", "w:/weights"], secret_env=["hf"], expires="3d"
    )
    assert abs(spec.expires_at - (m.created_at + timedelta(days=3))) < timedelta(seconds=5)


def test_mcp_submit_passes_openshift_options_through(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    fake = FakeControllerClient()
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    home = repo / "runs"
    server = build_server(Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home))

    async def go() -> Any:
        async with Client(server) as c:
            return await c.call_tool("submit", {
                "command": "python exp.py", "backend": "openshift", "mount": ["d:/d"],
                "secret_env": ["hf"], "expires": "2d", "preflight": False,
            })

    job_id = asyncio.run(go()).data["job_id"]
    assert fake.specs[job_id].mounts == ["d:/d"] and fake.specs[job_id].secret_env == ["hf"]


# ------------------------------------------------------------------ register (R6)


def test_cli_register_refuses_openshift_pointing_at_submit(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("LAB_QUEUE_DIR", str(tmp_path / "queue"))
    for cmd in (["register"], ["register-sweep", "--grid", "a=1,2"]):
        result = runner.invoke(app, [*cmd, "-c", "true", "--expires", "+1d", "--backend",
                                     "openshift"])
        assert result.exit_code == 1, result.output
        assert "lab submit --backend openshift" in result.output
    assert not (tmp_path / "queue").exists() or not list((tmp_path / "queue").rglob("*.json"))


@pytest.mark.parametrize("tool, extra", [("register", {}),
                                         ("register_sweep", {"grid": {"a": [1, 2]}})])
def test_mcp_register_refuses_openshift(tmp_path, monkeypatch, tool, extra):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("LAB_QUEUE_DIR", str(tmp_path / "queue"))
    home = repo / "runs"
    server = build_server(Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home))

    async def go() -> None:
        async with Client(server) as c:
            await c.call_tool(tool, {"command": "true", "expires": "+1d",
                                     "backend": "openshift", **extra})

    with pytest.raises(ToolError, match="lab submit --backend openshift"):
        asyncio.run(go())


# ------------------------------------------------------------------ fetch / ps


def test_fetch_include_checkpoints_only_on_openshift(tmp_path, monkeypatch, capsys):
    home = tmp_path / "runs"
    store = JobStore(home)
    local = make_manifest("20261202-101600-d4e5f6", "python exp.py").model_copy(
        update={"status": JobState.succeeded})
    store.create(local)
    local_lab = Lab(backend=LocalBackend(home=home, repo=tmp_path), repo=tmp_path, home=home)
    with pytest.raises(LabError, match="--include-checkpoints"):
        local_lab.fetch_artifacts(local.job_id, include_checkpoints=True)

    store.create(_ocp_manifest(status=JobState.running))
    fake = FakeControllerClient()
    fake.job_files[JID] = {"run/results.csv": b"x\n", "checkpoint/step-9.pt": b"\0" * 64}
    b = OpenShiftBackend(home, tmp_path, client_factory=lambda: fake)
    lab = Lab(backend=b, repo=tmp_path, home=home)
    arts = lab.fetch_artifacts(JID)
    assert [a.name for a in arts] == ["results.csv"]
    assert not (store.job_dir(JID) / "checkpoint").exists()
    monkeypatch.setattr("lab.backends.openshift.CHECKPOINT_WARN_BYTES", 10)
    arts = lab.fetch_artifacts(JID, include_checkpoints=True)
    assert sorted(a.name for a in arts) == ["checkpoint/step-9.pt", "results.csv"]
    ckpt = next(a for a in arts if a.name.startswith("checkpoint/"))
    assert ckpt.type == "checkpoint" and Path(ckpt.path).read_bytes() == b"\0" * 64
    assert Path(ckpt.path) == store.job_dir(JID) / "checkpoint" / "step-9.pt"
    assert "checkpoint" in capsys.readouterr().err  # over the (patched) size threshold


def test_fetch_refuses_a_corrupted_download(tmp_path):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    fake.job_files[JID] = {"run/results.csv": b"x\n"}
    good = fake.download

    def corrupt(job_id: str, path: str, dest: Path) -> None:
        good(job_id, path, dest)
        dest.write_bytes(b"tampered")

    fake.download = corrupt  # type: ignore[method-assign]
    with pytest.raises(LabError, match="sha256"):
        b.collect_artifacts(JID, str(store.job_dir(JID)))
    assert not (store.output_dir(JID) / "results.csv").exists()


def test_cli_fetch_include_checkpoints_refused_for_local(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    jid = "20261202-101600-d4e5f6"
    JobStore(repo / "runs").create(make_manifest(jid, "true").model_copy(
        update={"status": JobState.succeeded}))
    result = runner.invoke(app, ["fetch", jid, "--include-checkpoints"])
    assert result.exit_code == 1 and "--include-checkpoints" in result.output


def test_mcp_fetch_include_checkpoints_refused_for_local(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    home = repo / "runs"
    jid = "20261202-101600-d4e5f6"
    JobStore(home).create(make_manifest(jid, "true").model_copy(
        update={"status": JobState.succeeded}))
    server = build_server(Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home))

    async def go() -> None:
        async with Client(server) as c:
            await c.call_tool("fetch_artifacts", {"job_id": jid, "include_checkpoints": True})

    with pytest.raises(ToolError, match="--include-checkpoints|include_checkpoints"):
        asyncio.run(go())


def test_ps_reports_openshift_jobs_as_cluster_supervised(tmp_path):
    home = tmp_path / "runs"
    JobStore(home).create(_ocp_manifest(status=JobState.paused))
    lab = Lab(backend=LocalBackend(home=home, repo=tmp_path), repo=tmp_path, home=home)
    [job] = [j for j in lab.ps()["jobs"] if j["job_id"] == JID]
    assert (job["backend"], job["supervised"], job["status"]) == ("openshift", "cluster", "paused")


# ------------------------------------------------------------------ the HTTP client


class _Resp:
    def __init__(self, status: int = 200, body: bytes = b"{}") -> None:
        self.status = status
        self.data = body
        self.released = False

    def stream(self, amt: int = 65536) -> Any:
        for i in range(0, len(self.data), 3):
            yield self.data[i:i + 3]

    def release_conn(self) -> None:
        self.released = True


class ApiException(Exception):
    """Shaped like ``kubernetes.client.ApiException``: status, reason, body."""

    def __init__(self, status: int, reason: str = "", body: str | None = None) -> None:
        super().__init__(f"({status}) Reason: {reason}")
        self.status, self.reason, self.body = status, reason, body


class _Api:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def call_api(self, resource_path: str, method: str, **kw: Any) -> Any:
        self.calls.append((resource_path, method, kw))
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


_K8S_401 = json.dumps({"kind": "Status", "apiVersion": "v1", "status": "Failure",
                       "message": "Unauthorized", "reason": "Unauthorized", "code": 401})
PROXY = f"/api/v1/namespaces/{NS}/services/http:lab-controller:8080/proxy"


def test_client_goes_through_the_service_proxy_with_the_token():
    api = _Api(_Resp(200, json.dumps(_record(JID, "running")).encode()))
    rec = ControllerClient(api, NS, "tok-123").record(JID)
    assert rec["state"] == "running"
    [(path, method, kw)] = api.calls
    assert (path, method) == (f"{PROXY}/v1/jobs/{JID}", "GET")
    assert kw["header_params"]["X-Lab-Token"] == "tok-123"
    assert kw["auth_settings"] == ["BearerToken"] and kw["_preload_content"] is False


def test_client_query_params_and_file_paths():
    api = _Api(
        _Resp(200, b'{"lines": ["x"]}'),
        _Resp(200, b'{"points": []}'),
        _Resp(200, b"[]"),
        _Resp(200, b"[]"),
        _Resp(200, b"[]"),
    )
    c = ControllerClient(api, NS, "t")
    assert c.logs(JID, 5) == ["x"]
    c.metrics(JID, ["loss", "acc"], 10)
    c.files(JID, True)
    c.list_jobs(records=True)
    c.list_jobs()
    assert dict(api.calls[0][2]["query_params"]) == {"tail": "5"}
    assert dict(api.calls[1][2]["query_params"]) == {
        "since_step": "10", "names": "loss,acc", "max_points": "5000", "offset": "0"}
    assert dict(api.calls[2][2]["query_params"]) == {"include_checkpoints": "1"}
    assert dict(api.calls[3][2]["query_params"] or []) == {"records": "1"}
    assert not api.calls[4][2]["query_params"]


def test_client_download_streams_and_quotes_the_path(tmp_path):
    api = _Api(_Resp(200, b"0123456789"))
    dest = tmp_path / "o" / "a b#1.txt"
    ControllerClient(api, NS, "t").download(JID, "run/a b#1.txt", dest)
    assert dest.read_bytes() == b"0123456789"
    assert api.calls[0][0] == f"{PROXY}/v1/jobs/{JID}/files/run/a%20b%231.txt"
    assert list(dest.parent.iterdir()) == [dest]  # no temp file left behind


@pytest.mark.parametrize("status", [401, 403])
def test_api_server_auth_errors_say_log_in_again_and_never_echo_the_token(status):
    body = _K8S_401.replace("401", str(status))
    api = _Api(ApiException(status, "Unauthorized", body))
    with pytest.raises(OcpAuthError) as e:
        ControllerClient(api, NS, "secret-token-value").record(JID)
    assert "oc login" in str(e.value) and "secret-token-value" not in str(e.value)


def test_a_controller_token_rejection_is_an_auth_error_too():
    api = _Api(ApiException(401, "Unauthorized", '{"error": "missing or invalid token"}'))
    with pytest.raises(OcpAuthError, match="token"):
        ControllerClient(api, NS, "t").record(JID)


@pytest.mark.parametrize("reply", [
    ApiException(503, "Service Unavailable", '{"kind": "Status", "message": "no endpoints"}'),
    ApiException(502, "Bad Gateway"),
    ConnectionResetError("reset"),
    ApiException(0, "SSLError"),
])
def test_unreachable_controller_is_controller_unavailable(reply):
    with pytest.raises(ControllerUnavailable):
        ControllerClient(_Api(reply), NS, "t").record(JID)


def test_a_missing_controller_service_is_unavailable_and_names_setup():
    body = json.dumps({"kind": "Status", "code": 404,
                       "message": 'services "lab-controller" not found'})
    with pytest.raises(ControllerUnavailable, match="lab openshift setup"):
        ControllerClient(_Api(ApiException(404, "Not Found", body)), NS, "t").record(JID)


def test_controller_errors_carry_their_status():
    api = _Api(ApiException(404, "Not Found", '{"error": "no such job"}'))
    with pytest.raises(ControllerError) as e:
        ControllerClient(api, NS, "t").record(JID)
    assert e.value.status == 404 and "no such job" in str(e.value)


def test_upload_sends_the_body_with_a_length_and_tolerates_a_reset():
    # The controller may refuse (409) before reading the body, which reaches us as a reset:
    # re-read state; a job that exists is a conflict, not a network blip.
    api = _Api(ConnectionResetError("reset"), _Resp(200, json.dumps(_record(JID, "queued"))
                                                    .encode()))
    with pytest.raises(ControllerError) as e:
        ControllerClient(api, NS, "t").upload_bundle(JID, b"tarball")
    assert e.value.status == 409
    path, method, kw = api.calls[0]
    assert (path, method) == (f"{PROXY}/v1/jobs/{JID}/bundle", "PUT")
    assert kw["body"] == b"tarball"
    assert kw["header_params"]["Content-Type"] == "application/octet-stream"
    # a reset with no such job yet is retried once
    api = _Api(ConnectionResetError("reset"), ApiException(404, "", '{"error": "no such job"}'),
               _Resp(204, b""))
    ControllerClient(api, NS, "t").upload_bundle(JID, b"tarball")
    assert [c[1] for c in api.calls] == ["PUT", "GET", "PUT"]


def test_upload_refuses_an_oversized_bundle_without_sending_it():
    api = _Api()
    with pytest.raises(LabError, match="MiB"):
        ControllerClient(api, NS, "t").upload_bundle(JID, b"x" * (ocp_client.MAX_BUNDLE_BYTES + 1))
    assert api.calls == []


def test_put_spec_sends_json():
    api = _Api(_Resp(201, b'{"job_id": "x", "state": "queued"}'))
    spec = OcpJobSpec(job_id=JID, project="", runs_dir_hash="h", command="true",
                      gpu=resolve(None), expires_at=T0, submitted_at=T0, lab_version="0")
    ControllerClient(api, NS, "t").put_spec(spec)
    path, method, kw = api.calls[0]
    assert (path, method) == (f"{PROXY}/v1/jobs/{JID}/spec", "PUT")
    assert OcpJobSpec.model_validate(kw["body"]) == spec


# ------------------------------------------------------------------ cancel_via_api


class _Recorder:
    def __init__(self, calls: list[Any], replies: dict[str, Any]) -> None:
        self._calls, self._replies = calls, replies

    def __getattr__(self, method: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            self._calls.append((method, args, kwargs))
            reply = self._replies.get(method)
            if isinstance(reply, list):
                reply = reply.pop(0) if reply else None
            if isinstance(reply, BaseException):
                raise reply
            return reply

        return call


def _stub_kubernetes(monkeypatch: pytest.MonkeyPatch, replies: dict[str, Any]) -> list[Any]:
    calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
    pkg = types.ModuleType("kubernetes")
    client = types.ModuleType("kubernetes.client")
    config = types.ModuleType("kubernetes.config")
    client.BatchV1Api = lambda api: _Recorder(calls, replies)  # type: ignore[attr-defined]
    client.CoreV1Api = lambda api: _Recorder(calls, replies)  # type: ignore[attr-defined]
    pkg.client, pkg.config = client, config  # type: ignore[attr-defined]
    for name, mod in (("kubernetes", pkg), ("kubernetes.client", client),
                      ("kubernetes.config", config)):
        monkeypatch.setitem(sys.modules, name, mod)
    return calls


def _ns(**kw: Any) -> types.SimpleNamespace:
    return types.SimpleNamespace(**kw)


def test_cancel_via_api_marks_then_deletes_and_waits_for_pods(monkeypatch):
    job = _ns(metadata=_ns(name=f"lab-repo-{JID}-s2", labels={"lab-job-id": JID}))
    pod = _ns(metadata=_ns(name="p1"), status=_ns(phase="Running"))
    calls = _stub_kubernetes(monkeypatch, {
        "list_namespaced_job": [_ns(items=[job]), _ns(items=[])],
        "list_namespaced_pod": [_ns(items=[pod]), _ns(items=[])],
    })
    res = ocp_client.cancel_on_cluster(object(), NS, JID, poll_s=0)
    assert res.outcome == "confirmed"
    methods = [c[0] for c in calls]
    assert methods[0] == "patch_namespaced_config_map"  # the mark comes first
    assert calls[0][1][:2] == ("lab-cancel", NS) and JID in calls[0][1][2]["data"]
    assert ("delete_namespaced_job", (f"lab-repo-{JID}-s2", NS),
            {"propagation_policy": "Foreground", "_request_timeout": (5, 30)}) in calls
    assert ("list_namespaced_job", (NS,), {"label_selector": f"lab-job-id={JID}",
                                           "_request_timeout": (5, 30)}) in calls


def test_cancel_via_api_creates_a_missing_cancel_configmap(monkeypatch):
    calls = _stub_kubernetes(monkeypatch, {
        "patch_namespaced_config_map": ApiException(404, "Not Found"),
        "list_namespaced_job": _ns(items=[]),
    })
    res = ocp_client.cancel_on_cluster(object(), NS, JID, poll_s=0)
    assert res.outcome == "confirmed"  # nothing was running: nothing held a GPU
    [create] = [c for c in calls if c[0] == "create_namespaced_config_map"]
    assert create[1][0] == NS and create[1][1]["data"] == {JID: create[1][1]["data"][JID]}


def test_cancel_via_api_refused_mark_deletes_nothing(monkeypatch):
    calls = _stub_kubernetes(monkeypatch, {
        "patch_namespaced_config_map": ApiException(403, "Forbidden", _K8S_401),
    })
    with pytest.raises(OcpAuthError):
        ocp_client.cancel_on_cluster(object(), NS, JID, poll_s=0)
    assert [c[0] for c in calls] == ["patch_namespaced_config_map"]


def test_cancel_via_api_in_progress_when_pods_linger(monkeypatch):
    """I4: the deleted pod is inside its termination grace (saving, or ignoring SIGTERM): the
    release is under way, not unknown. The result names the segment it released."""
    job = _ns(metadata=_ns(name="lab-x-s3", labels={"lab-job-id": JID, "lab-segment": "3"}))
    pod = _ns(metadata=_ns(name="p1"), status=_ns(phase="Running"))
    _stub_kubernetes(monkeypatch, {
        "list_namespaced_job": _ns(items=[job]),
        "list_namespaced_pod": _ns(items=[pod]),
    })
    res = ocp_client.cancel_on_cluster(object(), NS, JID, wait_s=0, poll_s=0)
    assert res.outcome == "in_progress" and "still present" in res.detail
    assert res.segments == (3,)


def test_cancel_via_api_unknown_when_the_pods_cannot_be_listed(monkeypatch):
    job = _ns(metadata=_ns(name="lab-x-s1", labels={"lab-job-id": JID}))
    _stub_kubernetes(monkeypatch, {
        "list_namespaced_job": _ns(items=[job]),
        "list_namespaced_pod": RuntimeError("connection reset"),
    })
    res = ocp_client.cancel_on_cluster(object(), NS, JID, wait_s=0, poll_s=0)
    assert res.outcome == "unknown"


_K8S_CM_404 = json.dumps({"kind": "Status", "apiVersion": "v1", "status": "Failure", "code": 404,
                          "reason": "NotFound", "message": 'configmaps "lab-cancel" not found'})


def test_cancel_via_api_creates_the_cancel_configmap_on_an_api_servers_404(monkeypatch):
    """What a real API server answers for a missing ConfigMap: a 404 with a ``Status`` body --
    which the controller-error mapping reads as "no controller answers here". The ConfigMap's
    absence is judged on the raw status, before any mapping, so the mark is created."""
    calls = _stub_kubernetes(monkeypatch, {
        "patch_namespaced_config_map": ApiException(404, "Not Found", _K8S_CM_404),
        "list_namespaced_job": _ns(items=[]),
    })
    res = ocp_client.cancel_on_cluster(object(), NS, JID, poll_s=0)
    assert res.outcome == "confirmed"
    assert [c[0] for c in calls][:2] == ["patch_namespaced_config_map",
                                         "create_namespaced_config_map"]


def test_real_kube_ops_mark_cancelled_is_the_cancels_own_mark(monkeypatch):
    """F3: reconcile marks a job cancelled through ``KubeOps.mark_cancelled`` -- the same code
    ``cancel_on_cluster`` writes its mark with: patch, create when missing, patch again when a
    concurrent create won the race; a refusal is a ``KubeError`` carrying the status."""
    from lab.openshift import kube as kube_mod
    from lab.openshift.kube import KubeError

    ops = kube_mod._RealKubeOps(object(), NS)
    calls = _stub_kubernetes(monkeypatch, {})
    ops.mark_cancelled(JID, "reconcile: local manifest is failed")
    assert calls == [("patch_namespaced_config_map",
                      ("lab-cancel", NS, {"data": {JID: "reconcile: local manifest is failed"}}),
                      {"_request_timeout": (5, 30)})]

    calls = _stub_kubernetes(monkeypatch, {
        "patch_namespaced_config_map": [ApiException(404, "Not Found", _K8S_CM_404), None],
        "create_namespaced_config_map": ApiException(409, "Conflict"),
    })
    ops.mark_cancelled(JID, "v")
    assert [c[0] for c in calls] == ["patch_namespaced_config_map", "create_namespaced_config_map",
                                     "patch_namespaced_config_map"]
    created = calls[1][1][1]
    assert created["metadata"]["name"] == "lab-cancel" and created["data"] == {JID: "v"}

    _stub_kubernetes(monkeypatch, {"patch_namespaced_config_map": ApiException(
        403, "Forbidden", json.dumps({"kind": "Status", "message": "configmaps is forbidden"}))})
    with pytest.raises(KubeError) as e:
        ops.mark_cancelled(JID, "v")
    assert e.value.status == 403 and "configmaps is forbidden" in str(e.value)


# ------------------------------------------------------------------ packaging


def test_openshift_modules_import_without_kubernetes():
    code = (
        "import sys\n"
        "sys.modules['kubernetes'] = None\n"
        "import lab.backends.openshift, lab.openshift.client\n"
        "import lab.openshift.schedule, lab.openshift.decide, lab.openshift.objects\n"
        "import lab.openshift.state, lab.openshift.server, lab.openshift.controller\n"
        "import lab.core\n"
        "lab.core.build_backend('openshift', home=__import__('pathlib').Path('.'), "
        "repo=__import__('pathlib').Path('.'))\n"
        "print('ok')\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_gpu_release_unknown_shows_in_status_view(tmp_path, monkeypatch):
    store, fake, _ = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    fake.records[JID] = _record(JID, "running", segments=2, gpu_release=[
        {"segment": 1, "at": T0.isoformat(), "outcome": "confirmed"},
        {"segment": 2, "at": T0.isoformat(), "outcome": "something-new"}])
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert view["state"] == "running" and view["placement"]["cloud"] is None
    [problem] = view["openshift"]["gpu_release_problems"]
    assert problem["segment"] == 2 and problem["outcome"] == "unknown"
    assert view["openshift"]["segments"] == 2


# ------------------------------------------------------------------ fix round 1


def test_a_local_backend_lab_fetches_an_openshift_job_through_its_own_backend(tmp_path,
                                                                             monkeypatch):
    """sweep-aggregate and export run on a local-backend Lab. A cancelled OpenShift shard has
    nothing in output/ yet; its partial rows are on the cluster volume and must be fetched."""
    home = tmp_path / "runs"
    store = JobStore(home)
    store.create(_ocp_manifest(status=JobState.cancelled))
    fake = FakeControllerClient()
    fake.job_files[JID] = {"run/results.csv": b"seed,acc\n0,0.5\n"}
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    lab = Lab(backend=LocalBackend(home=home, repo=tmp_path), repo=tmp_path, home=home)
    arts = lab.fetch_artifacts(JID)
    assert [a.name for a in arts] == ["results.csv"]
    assert (store.output_dir(JID) / "results.csv").read_text() == "seed,acc\n0,0.5\n"
    assert "files" in fake.calls


def _openshift_shard_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Lab, str, str]:
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    home = repo / "runs"
    lab = Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home)
    sweep_id, _ = lab.sweep("true", {"N": [1]}, seeds="0", shard_size=1)
    jid = lab.sweep_plan(sweep_id).cells[0].shard_job_ids[0]
    lab.wait([jid], interval=0.05, timeout=30)  # the local runner is done writing
    for f in lab.store.output_dir(jid).iterdir():
        f.unlink()
    lab.store.write_manifest(lab.manifest(jid).model_copy(update={
        "status": JobState.cancelled, "backend": BackendInfo(provisioner="openshift"),
        "openshift": OpenShiftRuntime(namespace=NS)}))
    return lab, sweep_id, jid


def test_sweep_aggregate_reads_a_cancelled_openshift_shards_partial_rows(tmp_path, monkeypatch):
    lab, sweep_id, jid = _openshift_shard_sweep(tmp_path, monkeypatch)
    fake = FakeControllerClient()
    fake.job_files[jid] = {"run/results.csv": b"seed,acc\n0,0.5\n"}
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    plan = lab.aggregate_sweep(sweep_id)
    cell = plan.cells[0]
    assert "0.5" in Path(cell.aggregate_ref).read_text()
    assert 0 in cell.seeds_partial  # recovered from the cancelled shard, not "missing"


def test_sweep_aggregate_survives_an_unreachable_controller(tmp_path, monkeypatch, capsys):
    lab, sweep_id, jid = _openshift_shard_sweep(tmp_path, monkeypatch)
    fake = FakeControllerClient()
    fake.errors["files"] = [ControllerUnavailable("HTTP 503: no endpoints available")]
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    lab.aggregate_sweep(sweep_id)  # one shard's fetch must not abort the aggregate
    assert "could not fetch outputs" in capsys.readouterr().err


def test_wait_summary_carries_gpu_release_problems_and_the_cli_warns(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    monkeypatch.chdir(repo)
    store = JobStore(repo / "runs")
    m = _ocp_manifest(status=JobState.succeeded).model_copy(update={
        "openshift": OpenShiftRuntime(namespace=NS, segments=2, gpu_release=[
            GpuRelease(segment=1, at=T0, outcome="confirmed"),
            GpuRelease(segment=2, at=T0, outcome="failed", detail="delete refused: 403")])})
    store.create(m)
    other = "20261202-101600-d4e5f6"
    store.create(make_manifest(other, "true").model_copy(update={"status": JobState.succeeded}))
    result = runner.invoke(app, ["wait", JID, other, "--interval", "0.01"])
    assert result.exit_code == 0, result.output  # never a money alarm
    jobs = {j["job_id"]: j for j in json.loads(result.stdout)["jobs"]}
    [problem] = jobs[JID]["gpu_release_problems"]
    assert problem["segment"] == 2 and problem["outcome"] == "failed"
    assert "gpu_release_problems" not in jobs[other]
    assert "GPU release not confirmed" in result.stderr and JID in result.stderr
    clean = make_manifest("20261202-101700-0a0b0c", "true").model_copy(update={
        "status": JobState.succeeded, "backend": BackendInfo(provisioner="openshift"),
        "openshift": OpenShiftRuntime(namespace=NS)})
    store.create(clean)
    result = runner.invoke(app, ["wait", clean.job_id, "--interval", "0.01"])
    assert json.loads(result.stdout)["jobs"][0]["gpu_release_problems"] == []
    assert "GPU release" not in result.stderr


def _cancel_returning(monkeypatch: pytest.MonkeyPatch, outcome: str = "confirmed",
                      during: Any = None) -> None:
    def fake_cancel(job_id: str) -> ocp_client.CancelResult:
        if during is not None:
            during()
        return ocp_client.CancelResult(outcome, "job deleted; no pods left")

    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", fake_cancel)


def test_a_status_poll_racing_a_cancel_keeps_the_cancel(tmp_path, monkeypatch):
    """The cancel lands between the status poll's read and its write: the poll's stale runtime
    must not put the job back or erase the cancel's GPU-release record."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _cancel_returning(monkeypatch, "unknown")
    fake.records[JID] = _record(JID, "running", segments=1)
    fake.hooks["record"] = lambda: b.cancel(JID)
    assert b.status(JID) is JobState.cancelled
    m = store.read_manifest(JID)
    assert m.status is JobState.cancelled
    assert [r.outcome for r in m.openshift.gpu_release] == ["unknown"]  # type: ignore[union-attr]


def test_a_cancel_during_the_terminal_fetch_keeps_the_cancel(tmp_path, monkeypatch):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _cancel_returning(monkeypatch)
    _finished(fake, __lab_success=b"", results__csv=b"seed\n0\n")
    fake.hooks["files"] = lambda: b.cancel(JID)
    assert b.status(JID) is JobState.cancelled
    m = store.read_manifest(JID)
    assert m.status is JobState.cancelled and m.end_reason == "cancelled by user"
    assert len(m.openshift.gpu_release) == 1  # type: ignore[union-attr]
    assert (store.output_dir(JID) / "results.csv").exists()  # what was fetched stays


def test_a_job_that_finishes_during_its_cancel_keeps_its_verdict_and_the_release(tmp_path,
                                                                                monkeypatch):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _cancel_returning(monkeypatch, during=lambda: store.update_manifest(
        JID, status=JobState.succeeded, ended_at=T0, end_reason=None))
    assert b.cancel(JID) is JobState.succeeded
    m = store.read_manifest(JID)
    assert m.status is JobState.succeeded and m.end_reason is None
    [rel] = m.openshift.gpu_release  # type: ignore[union-attr]
    assert rel.detail and rel.detail.startswith("cancel:")


def test_bundle_from_a_work_tree_subdirectory_ships_only_its_tracked_files(tmp_path):
    """LAB_REPO_DIR pointing into a monorepo: the bundle is git's view of that subdirectory,
    re-rooted — never its git-ignored files, never its siblings."""
    from core_fixtures import git

    mono = make_repo(tmp_path, {
        ".gitignore": "runs/\nsecrets.json\n.venv/\n",
        "proj/exp.py": "print(1)\n",
        "proj/uv.lock": "lock\n",
        "other/x.py": "print(2)\n",
    })
    proj = mono / "proj"
    (proj / "secrets.json").write_text('{"token": "abc"}\n')
    (proj / ".venv").mkdir()
    (proj / ".venv" / "lib.py").write_text("x = 1\n")
    fake = FakeControllerClient()
    home = proj / "runs"
    store = JobStore(home)
    m = _ocp_manifest().model_copy(update={"code": CodeRef(
        git_commit=git(mono, "rev-parse", "HEAD"), git_dirty=False)})
    store.create(m)
    OpenShiftBackend(home, proj, client_factory=lambda: fake).submit(m)
    names = sorted(n for n in _members(fake.bundles[JID]) if n != ".")
    assert names == ["./exp.py", "./uv.lock"]


def test_a_raw_directory_outside_the_snapshots_is_refused(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "exp.py").write_text("print(1)\n")
    (plain / "credentials.json").write_text("{}\n")
    fake = FakeControllerClient()
    store = JobStore(tmp_path / "runs")
    m = _ocp_manifest()
    store.create(m)
    b = OpenShiftBackend(tmp_path / "runs", plain, client_factory=lambda: fake)
    with pytest.raises(LabError, match="refusing"):
        b.submit(m)
    assert fake.bundles == {} and store.read_manifest(JID).status is JobState.failed


def test_a_repeated_fetch_failure_is_said_once(tmp_path, capsys):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _finished(fake, __lab_success=b"")
    fake.errors["files"] = [ControllerUnavailable("HTTP 503"), ControllerUnavailable("HTTP 503")]
    assert b.status(JID) is JobState.running and b.status(JID) is JobState.running
    assert capsys.readouterr().err.count("could not be fetched") == 1
    assert b.status(JID) is JobState.succeeded


def test_a_controller_with_no_record_is_no_news_on_status(tmp_path, capsys):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    # fake.records has no JID: the controller answers 404
    assert b.status(JID) is JobState.running and b.status(JID) is JobState.running
    err = capsys.readouterr().err
    assert err.count("no record of this job") == 1 and "namespace" in err
    lab = Lab(backend=b, repo=tmp_path, home=tmp_path / "runs")
    summary = lab.wait_summary([JID], interval=0.01, timeout=0.2)  # keeps waiting, no crash
    assert summary["pending"] == [JID]


def test_an_api_server_429_is_controller_unavailable():
    with pytest.raises(ControllerUnavailable, match="throttling"):
        ControllerClient(_Api(ApiException(429, "Too Many Requests")), NS, "t").record(JID)


@pytest.mark.parametrize("call, needs", [
    (lambda c: c.record(JID), "get on services/proxy"),
    (lambda c: c.put_spec(OcpJobSpec(
        job_id=JID, project="", runs_dir_hash="h", command="true", gpu=resolve(None),
        expires_at=T0, submitted_at=T0, lab_version="0")), "update on services/proxy"),
])
def test_a_403_names_the_missing_permission(call, needs):
    body = json.dumps({"kind": "Status", "code": 403, "message": "forbidden"})
    with pytest.raises(OcpAuthError, match=needs):
        call(ControllerClient(_Api(ApiException(403, "Forbidden", body)), NS, "t"))


def test_token_and_cancel_403s_name_their_permissions(monkeypatch):
    body = json.dumps({"kind": "Status", "code": 403, "message": "forbidden"})
    _stub_kubernetes(monkeypatch, {
        "read_namespaced_secret": ApiException(403, "Forbidden", body),
        "patch_namespaced_config_map": ApiException(403, "Forbidden", body),
    })
    with pytest.raises(OcpAuthError, match="get on secrets"):
        ocp_client.read_token(object(), NS)
    with pytest.raises(OcpAuthError, match="patch on configmaps"):
        ocp_client.cancel_on_cluster(object(), NS, JID, poll_s=0)


def test_a_local_write_failure_is_not_reported_as_the_controller(tmp_path, monkeypatch):
    """A full local disk is this machine's problem: name the path, never "cut off"."""
    import os

    full = os.open("/dev/full", os.O_WRONLY)
    monkeypatch.setattr(ocp_client.tempfile, "mkstemp",
                        lambda **kw: (full, str(tmp_path / "o" / ".x.part")))
    dest = tmp_path / "o" / "results.csv"
    with pytest.raises(LabError) as e:
        ControllerClient(_Api(_Resp(200, b"x" * 100)), NS, "t").download(JID, "run/results.csv",
                                                                       dest)
    assert not isinstance(e.value, ControllerUnavailable)
    assert str(dest) in str(e.value) and "No space left" in str(e.value)
    assert not dest.exists()



# ------------------------------------------------------------------ Task 13 (live findings)


def test_status_view_shows_waiting_reason(tmp_path, monkeypatch):
    """R31b: a segment with no running pod says why, in the cluster's words, on `lab status`."""
    store, fake, _ = _seeded(tmp_path, _ocp_manifest(status=JobState.queued))
    quota = "Error creating: pods is forbidden: exceeded quota: compute-deploy"
    fake.records[JID] = _record(JID, "running", segments=1, started_at=T0.isoformat(),
                                waiting_reason=quota)
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert view["state"] == "running"
    assert view["openshift"]["waiting_reason"] == quota
    assert store.read_manifest(JID).openshift.waiting_reason == quota  # type: ignore[union-attr]

    fake.records[JID] = _record(JID, "running", segments=1, started_at=T0.isoformat())
    view = job_status_view(tmp_path / "runs", tmp_path, JID)  # an older controller: no field
    assert view["openshift"]["waiting_reason"] is None


def test_a_manifest_without_waiting_reason_still_loads():
    data = OpenShiftRuntime(namespace=NS).model_dump(mode="json")
    data.pop("waiting_reason", None)
    assert OpenShiftRuntime.model_validate(data).waiting_reason is None


# ------------------------------------------------------------------ Task 14 (live CLI run)


def test_status_view_last_log_line_comes_from_the_controller_while_running(
    tmp_path, monkeypatch
):
    """F1: an openshift job's log lives on the controller's volume, so `lab status` showed
    `last_log_line: null` for every running job. It now asks the controller -- best effort."""
    _store, fake, _ = _seeded(tmp_path, _ocp_manifest(status=JobState.queued))
    fake.records[JID] = _record(JID, "running", segments=1, started_at=T0.isoformat())
    fake.log_lines[JID] = ["== lab segment 1 ==", "step 41", "step 42", "   "]
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert view["state"] == "running" and view["last_log_line"] == "step 42"
    assert fake.calls.count("logs") == 1

    fake.errors["logs"] = [ControllerUnavailable("connection reset")]
    view = job_status_view(tmp_path / "runs", tmp_path, JID)  # never fails `status`
    assert view["state"] == "running" and view["last_log_line"] is None

    fake.errors["logs"] = [OcpAuthError("Unauthorized")]
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert view["state"] == "running" and view["last_log_line"] is None


def test_status_does_not_pay_the_controller_timeout_twice(tmp_path, monkeypatch):
    """Task 14 review: a controller that does not answer cost `lab status` its timeout twice --
    the record read, then the `last_log_line` decoration. A status read that just got
    "unavailable" skips the decoration, and the decoration asks with a short timeout."""
    _store, fake, _ = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    fake.records[JID] = _record(JID, "running", segments=1, started_at=T0.isoformat())
    fake.log_lines[JID] = ["step 7"]
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)

    fake.errors["record"] = [ControllerUnavailable("the cluster did not answer: TimeoutError")]
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert view["state"] == "running" and view["last_log_line"] is None
    assert "logs" not in fake.calls  # not asked a second time

    view = job_status_view(tmp_path / "runs", tmp_path, JID)  # it answers again
    assert view["last_log_line"] == "step 7"
    [timeout] = fake.log_timeouts
    assert timeout is not None and 0 < timeout <= 5


def test_the_last_line_timeout_reaches_the_request():
    api = _Api(_Resp(200, b'{"lines": ["x"]}'), _Resp(200, b'{"lines": ["y"]}'))
    c = ControllerClient(api, NS, "t")
    assert c.logs(JID, 5, timeout=5.0) == ["x"]
    assert api.calls[0][2]["_request_timeout"] == (5.0, 5.0)
    assert c.logs(JID, 5) == ["y"]
    assert api.calls[1][2]["_request_timeout"] == (10.0, 60.0)  # the ordinary bound


def test_status_view_last_log_line_of_a_terminal_job_is_local(tmp_path, monkeypatch):
    """A terminal job's log was fetched with its outputs: no controller call for it."""
    _store, fake, _ = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _finished(fake, __lab_success=b"")
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert view["state"] == "succeeded" and view["last_log_line"] == "done"
    logs_calls = fake.calls.count("logs")  # the fetch that came with the terminal transition
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert view["last_log_line"] == "done" and fake.calls.count("logs") == logs_calls

    # Terminal with no local log (cancelled from this machine): left null, no log call. (Its
    # outputs were never marked fetched, so the status read asks the controller's record once
    # per quiet window whether it is over and released -- F11 -- but never for the log line.)
    store2, fake2, _ = _seeded(tmp_path / "b", _ocp_manifest(status=JobState.cancelled))
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake2)
    view = job_status_view(tmp_path / "b" / "runs", tmp_path, JID)
    assert view["last_log_line"] is None and fake2.calls == ["record"]
    job_status_view(tmp_path / "b" / "runs", tmp_path, JID)
    assert fake2.calls == ["record"]  # inside the quiet window: nothing more


# ------------------------------------------------------------------ C1: outputs fetched marker


def test_a_clean_finish_records_that_its_outputs_were_fetched(tmp_path):
    """C1: `lab openshift gc` deletes a job's files on the volume only once this machine holds
    its outputs; the terminal status read that fetched them says so."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    assert store.read_manifest(JID).openshift.outputs_fetched_at is None
    fake.records[JID] = _record(JID, "running")
    b.status(JID)
    assert store.read_manifest(JID).openshift.outputs_fetched_at is None  # still running
    _finished(fake, __lab_success=b"", results__csv=b"seed\n0\n")
    assert b.status(JID) is JobState.succeeded
    assert store.read_manifest(JID).openshift.outputs_fetched_at is not None


def test_fetch_of_a_cancelled_job_records_the_fetch_only_once_the_controller_has_ended_it(
    tmp_path,
):
    """A cancel is recorded here at once, but its pod may still be saving into run/ on the
    cluster. The controller marks the record `cancelled` in the same tick it stops the segment,
    with ``active_job`` still set while the pod saves inside its grace (Task 17 re-review): a
    fetch counts for gc only once the record is terminal *and* its release is confirmed (no
    ``active_job``) -- read before the download, so nothing written after it can be missed."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.cancelled))
    fake.job_files[JID] = {"run/results.csv": b"seed\n0\n"}
    fake.records[JID] = _record(JID, "running")
    b.collect_artifacts(JID, str(store.job_dir(JID)))
    assert store.read_manifest(JID).openshift.outputs_fetched_at is None
    fake.records[JID] = _record(JID, "cancelled", active_job="lab-x-s1")  # pod in its grace
    b.collect_artifacts(JID, str(store.job_dir(JID)))
    assert store.read_manifest(JID).openshift.outputs_fetched_at is None

    def released_mid_download() -> None:  # the release lands while the files come down
        fake.records[JID] = _record(JID, "cancelled")

    fake.hooks["files"] = released_mid_download
    b.collect_artifacts(JID, str(store.job_dir(JID)))
    assert store.read_manifest(JID).openshift.outputs_fetched_at is None  # read before: busy
    fake.job_files[JID]["run/results.csv"] = b"seed\n0\n1\n"  # saved during its grace
    b.collect_artifacts(JID, str(store.job_dir(JID)))
    m = store.read_manifest(JID)
    assert m.openshift.outputs_fetched_at is not None
    assert (store.output_dir(JID) / "results.csv").read_text() == "seed\n0\n1\n"
    calls = list(fake.calls)
    b.collect_artifacts(JID, str(store.job_dir(JID)))
    assert fake.calls == calls  # fetched after the end: answered locally from now on


def test_a_terminal_job_with_local_files_but_no_fetch_marker_is_fetched_again(tmp_path):
    """A `lab fetch` while the job ran left partial files here; after its cancel, `lab fetch`
    must go to the cluster again (the old local-files shortcut would keep the partial copy and
    leave gc refusing the job forever)."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.cancelled))
    (store.output_dir(JID) / "results.csv").write_text("seed\n")
    fake.job_files[JID] = {"run/results.csv": b"seed\n0\n"}
    fake.records[JID] = _record(JID, "cancelled")
    b.collect_artifacts(JID, str(store.job_dir(JID)))
    assert (store.output_dir(JID) / "results.csv").read_text() == "seed\n0\n"
    assert store.read_manifest(JID).openshift.outputs_fetched_at is not None


def test_status_view_shows_the_controllers_last_tick(tmp_path, monkeypatch):
    """I2 (optional part): the record read already goes to the controller, so it carries the
    controller's last tick for free -- a stalled controller shows on `lab status`."""
    _store, fake, _ = _seeded(tmp_path, _ocp_manifest(status=JobState.queued))
    tick = (T0 + timedelta(minutes=3)).isoformat()
    fake.records[JID] = _record(JID, "running", segments=1, started_at=T0.isoformat(),
                                controller_last_tick_at=tick)
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert view["openshift"]["controller_last_tick_at"] == T0 + timedelta(minutes=3)
    fake.records[JID] = _record(JID, "running", segments=1, started_at=T0.isoformat())
    view = job_status_view(tmp_path / "runs", tmp_path, JID)  # an older controller: no field
    assert view["openshift"]["controller_last_tick_at"] is None


TICK_ERROR = ("schedule unreadable: nothing started or stopped this tick: no answer: ('Unable to "
              "connect to proxy', OSError('Tunnel connection failed: 403 Forbidden'))")


def test_status_view_names_a_controller_whose_ticks_keep_failing(tmp_path, monkeypatch, capsys):
    """F16: the controller ticks (last_tick_at fresh) and every tick fails. The record read
    `lab status` already makes carries the count and the error: three in a row is a
    `controller_problem` on the openshift block and one stderr line naming what to do."""
    store, fake, _ = _seeded(tmp_path, _ocp_manifest(status=JobState.queued))
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)

    def record(failed: int | None, error: str | None) -> dict[str, Any]:
        extra = {} if failed is None else {"controller_consecutive_failed_ticks": failed,
                                           "controller_last_tick_error": error}
        return _record(JID, "queued", controller_last_tick_at=T0.isoformat(), **extra)

    fake.records[JID] = record(2, TICK_ERROR)
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert view["openshift"]["controller_problem"] is None and capsys.readouterr().err == ""
    ordinary = list(fake.calls)

    fake.records[JID] = record(3, TICK_ERROR)
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    assert fake.calls[len(ordinary):] == ordinary  # the same calls: no extra round trip
    assert view["openshift"]["controller_problem"] == TICK_ERROR
    assert store.read_manifest(JID).openshift.controller_problem == TICK_ERROR  # type: ignore[union-attr]
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1 and err[0].startswith(f"[lab] {JID}: the OpenShift controller's last 3 "
                                               "ticks failed: schedule unreadable")
    assert "LAB_OCP_HTTPS_PROXY / NO_PROXY in the guide" in err[0]

    fake.records[JID] = record(0, None)  # a clean tick clears it
    assert job_status_view(tmp_path / "runs", tmp_path, JID)["openshift"]["controller_problem"] \
        is None
    fake.records[JID] = record(None, None)  # an older controller: no fields
    assert job_status_view(tmp_path / "runs", tmp_path, JID)["openshift"]["controller_problem"] \
        is None
    assert capsys.readouterr().err == ""


def test_a_finished_job_carries_no_controller_problem(tmp_path):
    """The controller's trouble is a live job's news: a terminal read clears it, and the view of a
    job finished here some other way (a cancel) does not show what an earlier read recorded."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    fake.records[JID] = _record(JID, "running", controller_consecutive_failed_ticks=5,
                                controller_last_tick_error=TICK_ERROR)
    assert b.status(JID) is JobState.running
    assert store.read_manifest(JID).openshift.controller_problem == TICK_ERROR  # type: ignore[union-attr]
    _finished(fake, __lab_success=b"")
    fake.records[JID].update(controller_consecutive_failed_ticks=6,
                             controller_last_tick_error=TICK_ERROR)
    assert b.status(JID) is JobState.succeeded
    assert store.read_manifest(JID).openshift.controller_problem is None  # type: ignore[union-attr]

    from lab.core import _openshift_view

    m = store.read_manifest(JID)
    m = m.model_copy(update={"openshift": m.openshift.model_copy(  # type: ignore[union-attr]
        update={"controller_problem": TICK_ERROR})})
    assert _openshift_view(m)["controller_problem"] is None  # type: ignore[index]
    m = m.model_copy(update={"status": JobState.running})
    assert _openshift_view(m)["controller_problem"] == TICK_ERROR  # type: ignore[index]


BAD_SCHEDULE_TICK = ("schedule unreadable: nothing started or stopped this tick: ValueError: bad "
                     "window item '25:99-nonsense'")


def test_status_shows_controller_problem_while_the_schedule_is_unreadable(tmp_path, monkeypatch,
                                                                         capsys):
    """F19 (live): with `lab-schedule` unparseable, the controller's record route answered 500,
    so `lab status` said the controller was unavailable and never showed the failing ticks. The
    record now comes from the controller's REAL HTTP server (a schedule reader that raises),
    through a client whose record() asks it: `lab status` shows `controller_problem`."""
    import threading
    import urllib.request

    from lab.openshift.server import make_server
    from lab.openshift.state import VolumeStore

    def unreadable() -> Any:
        raise ValueError("bad window item '25:99-nonsense'")

    volume = VolumeStore(tmp_path / "volume")
    volume.write_record(JobRecord(job_id=JID, state=JobState.queued))
    srv = make_server(volume, token="t0ken-value", schedule_reader=unreadable, port=0,
                      host="127.0.0.1", last_tick_reader=lambda: T0,
                      tick_health_reader=lambda: (3, BAD_SCHEDULE_TICK), now=lambda: T0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    class Through(FakeControllerClient):
        def record(self, job_id: str, *, timeout: float | None = None) -> dict[str, Any]:
            self._enter("record")
            req = urllib.request.Request(
                f"http://127.0.0.1:{srv.server_address[1]}/v1/jobs/{job_id}",
                headers={"X-Lab-Token": "t0ken-value"})
            with urllib.request.urlopen(req, timeout=10) as resp:  # an HTTPError fails the test
                out: dict[str, Any] = json.loads(resp.read())
            return out

    try:
        home = tmp_path / "runs"
        JobStore(home).create(_ocp_manifest(status=JobState.queued))
        fake = Through()
        monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
        view = job_status_view(home, tmp_path, JID)
        assert view["state"] == "queued"
        assert view["openshift"]["controller_problem"] == BAD_SCHEDULE_TICK
        assert view["openshift"]["next_window_at"] is None
        err = capsys.readouterr().err
        assert "the OpenShift controller's last 3 ticks failed: schedule unreadable" in err
        assert "(check the schedule: lab openshift window show / window set)" in err
        assert "unavailable" not in err
    finally:
        srv.shutdown()
        srv.server_close()


def test_status_re_masks_the_controllers_tick_error(tmp_path, monkeypatch, capsys):
    """Task 25 review: the controller's error went into the manifest (and the stderr line) after
    only a 300-character cut. This controller masks it; an older or foreign one may not."""
    store, fake, _ = _seeded(tmp_path, _ocp_manifest(status=JobState.queued))
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    secret = "s3cr3t" + "Kp7" * 12
    raw = f"lab jobs unlistable: no answer: https://lab:{secret}@proxy.example:3128 said no"
    fake.records[JID] = _record(JID, "queued", controller_consecutive_failed_ticks=3,
                                controller_last_tick_error=raw)
    view = job_status_view(tmp_path / "runs", tmp_path, JID)
    stored = store.read_manifest(JID).openshift.controller_problem  # type: ignore[union-attr]
    assert stored is not None and secret not in stored
    assert stored.startswith("lab jobs unlistable: no answer: ") and "said no" in stored
    assert view["openshift"]["controller_problem"] == stored
    assert secret not in capsys.readouterr().err


def test_a_manifest_without_controller_problem_still_loads():
    data = OpenShiftRuntime(namespace=NS).model_dump(mode="json")
    data.pop("controller_problem", None)
    assert OpenShiftRuntime.model_validate(data).controller_problem is None


# ------------------------------------------------------------------ I3: the job's own cluster

HOST_A = "api.a.example.com:6443"
HOST_B = "api.b.example.com:6443"


class _TargetedFake(FakeControllerClient):
    """A controller client as the real factories build it: it knows its context and host."""

    def __init__(self, context: str, api_host: str, namespace: str = NS) -> None:
        super().__init__(namespace)
        self.context, self.api_host = context, api_host


def _stub_kubeconfig(monkeypatch: pytest.MonkeyPatch, hosts: dict[str, str],
                     current: str | None = None) -> list[Any]:
    """A kubeconfig whose contexts point at ``hosts``; returns the recorded CoreV1/BatchV1
    calls (none may happen when the target is refused)."""
    from lab.openshift import kube as kube_mod

    calls = _stub_kubernetes(monkeypatch, {})
    config = sys.modules["kubernetes.config"]
    ctxs = [{"name": n, "context": {"cluster": n, "namespace": NS}} for n in hosts]
    config.list_kube_config_contexts = (  # type: ignore[attr-defined]
        lambda: (ctxs, next((c for c in ctxs if c["name"] == current), None)))
    monkeypatch.setattr(kube_mod, "api_client", lambda *, context=None, in_cluster=False: _ns(
        configuration=_ns(host=f"https://{hosts[context]}")))
    return calls


def test_submit_records_the_context_and_api_host_it_used(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    fake = _TargetedFake("ocp-a", HOST_A)
    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: fake), repo=repo,
              home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest())
    job_id = lab.submit(JobSpec(command="python exp.py", resources=res), preflight=False)
    o = JobStore(home).read_manifest(job_id).openshift
    assert (o.namespace, o.context, o.api_host) == (NS, "ocp-a", HOST_A)


def test_job_scoped_calls_use_the_recorded_cluster_not_the_current_one(tmp_path):
    """I3: `status`, `logs`, `metrics`, `fetch` of a job go to the cluster it was submitted to,
    whatever the kubeconfig's current context (or LAB_OCP_NAMESPACE) says now."""
    m = _ocp_manifest(status=JobState.running).model_copy(update={
        "openshift": OpenShiftRuntime(namespace="ns-a", context="ocp-a", api_host=HOST_A)})
    home = tmp_path / "runs"
    JobStore(home).create(m)
    current = _TargetedFake("ocp-b", HOST_B, namespace="ns-b")  # switched since the submit
    theirs = _TargetedFake("ocp-a", HOST_A, namespace="ns-a")
    theirs.records[JID] = _record(JID, "running")
    theirs.log_lines[JID] = ["hello"]
    theirs.points[JID] = [{"name": "loss", "value": 1.0, "step": 1}]
    asked: list[tuple[str, Any]] = []
    b = OpenShiftBackend(home, tmp_path, client_factory=lambda: current,
                         job_client_factory=lambda jid, t: (asked.append((jid, t)), theirs)[1])
    assert b.status(JID) is JobState.running
    assert list(b.tail_logs(JID, 5)) == ["hello"]
    assert b.read_metrics(JID) == theirs.points[JID]
    assert current.calls == [] and "record" in theirs.calls
    assert asked[0] == (JID, ocp_client.JobTarget("ocp-a", "ns-a", HOST_A))


def test_cancel_refuses_when_the_recorded_context_now_points_elsewhere(
    tmp_path, monkeypatch, real_ocp_cancel_via_api_detailed
):
    """I3: the context the job was submitted through now points at another cluster. A cancel
    must not mark (or delete) anything on that one, and must not record a release it never
    made: it refuses, naming both hosts and the fix."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    store.update_manifest(JID, openshift=OpenShiftRuntime(namespace=NS, context="ocp-a",
                                                          api_host=HOST_A, segments=1))
    before = store.read_manifest(JID)
    calls = _stub_kubeconfig(monkeypatch, {"ocp-a": HOST_B})
    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", real_ocp_cancel_via_api_detailed)
    with pytest.raises(LabError) as e:
        b.cancel(JID)
    msg = str(e.value)
    assert HOST_A in msg and HOST_B in msg and "ocp-a" in msg and "LAB_OCP_CONTEXT" in msg
    assert calls == []  # no ConfigMap patch, no Job delete: the other cluster is untouched
    after = store.read_manifest(JID)
    assert after.status is JobState.running and after.openshift.gpu_release == []
    assert after == before


def test_cancel_refuses_when_the_recorded_context_is_gone(
    tmp_path, monkeypatch, real_ocp_cancel_via_api_detailed
):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    store.update_manifest(JID, openshift=OpenShiftRuntime(namespace=NS, context="ocp-a",
                                                          api_host=HOST_A))
    calls = _stub_kubeconfig(monkeypatch, {"ocp-b": HOST_B}, current="ocp-b")
    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", real_ocp_cancel_via_api_detailed)
    with pytest.raises(LabError, match="no context 'ocp-a'"):
        b.cancel(JID)
    assert calls == [] and store.read_manifest(JID).status is JobState.running


def test_cancel_follows_lab_ocp_context_to_the_recorded_host(
    tmp_path, monkeypatch, real_ocp_cancel_via_api_detailed
):
    """The recorded context was renamed: LAB_OCP_CONTEXT naming one that points at the recorded
    API host is the way out the refusal names -- and then the cancel goes there."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    store.update_manifest(JID, openshift=OpenShiftRuntime(namespace=NS, context="ocp-a",
                                                          api_host=HOST_A))
    calls = _stub_kubeconfig(monkeypatch, {"ocp-renamed": HOST_A, "ocp-b": HOST_B})
    monkeypatch.setenv("LAB_OCP_CONTEXT", "ocp-renamed")
    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", real_ocp_cancel_via_api_detailed)
    sys.modules["kubernetes.client"].BatchV1Api = lambda api: _Recorder(  # type: ignore[attr-defined]
        calls, {"list_namespaced_job": _ns(items=[])})
    assert b.cancel(JID) is JobState.cancelled
    assert calls[0][0] == "patch_namespaced_config_map" and calls[0][1][1] == NS


def test_the_job_target_check_that_guards_every_job_scoped_call(tmp_path, monkeypatch):
    """``job_api`` is what ``client_for_job`` (status/logs/metrics/fetch) and the cancel both
    build their connection with: the recorded context if it still points at the recorded host,
    else LAB_OCP_CONTEXT if that one does, else a refusal."""
    target = ocp_client.JobTarget("ocp-a", NS, HOST_A)
    _stub_kubeconfig(monkeypatch, {"ocp-a": HOST_B})
    with pytest.raises(ocp_client.OcpContextError, match="now points at"):
        ocp_client.job_api(JID, target)
    _stub_kubeconfig(monkeypatch, {"ocp-a": HOST_A, "ocp-b": HOST_B}, current="ocp-b")
    ctx, api = ocp_client.job_api(JID, target)
    assert ctx == "ocp-a" and ocp_client.api_host(api) == HOST_A
    # no host recorded (unreadable at submit): the context alone is checked
    assert ocp_client.job_api(JID, target._replace(api_host=None))[0] == "ocp-a"


def test_a_legacy_manifest_without_a_recorded_context_uses_the_current_one(tmp_path,
                                                                          monkeypatch):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    assert store.read_manifest(JID).openshift.context is None
    fake.records[JID] = _record(JID, "running")
    assert b.status(JID) is JobState.running and "record" in fake.calls
    asked: list[str] = []
    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed",
                        lambda j: asked.append(j) or ocp_client.CancelResult("confirmed", ""))
    assert b.cancel(JID) is JobState.cancelled and asked == [JID]


# ------------------------------------------------------------------ I4: a cancel's release in progress


def _cancel_in_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", lambda j: ocp_client.CancelResult(
        "in_progress", "job deleted; 1 pod(s) still present after 60s: p1"))


def test_cancel_of_a_term_ignoring_job_is_in_progress_and_later_confirmed(tmp_path, monkeypatch):
    """I4: a job that ignores SIGTERM keeps its pod for the whole grace, longer than the cancel's
    60 s wait. That is a release in progress (expected by cancel + grace + 60 s, the grace read
    from the controller's schedule), not a lasting `unknown`: the next status read of the
    cancelled job asks the controller, whose own release confirms it."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    store.update_manifest(JID, openshift=OpenShiftRuntime(namespace=NS, segments=1))
    _cancel_in_progress(monkeypatch)
    fake.schedule = lambda timeout=None: {"schedule": {"grace_s": 120}}  # type: ignore[method-assign]
    fake.records[JID] = _record(JID, "running", segments=1)  # the controller's record of it
    before = datetime.now(UTC)
    assert b.cancel(JID) is JobState.cancelled
    m = store.read_manifest(JID)
    [rel] = m.openshift.gpu_release
    assert rel.outcome == "in_progress" and rel.expected_by is not None
    assert before + timedelta(seconds=180) <= rel.expected_by <= datetime.now(UTC) + timedelta(
        seconds=180)
    from lab.core import gpu_release_problems

    assert gpu_release_problems(m) == []  # inside its allowance: no alarm
    summary = Lab(backend=b, repo=tmp_path, home=tmp_path / "runs").wait_summary(
        [JID], interval=0.01, timeout=5)
    assert summary["jobs"][0]["gpu_release_problems"] == []

    # The controller is still waiting for the pod: nothing changes.
    fake.records[JID] = _record(JID, "cancelled", segments=1, active_job="lab-x-s1")
    assert b.status(JID) is JobState.cancelled
    assert store.read_manifest(JID).openshift.gpu_release[0].outcome == "in_progress"
    _age_release_check(store, timedelta(seconds=61))  # a minute later: asked again
    # The pod is gone and the controller confirmed it.
    fake.records[JID] = _record(JID, "cancelled", segments=1, gpu_release=[
        {"segment": 1, "at": T0.isoformat(), "outcome": "confirmed", "detail": "no pods left"}])
    assert b.status(JID) is JobState.cancelled
    [rel] = store.read_manifest(JID).openshift.gpu_release
    assert rel.outcome == "confirmed" and "controller" in (rel.detail or "")
    calls = list(fake.calls)
    b.status(JID)
    assert fake.calls == calls  # confirmed: nothing left to refresh


def test_a_cancel_whose_controller_cannot_say_its_grace_allows_660_s(tmp_path, monkeypatch):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _cancel_in_progress(monkeypatch)
    fake.schedule = lambda timeout=None: (_ for _ in ()).throw(  # type: ignore[method-assign]
        ControllerUnavailable("no running lab-controller pod"))
    before = datetime.now(UTC)
    b.cancel(JID)
    [rel] = store.read_manifest(JID).openshift.gpu_release
    assert rel.expected_by is not None and rel.expected_by >= before + timedelta(seconds=660)


def test_an_unconfirmed_release_past_its_allowance_still_surfaces(tmp_path, monkeypatch):
    """The other half of I4: a release that really did not happen must not hide behind
    `in_progress` -- past cancel + grace + 60 s it is a problem again, and a controller that
    itself could not confirm it keeps it one."""
    from lab.core import gpu_release_problems

    late = datetime.now(UTC) - timedelta(minutes=30)
    m = _ocp_manifest(status=JobState.cancelled).model_copy(update={
        "openshift": OpenShiftRuntime(namespace=NS, segments=1, gpu_release=[GpuRelease(
            segment=1, at=late, outcome="in_progress", detail="cancel: 1 pod(s) still present",
            expected_by=late + timedelta(seconds=660))])})
    store, fake, b = _seeded(tmp_path, m)
    [problem] = gpu_release_problems(store.read_manifest(JID))
    assert problem["outcome"] == "in_progress"
    fake.records[JID] = _record(JID, "cancelled", segments=1, active_job="lab-x-s1",
                                gpu_release=[{"segment": 1, "at": T0.isoformat(),
                                              "outcome": "unknown", "detail": "pods linger"}])
    b.status(JID)
    [rel] = store.read_manifest(JID).openshift.gpu_release
    assert rel.outcome == "unknown"  # the controller's verdict, still a problem
    assert gpu_release_problems(store.read_manifest(JID))[0]["outcome"] == "unknown"
    # an in_progress entry with no allowance recorded gets the default 660 s from its time
    fresh = GpuRelease(segment=1, at=datetime.now(UTC), outcome="in_progress")
    assert gpu_release_problems(m.model_copy(update={"openshift": OpenShiftRuntime(
        namespace=NS, gpu_release=[fresh])})) == []


def test_gpu_release_outcome_in_progress_round_trips_and_unknowns_stay_unknown():
    r = GpuRelease(segment=1, at=T0, outcome="in_progress", expected_by=T0)
    assert GpuRelease.model_validate(r.model_dump(mode="json")) == r
    assert GpuRelease(segment=1, at=T0, outcome="whatever").outcome == "unknown"


# ------------------------------------------------------------------ I6: metrics paging


def test_client_pages_metrics_transparently_and_exactly(tmp_path):
    """I6: the client follows the controller's pages (by file offset, so a resumed run whose
    steps go backwards loses nothing) and returns what one unpaged read did; ``limit`` stops
    early; an older controller (no ``truncated``) is one page."""
    pts = [{"name": "loss", "value": float(i), "step": i % 7} for i in range(12)]

    def page(lo: int, hi: int, more: bool) -> _Resp:
        body: dict[str, Any] = {"points": pts[lo:hi], "truncated": more}
        if more:
            body.update(next_offset=hi * 100, next_since_step=max(p["step"] for p in pts[lo:hi]))
        return _Resp(200, json.dumps(body).encode())

    api = _Api(page(0, 5, True), page(5, 10, True), page(10, 12, False))
    c = ControllerClient(api, NS, "t")
    assert c.metrics(JID, None, 2) == pts
    offsets = [dict(call[2]["query_params"])["offset"] for call in api.calls]
    assert offsets == ["0", "500", "1000"]
    assert all(dict(call[2]["query_params"])["since_step"] == "2" for call in api.calls)

    api = _Api(page(0, 5, True), page(5, 10, True))
    assert ControllerClient(api, NS, "t").metrics(JID, None, None, limit=7) == pts[:7]
    assert len(api.calls) == 2

    api = _Api(_Resp(200, json.dumps({"points": pts}).encode()))  # an older controller
    assert ControllerClient(api, NS, "t").metrics(JID, None, None) == pts
    stuck = _Resp(200, json.dumps({"points": [], "truncated": True, "next_offset": 0}).encode())
    api = _Api(stuck)  # a page that makes no progress is the end, never a loop
    assert ControllerClient(api, NS, "t").metrics(JID, None, None) == []


# ------------------------------------------------------------------ I7: GPU pod defaults


def test_submit_of_a_gpu_job_without_cpus_or_memory_names_the_defaults_once(tmp_path,
                                                                            monkeypatch,
                                                                            capsys):
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    fake = FakeControllerClient()
    home = repo / "runs"
    lab = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: fake), repo=repo,
              home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest(accelerators="H100:2"))
    lab.submit(JobSpec(command="python exp.py", resources=res), preflight=False)
    lab.submit(JobSpec(command="python exp.py", resources=res), preflight=False)
    err = capsys.readouterr().err
    assert err.count("8 CPUs and 32Gi of memory") == 1 and "--cpus" in err and "--memory" in err
    _, cpu = resolve_backend_profile("openshift", ResourceRequest())
    lab.submit(JobSpec(command="python exp.py", resources=cpu), preflight=False)
    _, sized = resolve_backend_profile("openshift", ResourceRequest(
        accelerators="H100:1", cpus=2, memory="8GB"))
    lab2 = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: fake), repo=repo,
               home=home)
    lab2.submit(JobSpec(command="python exp.py", resources=sized), preflight=False)
    assert "CPUs and" not in capsys.readouterr().err  # CPU-only, or both given: nothing to say


def test_a_release_refresh_the_controller_cannot_answer_is_not_retried_at_once(tmp_path):
    """A `wait` over many cancelled jobs with a dead controller must not pay each refresh's
    timeout in turn: after one failure the backend leaves the refreshes for a minute."""
    late = datetime.now(UTC)
    rel = GpuRelease(segment=1, at=late, outcome="in_progress", expected_by=late)
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.cancelled).model_copy(
        update={"openshift": OpenShiftRuntime(namespace=NS, gpu_release=[rel])}))
    other = "20261202-101600-d4e5f6"
    store.create(_ocp_manifest(other, status=JobState.cancelled).model_copy(
        update={"openshift": OpenShiftRuntime(namespace=NS, gpu_release=[rel])}))
    fake.errors["record"] = [ControllerUnavailable("no running lab-controller pod")]
    b.status(JID)
    b.status(other)
    assert fake.calls.count("record") == 1


def test_a_cancel_records_the_segment_it_released_not_a_stale_count(tmp_path, monkeypatch):
    """The manifest last saw segment 2; the controller had started segment 3, whose pod the
    cancel found lingering. The release is segment 3's -- so the controller's earlier
    `confirmed` for segment 2 can never be taken for it."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    store.update_manifest(JID, openshift=OpenShiftRuntime(namespace=NS, segments=2))
    monkeypatch.setattr(ocp_client, "cancel_via_api_detailed", lambda j: ocp_client.CancelResult(
        "in_progress", "1 pod(s) still present", (3,)))
    b.cancel(JID)
    [rel] = store.read_manifest(JID).openshift.gpu_release
    assert (rel.segment, rel.outcome) == (3, "in_progress")
    fake.records[JID] = _record(JID, "cancelled", segments=3, active_job="lab-x-s3", gpu_release=[
        {"segment": 2, "at": T0.isoformat(), "outcome": "confirmed"}])
    b.status(JID)
    assert store.read_manifest(JID).openshift.gpu_release[0].outcome == "in_progress"


def test_an_in_progress_release_without_a_zone_never_crashes_the_problem_list():
    from lab.core import gpu_release_problems

    naive = datetime(2026, 12, 2, 20, 0)  # a hand-edited or foreign manifest: no zone
    m = _ocp_manifest(status=JobState.cancelled).model_copy(update={"openshift": OpenShiftRuntime(
        namespace=NS, gpu_release=[GpuRelease(segment=1, at=naive, outcome="in_progress")])})
    [problem] = gpu_release_problems(m, at=datetime(2026, 12, 2, 21, 0, tzinfo=UTC))
    assert problem["outcome"] == "in_progress"
    assert gpu_release_problems(m, at=datetime(2026, 12, 2, 20, 5, tzinfo=UTC)) == []


def test_a_terminal_read_whose_release_is_unconfirmed_does_not_mark_the_fetch(tmp_path):
    """The terminal status read fetches the outputs too; when the controller's record still
    holds the segment (``active_job``: its pod not confirmed gone), that fetch may be partial and
    gc must keep the volume's copy. A later `lab fetch` once released marks it."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _finished(fake, __lab_success=b"", results__csv=b"seed\n0\n")
    fake.records[JID]["active_job"] = "lab-x-s2"
    assert b.status(JID) is JobState.succeeded
    assert store.read_manifest(JID).openshift.outputs_fetched_at is None
    fake.records[JID]["active_job"] = None
    b.collect_artifacts(JID, str(store.job_dir(JID)))
    assert store.read_manifest(JID).openshift.outputs_fetched_at is not None


def _age_release_check(store: JobStore, by: timedelta) -> None:
    """Move the job's last release check back by ``by`` (time passing)."""
    o = store.read_manifest(JID).openshift
    assert o is not None and o.releases_checked_at is not None
    store.update_manifest(JID, openshift=o.model_copy(
        update={"releases_checked_at": o.releases_checked_at - by}))


@pytest.mark.parametrize("answer", ["same unknown", "record gone"])
def test_a_release_the_controller_has_nothing_newer_on_is_not_asked_on_every_read(
    tmp_path, answer
):
    """Task 18 #5: a finished job whose release stays `unknown` on both sides -- or whose record
    is gone from the controller (404) -- paid a port-forward and a record read on every `lab
    status`. The check is recorded in the manifest, so separate CLI calls share it: asked again
    after ten minutes (one minute while a release is still inside its allowance)."""
    old = datetime.now(UTC) - timedelta(hours=2)
    rel = GpuRelease(segment=1, at=old, outcome="unknown", detail="pods linger")
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.cancelled).model_copy(
        update={"openshift": OpenShiftRuntime(namespace=NS, segments=1, gpu_release=[rel])}))
    if answer == "same unknown":
        fake.records[JID] = _record(JID, "cancelled", segments=1, active_job="lab-x-s1",
                                    gpu_release=[{"segment": 1, "at": T0.isoformat(),
                                                  "outcome": "unknown"}])
    b.status(JID)
    assert fake.calls.count("record") == 1
    assert store.read_manifest(JID).openshift.releases_checked_at is not None
    fresh = OpenShiftBackend(tmp_path / "runs", tmp_path, client_factory=lambda: fake)
    fresh.status(JID)  # another `lab status` process: still no call
    b.status(JID)
    assert fake.calls.count("record") == 1
    _age_release_check(store, timedelta(minutes=9))
    b.status(JID)
    assert fake.calls.count("record") == 1
    _age_release_check(store, timedelta(minutes=2))
    fresh.status(JID)
    # The same answer is asked again after ten minutes; a record the controller no longer has
    # (404) is never asked again (Task 20 M5).
    assert fake.calls.count("record") == (2 if answer == "same unknown" else 1)
    o = store.read_manifest(JID).openshift
    assert o.gpu_release[0].outcome == "unknown"
    assert (o.controller_record_gone_at is None) == (answer == "same unknown")


# ------------------------------------------------------------------ F11: a read between two saves


def _between_saves(fake: FakeControllerClient) -> None:
    """The controller's record as it is between its two saves: terminal (the segment's outcome
    applied) with ``active_job`` still set and no release yet -- `_release_active` saves it so
    before it deletes the Job, and the release a few seconds later."""
    _finished(fake, __lab_success=b"", results__csv=b"seed\n0\n")
    fake.records[JID].update(segments=1, active_job="lab-x-s1", gpu_release=[])


def _released_now(fake: FakeControllerClient) -> None:
    fake.records[JID].update(active_job=None, gpu_release=[
        {"segment": 1, "at": T0.isoformat(), "outcome": "confirmed", "detail": "no pods left"}])


def test_a_terminal_read_between_the_controllers_two_saves_is_repaired(tmp_path):
    """F11 (live, 1 job in 12): the terminal status read landed between the controller's save of
    the terminal record (``active_job`` still set) and its save of the release. The job was
    finalized with no release at all and its fetch unmarked, and nothing ever looked again. It now
    records the segment's release as ``in_progress`` (no alarm inside its allowance); a later read
    takes the controller's confirmation, downloads the outputs again (the pod may have written
    more) and marks the fetch."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    fake.schedule = lambda timeout=None: {"schedule": {"grace_s": 60}}  # type: ignore[method-assign]
    _between_saves(fake)
    before = datetime.now(UTC)
    assert b.status(JID) is JobState.succeeded
    o = store.read_manifest(JID).openshift
    [rel] = o.gpu_release
    assert (rel.segment, rel.outcome) == (1, "in_progress")
    assert rel.expected_by is not None and rel.expected_by >= before + timedelta(seconds=120)
    assert o.outputs_fetched_at is None

    _released_now(fake)
    fake.job_files[JID]["run/results.csv"] = b"seed\n0\n1\n"  # written after the first copy
    assert b.status(JID) is JobState.succeeded
    o = store.read_manifest(JID).openshift
    assert [(g.segment, g.outcome) for g in o.gpu_release] == [(1, "confirmed")]
    assert o.outputs_fetched_at is not None
    assert (store.output_dir(JID) / "results.csv").read_text() == "seed\n0\n1\n"
    calls = list(fake.calls)
    b.status(JID)
    assert fake.calls == calls  # settled and fetched: no more round trips


def test_a_terminal_read_whose_record_already_has_the_release_adds_none(tmp_path):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _between_saves(fake)
    fake.records[JID]["gpu_release"] = [{"segment": 1, "at": T0.isoformat(), "outcome": "unknown",
                                         "detail": "pods linger past the allowance"}]
    b.status(JID)
    assert [(g.segment, g.outcome) for g in store.read_manifest(JID).openshift.gpu_release] == [
        (1, "unknown")]


def test_lab_wait_on_a_job_read_between_the_saves_reports_no_release_problem(tmp_path,
                                                                            monkeypatch):
    """The in_progress entry is inside its allowance: no `gpu_release_problems`, no stderr
    warning, exit 0 -- the job is not wrongly alarming while its controller finishes."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _between_saves(fake)
    summary = Lab(backend=b, repo=tmp_path, home=tmp_path / "runs").wait_summary(
        [JID], interval=0.01, timeout=5)
    assert summary["all_terminal"] and summary["jobs"][0]["state"] == "succeeded"
    assert summary["jobs"][0]["gpu_release_problems"] == []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LAB_REPO_DIR", str(tmp_path))
    monkeypatch.setattr(ocp_client, "default_client", lambda: fake)
    result = runner.invoke(app, ["wait", JID, "--interval", "0.01"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["jobs"][0]["gpu_release_problems"] == []
    assert "GPU release" not in result.stderr


def test_a_refetch_that_fails_leaves_the_fetch_unmarked_and_says_so_once(tmp_path, capsys):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    _between_saves(fake)
    b.status(JID)
    capsys.readouterr()
    _released_now(fake)
    fake.errors["files"] = [ControllerUnavailable("the port-forward broke")]
    assert b.status(JID) is JobState.succeeded  # never fails the status read
    o = store.read_manifest(JID).openshift
    assert o.outputs_fetched_at is None
    assert o.gpu_release[0].outcome == "confirmed"  # the release is still taken
    err = capsys.readouterr().err
    assert err.count(f"[lab] {JID}:") == 1 and f"lab fetch {JID}" in err
    b.status(JID)  # inside the quiet window: no second try, no second line
    assert capsys.readouterr().err == "" and fake.calls.count("files") == 2


def test_a_terminal_job_unmarked_for_another_reason_is_refetched_once(tmp_path):
    """F11 (3): a terminal job whose release is confirmed but whose fetch was never marked (here a
    legacy manifest, finalized before the marker existed) is fetched again and marked by a status
    read -- at most once per quiet window, never a call per read."""
    m = _ocp_manifest(status=JobState.succeeded).model_copy(update={"openshift": OpenShiftRuntime(
        namespace=NS, segments=1, gpu_release=[GpuRelease(segment=1, at=T0, outcome="confirmed")])})
    store, fake, b = _seeded(tmp_path, m)
    _finished(fake, __lab_success=b"", results__csv=b"seed\n0\n")
    fake.records[JID]["active_job"] = None
    b.status(JID)
    assert store.read_manifest(JID).openshift.outputs_fetched_at is not None
    assert (store.output_dir(JID) / "results.csv").read_text() == "seed\n0\n"
    calls = list(fake.calls)
    b.status(JID)
    assert fake.calls == calls


def test_a_cancelled_record_still_holding_its_segment_never_marks_the_fetch(tmp_path):
    """Task 18 #1 unchanged by F11: the refresh re-fetches and marks only once the controller's
    record is terminal *and* released."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.cancelled))
    fake.job_files[JID] = {"run/results.csv": b"seed\n0\n"}
    fake.records[JID] = _record(JID, "cancelled", segments=1, active_job="lab-x-s1")
    b.status(JID)
    assert store.read_manifest(JID).openshift.outputs_fetched_at is None
    assert "files" not in fake.calls  # nothing is downloaded while the pod may still write
    _age_release_check(store, timedelta(minutes=11))
    fake.records[JID] = _record(JID, "cancelled", segments=1)
    b.status(JID)
    assert store.read_manifest(JID).openshift.outputs_fetched_at is not None


# ------------------------------------------------------------------ Task 20 fix round 1

JOB_B = "20261202-101600-d4e5f6"


def test_a_sweep_wait_settles_a_placeholder_before_its_summary(tmp_path, monkeypatch, capsys):
    """Review I1: `lab wait` drops a job from its polls once it is terminal, and its closing read
    did not ask again -- so an F11 `in_progress` placeholder, confirmed by the controller seconds
    later, became a false "GPU release not confirmed" once the other jobs ran past its allowance.
    The closing read now settles a finished openshift job's unsettled release (bounded by the
    quiet window); local/skypilot jobs are untouched."""
    import lab.backends.openshift as ocp_backend

    monkeypatch.setattr(ocp_backend, "_RELEASE_SLACK_S", 0.0)  # with grace 0: the allowance
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))  # passes at once
    store.create(_ocp_manifest(JOB_B, status=JobState.running))
    fake.schedule = lambda timeout=None: {"schedule": {"grace_s": 0}}  # type: ignore[method-assign]
    _between_saves(fake)
    fake.records[JOB_B] = _record(JOB_B, "running", segments=1)
    fake.job_files[JOB_B] = {"run/.lab_success": b""}
    polls = {"b": 0}
    real_record = fake.record

    def record(job_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        if job_id == JOB_B:
            polls["b"] += 1
            if polls["b"] == 2:
                _released_now(fake)  # the controller confirms the first job's release
            if polls["b"] == 3:  # the second job finishes, well past the first's allowance
                fake.records[JOB_B] = _record(JOB_B, "succeeded", exit_code=0, segments=1,
                                              gpu_release=[{"segment": 1, "at": T0.isoformat(),
                                                            "outcome": "confirmed"}])
        return real_record(job_id, timeout=timeout)

    fake.record = record  # type: ignore[method-assign]
    lab = Lab(backend=b, repo=tmp_path, home=tmp_path / "runs")
    summary = lab.wait_summary([JID, JOB_B], interval=0.01, timeout=10)
    assert summary["all_terminal"]
    jobs = {j["job_id"]: j for j in summary["jobs"]}
    assert jobs[JID]["gpu_release_problems"] == [] and jobs[JOB_B]["gpu_release_problems"] == []
    [rel] = store.read_manifest(JID).openshift.gpu_release
    assert rel.outcome == "confirmed"


def test_a_due_check_when_an_in_progress_allowance_ran_out_since_the_last_ask():
    """Review M3: the last ask was inside the allowance; once `expected_by` has passed since, the
    verdict may have changed -- ask again at once, not ten minutes later."""
    from lab.backends.openshift import _recheck_due

    t = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    rel = GpuRelease(segment=1, at=t - timedelta(minutes=10), outcome="in_progress",
                     expected_by=t - timedelta(seconds=1))
    o = OpenShiftRuntime(namespace=NS, gpu_release=[rel],
                         releases_checked_at=t - timedelta(seconds=20))
    assert _recheck_due(o, t)  # expected_by fell between the last ask and now
    later = o.model_copy(update={"releases_checked_at": t - timedelta(seconds=0.5)})
    assert not _recheck_due(later, t)  # asked after it passed: the 10-minute cadence holds


def _unfetched_finished(tmp_path: Path, **files: bytes) -> tuple[JobStore, Any, Any]:
    """A finished job whose fetch was never marked; the controller's record is released."""
    m = _ocp_manifest(status=JobState.succeeded).model_copy(update={"openshift": OpenShiftRuntime(
        namespace=NS, segments=1, gpu_release=[GpuRelease(segment=1, at=T0, outcome="confirmed")])})
    store, fake, b = _seeded(tmp_path, m)
    _finished(fake, **files)
    fake.records[JID]["active_job"] = None
    return store, fake, b


def test_a_refetch_says_what_it_pulls_and_that_interrupting_it_is_safe(tmp_path, capsys):
    """Review M1 + M4: a status read that downloads says so first -- how many files, how big,
    which are new and which changed since the first copy, that ^C is safe and `lab fetch`
    resumes."""
    store, fake, b = _unfetched_finished(tmp_path, results__csv=b"seed\n0\n1\n", more__csv=b"x\n")
    (store.output_dir(JID) / "results.csv").write_text("seed\n0\n")  # the first copy
    b.status(JID)
    err = capsys.readouterr().err
    [line] = [x for x in err.splitlines() if x.startswith(f"[lab] {JID}:")]
    assert "2 files" in line and "1 added" in line and "1 changed" in line
    assert "^C" in line and f"lab fetch {JID}" in line
    assert (store.output_dir(JID) / "results.csv").read_text() == "seed\n0\n1\n"
    assert store.read_manifest(JID).openshift.outputs_fetched_at is not None


def test_a_refetch_with_nothing_new_is_quiet(tmp_path, capsys):
    store, fake, b = _unfetched_finished(tmp_path, results__csv=b"seed\n0\n")
    (store.output_dir(JID) / "results.csv").write_text("seed\n0\n")
    b.status(JID)
    assert capsys.readouterr().err == ""
    assert store.read_manifest(JID).openshift.outputs_fetched_at is not None


def test_a_big_refetch_is_left_to_lab_fetch(tmp_path, monkeypatch, capsys):
    """Review M1: above the threshold a status read does not download at all (an agent's MCP
    `status` must not look hung for minutes): it names the size and says to run `lab fetch`."""
    import lab.backends.openshift as ocp_backend

    monkeypatch.setattr(ocp_backend, "REFETCH_MAX_BYTES", 10)
    store, fake, b = _unfetched_finished(tmp_path, results__csv=b"x" * 100)
    b.status(JID)
    assert "download" not in fake.calls
    assert store.read_manifest(JID).openshift.outputs_fetched_at is None
    err = capsys.readouterr().err
    assert f"run `lab fetch {JID}`" in err and "100 B" in err


def test_the_default_refetch_threshold_is_200_mib():
    import lab.backends.openshift as ocp_backend

    assert ocp_backend.REFETCH_MAX_BYTES == 200 << 20


def test_a_refetch_that_brings_a_missing_sentinel_says_so_and_keeps_the_verdict(tmp_path,
                                                                               capsys):
    """Review M4: the first copy missed `.lab_success` (an NFS-like volume can hide a fresh file)
    and the job was recorded failed for it; the re-fetch brings it down. The recorded state never
    flips silently -- it stays failed, and stderr says exactly that."""
    store, fake, b = _unfetched_finished(tmp_path, __lab_success=b"", results__csv=b"seed\n0\n")
    reason = ("the controller reported success, but the run's success sentinel (.lab_success) "
              "was not among its outputs")
    store.update_manifest(JID, status=JobState.failed, end_reason=reason)
    b.status(JID)
    m = store.read_manifest(JID)
    assert m.status is JobState.failed and m.end_reason == reason
    err = capsys.readouterr().err
    assert ".lab_success" in err and "still recorded failed" in err


def test_a_record_gone_from_the_controller_is_not_asked_again(tmp_path):
    """Review M5: a finished, unfetched job whose record the controller no longer has (404: the
    volume was wiped, or another tool removed it) was asked about every ten minutes forever."""
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.cancelled))
    b.status(JID)
    assert fake.calls.count("record") == 1
    assert store.read_manifest(JID).openshift.controller_record_gone_at is not None
    _age_release_check(store, timedelta(hours=2))
    b.status(JID)
    assert fake.calls.count("record") == 1


# ------------------------------------------------------------------ S-4: one listing a refresh


class _Listing(FakeControllerClient):
    """A controller client whose listing and record reads are logged as ``(refresh, method,
    job_id)``, the refresh being the wait's (``clock``, advanced by :func:`_drive`). ``hidden``
    jobs are left out of the listing; ``old`` answers it as a controller older than
    ``records=1`` does (the summary rows only)."""

    def __init__(self, clock: list[int], namespace: str = NS) -> None:
        super().__init__(namespace)
        self.clock = clock
        self.hidden: set[str] = set()
        self.old = False
        self.log: list[tuple[int, str, str | None]] = []

    def record(self, job_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        self.log.append((self.clock[0], "record", job_id))
        return super().record(job_id, timeout=timeout)

    def list_jobs(self, *, sizes: bool = False, records: bool = False,
                  timeout: float | None = None) -> list[dict[str, Any]]:
        self.log.append((self.clock[0], "list_jobs", None))
        rows = super().list_jobs(sizes=sizes, records=records and not self.old, timeout=timeout)
        return [r for r in rows if r["job_id"] not in self.hidden]

    def reads(self, refresh: int) -> list[str]:
        """The jobs whose record was read on its own in ``refresh``, in order."""
        return [str(j) for r, m, j in self.log if r == refresh and m == "record"]

    def listings(self, refresh: int) -> int:
        return sum(1 for r, m, _j in self.log if r == refresh and m == "list_jobs")


def _drive(monkeypatch: pytest.MonkeyPatch, clock: list[int],
           steps: list[Callable[[], None]], *, cap: int = 20) -> None:
    """Number the wait's refreshes from 1 in ``clock``: each sleep between two refreshes runs the
    next of ``steps`` (the cluster moving on) and starts the next refresh. A wait still going
    after ``cap`` refreshes is a test bug, never a spin."""

    def sleep(_seconds: float) -> None:
        if steps:
            steps.pop(0)()
        clock[0] += 1
        assert clock[0] <= cap, "the wait never ended"

    monkeypatch.setattr(time, "sleep", sleep)


def _ids(n: int, tag: str = "a1b2c3") -> list[str]:
    return [f"20261202-1015{i:02d}-{tag}" for i in range(n)]


def _done(fake: FakeControllerClient, jid: str, state: str = "succeeded",
          **extra: Any) -> None:
    """``jid``'s record ends as ``state``, its one segment released, its outputs on the volume."""
    rec: dict[str, Any] = {
        "exit_code": 0 if state == "succeeded" else 1, "segments": 1,
        "started_at": T0.isoformat(), "ended_at": (T0 + timedelta(hours=1)).isoformat(),
        "terminal_at": (T0 + timedelta(hours=1)).isoformat(), "run_seconds": 60.0,
        "end_reason": None if state == "succeeded" else "exited 1",
        "gpu_release": [{"segment": 1, "at": T0.isoformat(), "outcome": "confirmed"}],
    }
    rec.update(extra)
    fake.records[jid] = _record(jid, state, **rec)
    fake.job_files[jid] = {"run/.lab_success": b""} if state == "succeeded" else {}
    fake.log_lines[jid] = ["done"]


def _queued_jobs(home: Path, fake: FakeControllerClient, ids: list[str],
                 **runtime: Any) -> None:
    store = JobStore(home)
    for jid in ids:
        store.create(_ocp_manifest(jid).model_copy(update={
            "openshift": OpenShiftRuntime(namespace=NS, **runtime)}))
        fake.records[jid] = _record(jid, "queued")


def _lab_on(home: Path, root: Path, fake: FakeControllerClient) -> Lab:
    return Lab(backend=OpenShiftBackend(home, root, client_factory=lambda: fake), repo=root,
               home=home)


def test_a_wait_over_n_jobs_reads_them_from_one_listing_a_refresh(tmp_path, monkeypatch):
    """S-4: a refresh over N OpenShift jobs cost one record read each, one port-forward per read
    (252 s at 300 jobs, against P6's 60 s). Now it is one `list_jobs` carrying every job's
    record, each applied exactly as its own read would be -- through the finish (outputs first,
    then the terminal status) -- and no job is read on its own."""
    home, clock = tmp_path / "runs", [1]
    fake = _Listing(clock)
    ids = _ids(6)
    _queued_jobs(home, fake, ids)

    def start() -> None:
        for jid in ids:
            fake.records[jid] = _record(jid, "running", segments=1, started_at=T0.isoformat(),
                                        active_job=f"lab-{jid}-s1")

    _drive(monkeypatch, clock, [start, lambda: [_done(fake, jid) for jid in ids]])
    summary = _lab_on(home, tmp_path, fake).wait_summary(ids, interval=0.01, timeout=60)
    assert summary["all_terminal"] and {j["state"] for j in summary["jobs"]} == {"succeeded"}
    assert clock[0] == 3
    assert [fake.listings(r) for r in (1, 2, 3)] == [1, 1, 1]
    assert [fake.reads(r) for r in (1, 2, 3)] == [[], [], []]
    store = JobStore(home)
    for jid in ids:
        m = store.read_manifest(jid)
        assert m.started_at == T0 and m.exit_code == 0 and m.cost is not None
        assert (store.output_dir(jid) / ".lab_success").is_file()  # fetched before succeeded
        assert m.openshift.outputs_fetched_at is not None  # type: ignore[union-attr]


def test_a_wait_lists_each_cluster_once_a_refresh(tmp_path, monkeypatch):
    """Jobs go to the cluster they were submitted to (I3): one listing per recorded target,
    through that target's client, never the current context's."""
    home, clock = tmp_path / "runs", [1]
    fakes = {"ocp-a": _Listing(clock), "ocp-b": _Listing(clock)}
    current = _Listing(clock)
    hosts = {"ocp-a": HOST_A, "ocp-b": HOST_B}
    by_ctx = {"ocp-a": _ids(2, "aaaaaa"), "ocp-b": _ids(3, "bbbbbb")}
    for ctx, ids in by_ctx.items():
        _queued_jobs(home, fakes[ctx], ids, context=ctx, api_host=hosts[ctx])
    everyone = [*by_ctx["ocp-a"], *by_ctx["ocp-b"]]
    _drive(monkeypatch, clock, [lambda: None, lambda: [
        _done(fakes[ctx], jid) for ctx, ids in by_ctx.items() for jid in ids]])
    b = OpenShiftBackend(home, tmp_path, client_factory=lambda: current,
                         job_client_factory=lambda jid, t: fakes[t.context])
    summary = Lab(backend=b, repo=tmp_path, home=home).wait_summary(
        everyone, interval=0.01, timeout=60)
    assert summary["all_terminal"]
    for ctx in by_ctx:
        assert [fakes[ctx].listings(r) for r in (1, 2, 3)] == [1, 1, 1], ctx
        assert [fakes[ctx].reads(r) for r in (1, 2, 3)] == [[], [], []], ctx
    assert current.calls == []


def test_a_job_the_listing_leaves_out_is_read_on_its_own(tmp_path, monkeypatch):
    home, clock = tmp_path / "runs", [1]
    fake = _Listing(clock)
    ids = _ids(3)
    _queued_jobs(home, fake, ids)
    fake.hidden = {ids[0]}

    def runs() -> None:
        fake.records[ids[0]] = _record(ids[0], "running", segments=1, active_job="lab-x-s1")

    _drive(monkeypatch, clock, [runs, lambda: [_done(fake, jid) for jid in ids]])
    lab = _lab_on(home, tmp_path, fake)
    seen: list[str] = []
    real = lab._resolve_manifest

    def spy(job_id: str, **kw: Any) -> Any:
        out = real(job_id, **kw)
        if job_id == ids[0]:
            seen.append(out[0].status.value)
        return out

    lab._resolve_manifest = spy  # type: ignore[method-assign]
    summary = lab.wait_summary(ids, interval=0.01, timeout=60)
    assert summary["all_terminal"]
    assert [fake.reads(r) for r in (1, 2, 3)] == [[ids[0]]] * 3
    assert seen[:3] == ["queued", "running", "succeeded"]  # each refresh saw its real state
    assert JobStore(home).read_manifest(ids[0]).openshift.segments == 1  # type: ignore[union-attr]


def test_a_failing_listing_reads_every_job_on_its_own(tmp_path, monkeypatch, capsys):
    """A listing that fails reads every job as before, and the wait says once why its refreshes
    cost what they cost. The listing is not asked again for a minute."""
    home, clock = tmp_path / "runs", [1]
    fake = _Listing(clock)
    ids = _ids(3)
    _queued_jobs(home, fake, ids)
    fake.errors["list_jobs"] = [ControllerError(500, "listing the volume's jobs: HTTP 500")] * 9
    _drive(monkeypatch, clock, [lambda: None, lambda: [_done(fake, jid) for jid in ids]])
    summary = _lab_on(home, tmp_path, fake).wait_summary(ids, interval=0.01, timeout=60)
    assert summary["all_terminal"] and {j["state"] for j in summary["jobs"]} == {"succeeded"}
    assert [fake.listings(r) for r in (1, 2, 3)] == [1, 0, 0]
    for r in (1, 2, 3):
        assert sorted(fake.reads(r)) == sorted(ids), r
    err = capsys.readouterr().err
    assert err.count("could not list its jobs") == 1 and "HTTP 500" in err


def test_a_controller_older_than_the_records_listing_is_read_job_by_job(tmp_path, monkeypatch,
                                                                        capsys):
    """An older controller ignores ``records=1`` and lists summary rows: nothing to apply, so
    every job is read on its own, and the wait says once that the controller wants upgrading."""
    home, clock = tmp_path / "runs", [1]
    fake = _Listing(clock)
    fake.old = True
    ids = _ids(3)
    _queued_jobs(home, fake, ids)
    _drive(monkeypatch, clock, [lambda: [_done(fake, jid) for jid in ids]])
    summary = _lab_on(home, tmp_path, fake).wait_summary(ids, interval=0.01, timeout=60)
    assert summary["all_terminal"] and {j["state"] for j in summary["jobs"]} == {"succeeded"}
    assert [fake.listings(r) for r in (1, 2)] == [1, 0]
    assert [sorted(fake.reads(r)) for r in (1, 2)] == [sorted(ids)] * 2
    err = capsys.readouterr().err
    assert err.count("lab openshift setup") == 1 and "carries no records" in err


def test_an_auth_error_on_the_listing_leaves_the_wait_as_it_was(tmp_path, monkeypatch, capsys):
    """An expired login: each job's own read says so, as before (once per job per 10 minutes),
    and the wait goes on; the listing adds nothing of its own and is asked again next refresh."""
    home, clock = tmp_path / "runs", [1]
    fake = _Listing(clock)
    ids = _ids(2)
    _queued_jobs(home, fake, ids)
    fake.errors["list_jobs"] = [OcpAuthError("HTTP 401")]
    fake.errors["record"] = [OcpAuthError("HTTP 401"), OcpAuthError("HTTP 401")]
    _drive(monkeypatch, clock, [lambda: [_done(fake, jid) for jid in ids]])
    summary = _lab_on(home, tmp_path, fake).wait_summary(ids, interval=0.01, timeout=60)
    assert summary["all_terminal"] and {j["state"] for j in summary["jobs"]} == {"succeeded"}
    assert [fake.listings(r) for r in (1, 2)] == [1, 1]
    assert sorted(fake.reads(1)) == sorted(ids) and fake.reads(2) == []
    err = capsys.readouterr().err
    assert err.count("oc login") == 2 and "could not list" not in err


def test_failing_ticks_reach_the_waits_stderr_through_the_listing(tmp_path, monkeypatch, capsys):
    """F16 through the bulk read: each listed record carries the controller's tick health, and
    applying it says what a job's own read says -- once per job per 10 minutes -- and records
    the `controller_problem`."""
    home, clock = tmp_path / "runs", [1]
    fake = _Listing(clock)
    ids = _ids(2)
    _queued_jobs(home, fake, ids)
    for jid in ids:
        fake.records[jid] = _record(jid, "queued", controller_consecutive_failed_ticks=3,
                                    controller_last_tick_error=TICK_ERROR)
    _drive(monkeypatch, clock, [lambda: None, lambda: [_done(fake, jid) for jid in ids]])
    summary = _lab_on(home, tmp_path, fake).wait_summary(ids, interval=0.01, timeout=60)
    assert summary["all_terminal"]
    assert [fake.reads(r) for r in (1, 2, 3)] == [[], [], []]
    err = capsys.readouterr().err
    for jid in ids:
        assert err.count(f"[lab] {jid}: the OpenShift controller's last 3 ticks failed") == 1


def test_a_wait_over_one_job_reads_it_without_a_listing(tmp_path, monkeypatch):
    """A listing carries every job on the volume: for a single job its own read is the same one
    request with a smaller reply, so a cluster with one job to read is read as before."""
    home, clock = tmp_path / "runs", [1]
    fake = _Listing(clock)
    [jid] = _ids(1)
    _queued_jobs(home, fake, [jid])
    _drive(monkeypatch, clock, [lambda: None, lambda: _done(fake, jid)])
    assert _lab_on(home, tmp_path, fake).wait_summary([jid], interval=0.01,
                                                      timeout=60)["all_terminal"]
    assert [fake.listings(r) for r in (1, 2, 3)] == [0, 0, 0]
    assert [fake.reads(r) for r in (1, 2, 3)] == [[jid], [jid], [jid]]


# The same cluster history, waited on with the listing and without it (each job read on its own,
# today's path): J1 starts then succeeds; J2 pauses with its segment's release still pending,
# which the controller then records failed, then fails; J3 is paused with an `unknown` release
# the controller upgrades to confirmed in place, then succeeds; J4 waits behind the cap, then
# succeeds.
_J1, _J2, _J3, _J4 = _ids(4, "c0ffee")
_CLOSE = (T0 + timedelta(hours=2)).isoformat()
_UNKNOWN = {"segment": 1, "at": T0.isoformat(), "outcome": "unknown", "detail": "pods unlistable"}
_CONFIRMED = {"segment": 1, "at": T0.isoformat(), "outcome": "confirmed", "detail": "gone"}
_FAILED = {"segment": 1, "at": T0.isoformat(), "outcome": "failed",
           "detail": "delete refused: 403"}


def _history(fake: FakeControllerClient) -> list[Callable[[], None]]:
    def start() -> None:
        fake.records[_J1] = _record(_J1, "running", segments=1, active_job="lab-j1-s1",
                                    active_close_at=_CLOSE, started_at=T0.isoformat(),
                                    run_seconds=12.0)
        fake.records[_J2] = _record(_J2, "paused", segments=1, active_job="lab-j2-s1",
                                    active_close_at=_CLOSE, paused_reason="window_closed")
        fake.records[_J4] = _record(_J4, "queued", paused_reason="gpu_cap",
                                    waiting_reason="exceeded quota: requests.nvidia.com/gpu")

    def settle() -> None:
        fake.records[_J1] = _record(_J1, "running", segments=1, active_job="lab-j1-s1",
                                    active_close_at=_CLOSE, started_at=T0.isoformat(),
                                    run_seconds=600.0, last_checkpoint_bytes=4096)
        fake.records[_J2] = _record(_J2, "paused", segments=1, gpu_release=[_FAILED],
                                    paused_reason="window_closed")
        fake.records[_J3] = _record(_J3, "paused", segments=1, gpu_release=[_CONFIRMED],
                                    paused_reason="window_closed")

    def end() -> None:
        _done(fake, _J2, "failed", gpu_release=[_FAILED])
        _done(fake, _J3)
        _done(fake, _J4)

    return [start, settle, lambda: _done(fake, _J1), end]


def _wait_through_history(root: Path, monkeypatch: pytest.MonkeyPatch, *,
                          listing: bool) -> tuple[dict[str, Any], list[str], _Listing, Lab]:
    root.mkdir()
    home, clock = root / "runs", [1]
    fake = _Listing(clock)
    store = JobStore(home)
    paused = OpenShiftRuntime(namespace=NS, segments=1, gpu_release=[GpuRelease(**_UNKNOWN)],
                              paused_reason="window_closed")
    running = OpenShiftRuntime(namespace=NS, segments=1)
    for jid, status, runtime in ((_J1, JobState.queued, OpenShiftRuntime(namespace=NS)),
                                 (_J2, JobState.running, running),
                                 (_J3, JobState.paused, paused),
                                 (_J4, JobState.queued, OpenShiftRuntime(namespace=NS))):
        store.create(_ocp_manifest(jid, status=status).model_copy(update={"openshift": runtime}))
    fake.records[_J1] = _record(_J1, "queued")
    fake.records[_J2] = _record(_J2, "running", segments=1, active_job="lab-j2-s1",
                                active_close_at=_CLOSE)
    fake.records[_J3] = _record(_J3, "paused", segments=1, gpu_release=[_UNKNOWN],
                                paused_reason="window_closed")
    fake.records[_J4] = _record(_J4, "queued")
    if not listing:
        fake.old = True  # every job read on its own: today's path
    _drive(monkeypatch, clock, _history(fake))
    lab = _lab_on(home, root, fake)
    snapshots: list[str] = []  # what `--done-file` is rewritten with, in order
    summary = lab.wait_summary([_J1, _J2, _J3, _J4], interval=0.01, timeout=60,
                               on_update=lambda s: snapshots.append(json.dumps(s)))
    return summary, snapshots, fake, lab


def _settled(m: JobManifest) -> dict[str, Any]:
    """What a status read leaves in a manifest, without the clock's own readings (when it
    fetched, when it asked) and this checkout's paths."""
    o = m.openshift.model_dump(  # type: ignore[union-attr]
        mode="json", exclude={"outputs_fetched_at", "releases_checked_at"})
    return {"status": m.status.value, "exit_code": m.exit_code, "end_reason": m.end_reason,
            "started_at": m.started_at, "ended_at": m.ended_at, "openshift": o,
            "cost": m.cost.model_dump(mode="json") if m.cost else None,
            "artifacts": [a.name for a in m.artifacts]}


def test_the_listing_changes_neither_the_summary_nor_the_done_file(tmp_path, monkeypatch):
    """Same cluster history, same summary, same done-file snapshots and the same manifests --
    whether each refresh reads every job from one listing or each job on its own -- and no job
    read on its own with the listing."""
    summary, snapshots, fake, lab = _wait_through_history(tmp_path / "listed", monkeypatch,
                                                          listing=True)
    summary0, snapshots0, fake0, lab0 = _wait_through_history(tmp_path / "each", monkeypatch,
                                                              listing=False)
    assert summary == summary0 and snapshots == snapshots0
    for jid in (_J1, _J2, _J3, _J4):
        assert _settled(lab.manifest(jid)) == _settled(lab0.manifest(jid)), jid
    jobs = {j["job_id"]: j for j in summary["jobs"]}
    assert {j: v["state"] for j, v in jobs.items()} == {
        _J1: "succeeded", _J2: "failed", _J3: "succeeded", _J4: "succeeded"}
    assert [p["outcome"] for p in jobs[_J2]["gpu_release_problems"]] == ["failed"]
    assert jobs[_J3]["gpu_release_problems"] == []
    # The snapshot written when J1 ended: J2's failed release (recorded after its pause) and
    # J3's upgrade (in place, no state change) are both there.
    at_j1 = {j["job_id"]: j for j in json.loads(snapshots[0])["jobs"]}
    assert at_j1[_J1]["state"] == "succeeded" and at_j1[_J2]["state"] == "paused"
    assert [p["outcome"] for p in at_j1[_J2]["gpu_release_problems"]] == ["failed"]
    assert at_j1[_J3]["gpu_release_problems"] == []
    assert [fake.listings(r) for r in (1, 2, 3, 4, 5)] == [1, 1, 1, 1, 1]
    assert sum(len(fake.reads(r)) for r in range(1, 6)) == 0
    assert sum(len(fake0.reads(r)) for r in range(1, 6)) == 19  # 4 a refresh, then 3
