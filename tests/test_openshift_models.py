"""`paused`, the OpenShift request and the runtime record (v0.14.0 foundation).

An OpenShift job is never billed per machine and has nothing to tear down, so it must not be
read as a paid skypilot box by teardown or spend logic; `paused` is a live, non-terminal state.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from helpers import make_manifest

from lab.backends.local import LocalBackend
from lab.core import _TERMINAL_STATES, Lab, _status_fields, has_paid_teardown
from lab.manifest import repo_root
from lab.models import (
    BackendInfo,
    GpuRelease,
    JobManifest,
    JobState,
    OpenShiftRequest,
    OpenShiftRuntime,
    ResourceRequest,
)
from lab.pricing import is_unbilled

NOW = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)


def _lab(tmp_path: Path) -> Lab:
    repo = repo_root(Path.cwd())
    home = tmp_path / "runs"
    return Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home)


def _manifest(job_id: str, state: JobState, provisioner: str = "openshift") -> JobManifest:
    return make_manifest(job_id, "python x.py").model_copy(
        update={"status": state, "backend": BackendInfo(provisioner=provisioner)}
    )


def test_paused_is_not_terminal():
    assert JobState("paused") is JobState.paused
    assert JobState.paused not in _TERMINAL_STATES


def test_legacy_manifest_without_openshift_fields_loads():
    m = make_manifest("20261202-030000-aaaaaa", "python x.py")
    data = json.loads(m.model_dump_json())
    data.pop("openshift", None)
    data["resources"].pop("openshift", None)
    loaded = JobManifest.model_validate(data)
    assert loaded.openshift is None
    assert loaded.resources.openshift is None


def test_request_and_runtime_defaults():
    assert ResourceRequest().openshift is None
    req = OpenShiftRequest()
    assert (req.mounts, req.secret_env, req.expires) == ([], [], None)
    rt = OpenShiftRuntime(namespace="ns")
    assert rt.segments == 0 and rt.gpu_release == [] and rt.run_seconds == 0.0


def test_unknown_release_outcome_reads_as_unknown():
    assert GpuRelease(segment=1, at=NOW, outcome="weird").outcome == "unknown"  # type: ignore[arg-type]
    assert GpuRelease(segment=1, at=NOW, outcome="confirmed").outcome == "confirmed"
    assert GpuRelease(segment=1, at=NOW, outcome=None).outcome == "unknown"  # type: ignore[arg-type]


def test_openshift_job_has_no_paid_teardown_and_is_unbilled():
    m = _manifest("20261202-030000-aaaaaa", JobState.running)
    assert has_paid_teardown(m) is False and is_unbilled(m) is True
    sky = _manifest("20261202-030000-bbbbbb", JobState.running, "skypilot")
    assert has_paid_teardown(sky) is True and is_unbilled(sky) is False
    local = _manifest("20261202-030000-cccccc", JobState.running, "local")
    assert has_paid_teardown(local) is False and is_unbilled(local) is True


def test_wait_summary_does_not_flag_openshift_teardown_unconfirmed(tmp_path):
    ms = [
        _manifest("20261202-030000-aaaaaa", JobState.succeeded),
        _manifest("20261202-030000-bbbbbb", JobState.succeeded, "skypilot"),
    ]
    summary = _lab(tmp_path)._wait_summary_dict(ms, failed_fast=False)
    assert summary["teardown_unconfirmed"] == ["20261202-030000-bbbbbb"]


def test_status_view_reports_release_problems():
    m = _manifest("20261202-030000-aaaaaa", JobState.paused)
    ok = GpuRelease(segment=1, at=NOW, outcome="confirmed")
    bad = GpuRelease(segment=2, at=NOW, outcome="failed", detail="boom")
    m.openshift = OpenShiftRuntime(namespace="ns", segments=2, gpu_release=[ok, bad])
    view = _status_fields(m, state="paused", mirrored=False)
    assert view["openshift"]["gpu_release_problems"] == [bad.model_dump(mode="json")]
    assert view["openshift"]["segments"] == 2
    assert view["placement"]["cloud"] is None
    plain = _status_fields(_manifest("20261202-030000-bbbbbb", JobState.running, "local"),
                           state="running", mirrored=False)
    assert plain["openshift"] is None


def test_paused_job_listed_pending_in_done_file(tmp_path):
    ms = [
        _manifest("20261202-030000-aaaaaa", JobState.paused),
        _manifest("20261202-030000-bbbbbb", JobState.succeeded),
    ]
    summary = _lab(tmp_path)._wait_summary_dict(ms, failed_fast=False)
    assert summary["pending"] == ["20261202-030000-aaaaaa"]
    assert summary["all_terminal"] is False
