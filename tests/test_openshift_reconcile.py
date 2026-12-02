"""``lab reconcile``'s OpenShift pass: ownership is proved, never assumed (incident 2026-08-20).

A leaked segment Job holds GPUs other people need, so the pass destroys only what is provably this
job store's *and* already terminal locally. Everything else is reported and left alone.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest
from fakes.fake_kube import FakeKube
from helpers import make_manifest
from typer.testing import CliRunner

import lab.backends.skypilot as sp
import lab.cli as cli_mod
import lab.core as core_mod
from lab import attribution
from lab.backends.local import LocalBackend
from lab.core import Lab, LabError
from lab.models import JobState
from lab.openshift import kube as kube_mod
from lab.openshift.kube import KubeError
from lab.openshift.objects import runs_dir_hash
from lab.openshift.reconcile import openshift_pass

JOB = "20261202-090000-a1b2c3"
JOB2 = "20261202-090500-d4e5f6"
STRANGER = "20261202-091000-0a0b0c"
runner = CliRunner()


def _seg(kube: FakeKube, job_id: str, runs_hash: str | None, name: str | None = None) -> str:
    name = name or f"lab-{job_id}-s1"
    labels = {"app.kubernetes.io/managed-by": "laboratory", "lab-job-id": job_id,
              "lab-segment": "1"}
    if runs_hash is not None:
        labels["lab-runs-dir"] = runs_hash
    kube.create_job({"metadata": {"name": name, "labels": labels}})
    return name


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    home = tmp_path / "runs"
    home.mkdir()
    monkeypatch.setattr(core_mod, "local_project", lambda: "myproj")
    # every other pass sees an empty world
    monkeypatch.setattr(sp, "list_vast_instances", lambda *a, **k: [])
    monkeypatch.setattr(sp, "list_do_volumes", lambda *a, **k: [])
    not_here = sp.GcpNotConfigured("no ADC")
    monkeypatch.setattr(sp, "list_gcp_instances", lambda *a, **k: (_ for _ in ()).throw(not_here))
    monkeypatch.setattr(sp, "list_gcp_disks", lambda *a, **k: (_ for _ in ()).throw(not_here))
    fake = types.ModuleType("sky")
    fake.get = lambda x: x  # type: ignore[attr-defined]
    fake.status = lambda refresh=None: []  # type: ignore[attr-defined]
    fake.StatusRefreshMode = types.SimpleNamespace(AUTO="AUTO")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sky", fake)
    return Lab(backend=LocalBackend(home=home, repo=tmp_path), repo=tmp_path, home=home)


def _wire(monkeypatch: pytest.MonkeyPatch, kube: FakeKube) -> None:
    monkeypatch.setenv("LAB_OCP_NAMESPACE", "ns1")
    monkeypatch.setattr(kube_mod, "real_kube_ops", lambda ns, *, in_cluster, context=None: kube)


def _job(lab: Lab, job_id: str, status: JobState) -> None:
    lab.store.create(make_manifest(job_id, "x"))
    lab.store.update_manifest(job_id, status=status)


def test_terminal_ours_with_live_pod_is_orphan_and_destroyed_on_apply(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube = FakeKube()
    _job(lab, JOB, JobState.succeeded)
    name = _seg(kube, JOB, runs_dir_hash(lab.home))
    _wire(monkeypatch, kube)

    dry = lab.reconcile(apply=False)
    assert dry["openshift_pass"] == "ran"
    assert [o["name"] for o in dry["openshift_orphans"]] == [name]
    assert kube.deleted == []  # a dry run touches nothing

    done = lab.reconcile(apply=True)
    assert kube.deleted == [name]
    assert done["openshift_destroyed"] == [name]
    assert done["destroy_outcomes"] == []
    assert name not in kube.jobs


def test_label_hash_match_without_store_proof_is_unattributed(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copied label can lie: our hash on a job neither this runs/ nor the index vouches for."""
    kube = FakeKube()
    name = _seg(kube, STRANGER, runs_dir_hash(lab.home))
    _wire(monkeypatch, kube)

    rep = lab.reconcile(apply=True)
    assert rep["openshift_unattributed"] == [name]
    assert rep["openshift_orphans"] == []
    assert kube.deleted == []


def test_missing_labels_are_unattributed(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    kube = FakeKube()
    name = _seg(kube, JOB, None)
    _wire(monkeypatch, kube)
    rep = lab.reconcile(apply=True)
    assert rep["openshift_unattributed"] == [name]
    assert kube.deleted == []


def test_other_runs_dir_is_other_project_never_destroyed(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube = FakeKube()
    _job(lab, JOB, JobState.succeeded)  # even a job id we know, under someone else's hash
    name = _seg(kube, JOB, "f" * 16)
    _wire(monkeypatch, kube)

    rep = lab.reconcile(apply=True)
    assert [o["resource"] for o in rep["openshift_other_projects"]] == [name]
    assert rep["openshift_orphans"] == []
    assert kube.deleted == []


def test_active_job_is_not_orphan(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    kube = FakeKube()
    _job(lab, JOB, JobState.running)
    _seg(kube, JOB, runs_dir_hash(lab.home))
    _wire(monkeypatch, kube)

    rep = lab.reconcile(apply=True)
    assert rep["openshift_orphans"] == []
    assert rep["openshift_unattributed"] == []
    assert kube.deleted == []


def test_index_naming_this_runs_dir_is_proof_but_needs_a_terminal_manifest(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube = FakeKube()
    attribution.record_job(STRANGER, project="myproj", runs_dir=lab.home)
    name = _seg(kube, STRANGER, runs_dir_hash(lab.home))
    _wire(monkeypatch, kube)
    # proven ours, but nothing local says it is terminal: reported, never destroyed
    rep = lab.reconcile(apply=True)
    assert rep["openshift_unattributed"] == [name]
    assert kube.deleted == []


def test_unconfirmed_destroy_exits_5(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    kube = FakeKube()
    _job(lab, JOB, JobState.failed)
    name = _seg(kube, JOB, runs_dir_hash(lab.home))
    kube.fail_delete(name, 500, "apiserver down")
    _wire(monkeypatch, kube)
    monkeypatch.setattr(cli_mod, "_lab", lambda backend="local": lab)

    res = runner.invoke(cli_mod.app, ["reconcile", "--apply", "--yes"])
    assert res.exit_code == 5, res.output
    out = json.loads(res.stdout)
    [o] = out["destroy_outcomes"]
    assert (o["pass"], o["resource"], o["outcome"]) == ("openshift_orphans", name, "unknown")


def test_refused_destroy_is_failed(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    kube = FakeKube()
    _job(lab, JOB, JobState.failed)
    name = _seg(kube, JOB, runs_dir_hash(lab.home))
    kube.fail_delete(name, 403, "forbidden")
    _wire(monkeypatch, kube)
    rep = lab.reconcile(apply=True)
    assert [o["outcome"] for o in rep["destroy_outcomes"]] == ["failed"]


def test_dry_run_orphan_exits_3_and_no_tty_apply_exits_4(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube = FakeKube()
    _job(lab, JOB, JobState.failed)
    _seg(kube, JOB, runs_dir_hash(lab.home))
    _wire(monkeypatch, kube)
    monkeypatch.setattr(cli_mod, "_lab", lambda backend="local": lab)
    monkeypatch.setattr(cli_mod, "_stdin_is_a_tty", lambda: False)

    assert runner.invoke(cli_mod.app, ["reconcile"]).exit_code == 3
    assert runner.invoke(cli_mod.app, ["reconcile", "--apply"]).exit_code == 4
    assert kube.deleted == []


def test_only_filter_limits_destroy_to_the_approved_set(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube = FakeKube()
    _job(lab, JOB, JobState.failed)
    _job(lab, JOB2, JobState.failed)
    a = _seg(kube, JOB, runs_dir_hash(lab.home))
    b = _seg(kube, JOB2, runs_dir_hash(lab.home))
    _wire(monkeypatch, kube)
    rep = lab.reconcile(apply=True, only={f"openshift_orphans:{a}"})
    assert rep["openshift_destroyed"] == [a]
    assert b in kube.jobs


def test_skipped_without_kube_config(lab: Lab) -> None:
    rep = lab.reconcile(apply=True)  # no namespace, no kubeconfig in the test environment
    assert rep["openshift_pass"].startswith("skipped: ")
    assert rep["openshift_orphans"] == []


def test_pass_skipped_when_no_kube_given(lab: Lab) -> None:
    rep = openshift_pass(None, lab.store, lab.home, apply=True, skip_reason="nope")
    assert rep["openshift_pass"] == "skipped: nope"


def test_list_error_raises_on_dry_run_and_is_unknown_on_apply(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube = FakeKube()
    kube.list_error = KubeError(500, "boom")
    _wire(monkeypatch, kube)
    with pytest.raises(LabError, match="OpenShift"):
        lab.reconcile(apply=False)
    rep = lab.reconcile(apply=True)
    assert rep["openshift_pass"].startswith("failed")
    assert rep["pass_errors"].keys() == {"openshift_orphans"}
    assert any(o["pass"] == "openshift_orphans" and o["outcome"] == "unknown"
               for o in rep["destroy_outcomes"])
