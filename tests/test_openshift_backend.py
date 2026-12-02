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
import subprocess
import sys
import tarfile
import types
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
from lab.core import Lab, LabError, build_backend, resolve_backend_profile
from lab.mcp_server import build_server
from lab.models import (
    BackendInfo,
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

    def _enter(self, method: str) -> None:
        self.calls.append(method)
        queued = self.errors.get(method)
        if queued:
            raise queued.pop(0)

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

    def record(self, job_id: str) -> dict[str, Any]:
        self._enter("record")
        if job_id not in self.records:
            raise ControllerError(404, "no such job")
        return dict(self.records[job_id])

    def logs(self, job_id: str, tail: int | None) -> list[str]:
        self._enter("logs")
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

    def schedule(self) -> dict[str, Any]:
        return {"schedule": None}

    def storage(self) -> dict[str, Any]:
        return {"free_bytes": 1, "total_bytes": 2}

    def egress(self) -> dict[str, Any]:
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
    # The pod gets the experiment contract's seed and run id, as every other backend gives them.
    assert "LAB_SEED=7" in spec.command and f"LAB_RUN_ID={job_id}" in spec.command
    assert spec.command.endswith("python exp.py")
    m = lab.manifest(job_id)
    assert m.backend.provisioner == "openshift" and m.status is JobState.queued
    assert m.code.git_dirty and m.code.git_commit
    assert m.cost == CostInfo(
        hourly_usd=0.0, compute_hourly_usd=0.0, hourly_basis="openshift internal (not billed)"
    )
    assert m.openshift == OpenShiftRuntime(namespace=NS)
    assert abs(spec.expires_at - (m.created_at + timedelta(days=7))) < timedelta(seconds=5)
    assert fake.calls == ["upload_bundle", "put_spec"]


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

    def fake_preflight(cloud: str | None, res: ResourceRequest, *, home: Path | None = None):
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
    )
    c = ControllerClient(api, NS, "t")
    assert c.logs(JID, 5) == ["x"]
    c.metrics(JID, ["loss", "acc"], 10)
    c.files(JID, True)
    assert dict(api.calls[0][2]["query_params"]) == {"tail": "5"}
    assert dict(api.calls[1][2]["query_params"]) == {"since_step": "10", "names": "loss,acc"}
    assert dict(api.calls[2][2]["query_params"]) == {"include_checkpoints": "1"}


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
            {"propagation_policy": "Foreground"}) in calls
    assert ("list_namespaced_job", (NS,), {"label_selector": f"lab-job-id={JID}"}) in calls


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


def test_cancel_via_api_unknown_when_pods_linger(monkeypatch):
    job = _ns(metadata=_ns(name="lab-x-s1", labels={"lab-job-id": JID}))
    pod = _ns(metadata=_ns(name="p1"), status=_ns(phase="Running"))
    _stub_kubernetes(monkeypatch, {
        "list_namespaced_job": _ns(items=[job]),
        "list_namespaced_pod": _ns(items=[pod]),
    })
    res = ocp_client.cancel_on_cluster(object(), NS, JID, wait_s=0, poll_s=0)
    assert res.outcome == "unknown" and "still present" in res.detail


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


def test_gpu_release_unknown_shows_in_status_view(tmp_path):
    store, fake, b = _seeded(tmp_path, _ocp_manifest(status=JobState.running))
    fake.records[JID] = _record(JID, "running", segments=1, gpu_release=[
        {"segment": 1, "at": T0.isoformat(), "outcome": "something-new"}])
    b.status(JID)
    [rel] = store.read_manifest(JID).openshift.gpu_release  # type: ignore[union-attr]
    assert isinstance(rel, GpuRelease) and rel.outcome == "unknown"
