"""``lab reconcile``'s OpenShift pass: ownership is proved, never assumed (incident 2026-08-20).

A leaked segment Job holds GPUs other people need, so the pass destroys only what is provably this
job store's *and* already terminal locally. Everything else is reported and left alone.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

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


def test_reconcile_destroy_marks_cancel_before_deleting(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F3 (live): reconcile deleted a provable orphan's segment Job, but the controller's record
    of the job was not terminal -- it recorded the job `paused` and would have started it again
    at the next window (and reconcile would have fired again: GPUs held every window). The job id
    now goes into `lab-cancel` first, so the controller can never restart it."""
    kube = FakeKube(configmaps={"lab-cancel": {"20261201-080000-ffffff": "kept"}})
    _job(lab, JOB, JobState.succeeded)
    name = _seg(kube, JOB, runs_dir_hash(lab.home))
    _wire(monkeypatch, kube)

    lab.reconcile(apply=False)
    assert kube.history == []  # a dry run marks nothing either

    done = lab.reconcile(apply=True)
    assert kube.history == [("mark", JOB), ("delete", name)]  # the mark comes first
    assert kube.configmaps["lab-cancel"] == {"20261201-080000-ffffff": "kept",
                                             JOB: "reconcile: local manifest is succeeded"}
    assert done["openshift_destroyed"] == [name] and done["destroy_outcomes"] == []


def test_reconcile_destroy_when_cancel_mark_fails_is_unknown(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The GPUs come first: a mark that fails still destroys the Job, but the controller was not
    told and may start the job again, so the destroy is not a clean one (exit 5)."""
    kube = FakeKube()
    _job(lab, JOB, JobState.failed)
    name = _seg(kube, JOB, runs_dir_hash(lab.home))
    kube.mark_error = KubeError(403, "configmaps \"lab-cancel\" is forbidden")
    _wire(monkeypatch, kube)
    monkeypatch.setattr(cli_mod, "_lab", lambda backend="local": lab)

    res = runner.invoke(cli_mod.app, ["reconcile", "--apply", "--yes"])
    assert res.exit_code == 5, res.output
    assert kube.history == [("mark", JOB), ("delete", name)] and name not in kube.jobs
    out = json.loads(res.stdout)
    assert out["openshift_destroyed"] == []
    [o] = out["destroy_outcomes"]
    assert (o["pass"], o["resource"], o["outcome"]) == ("openshift_orphans", name, "unknown")
    assert o["detail"] == "controller not told; it may restart the job"
    assert "is forbidden" in o["error"] and "no pods left" in o["error"]
    assert f"[lab] reconcile openshift_orphans {name}: unknown" in res.stderr


def test_reconcile_mark_failure_and_refused_delete_is_failed(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube = FakeKube()
    _job(lab, JOB, JobState.failed)
    name = _seg(kube, JOB, runs_dir_hash(lab.home))
    kube.mark_error = KubeError(None, "connection reset")
    kube.fail_delete(name, 403, "forbidden")
    _wire(monkeypatch, kube)
    [o] = lab.reconcile(apply=True)["destroy_outcomes"]
    assert o["outcome"] == "failed"  # the worse of the two: the Job may still hold GPUs
    assert "controller not told" in o["detail"] and "may still hold GPUs" in o["detail"]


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
    assert set(kube.configmaps["lab-cancel"]) == {JOB}  # only the approved job is marked


def test_skipped_without_kube_config(lab: Lab, capsys: pytest.CaptureFixture[str]) -> None:
    """The conftest points KUBECONFIG at nothing, so this is the same on every machine: no
    kubeconfig is no cluster to cover -- skipped, and silently."""
    rep = lab.reconcile(apply=True)
    assert rep["openshift_pass"].startswith(
        ("skipped: no kubeconfig", "skipped: the `openshift` extra is not installed"))
    assert rep["openshift_orphans"] == [] and rep["pass_errors"] == {}
    assert _pass_lines(capsys) == []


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


# ------------------------------------------------------------------ a skip that a login would fix

PASS_LINE = "[lab] openshift reconcile pass "
SKIP_LINE = PASS_LINE + "skipped: "
HINT = " — log in again (oc login) to cover it"


class ConfigException(Exception):
    """Shaped like ``kubernetes.config.ConfigException`` (matched by name, as core does)."""


def _pass_lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [ln for ln in capsys.readouterr().err.splitlines() if ln.startswith(PASS_LINE)]


@pytest.mark.parametrize("status, says", [
    (401, "your login is missing or has expired"),
    (403, "list on jobs"),
])
def test_an_expired_login_at_listing_names_oc_login(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    status: int, says: str,
) -> None:
    """How an expired `oc login` really surfaces: building the client works (the token is just a
    string in the kubeconfig), and the first call -- the Job listing -- answers 401. A dry run
    still raises on a failed listing, now naming the fix; on apply the pass is recorded as blind
    (exit 5) and stderr names the fix, once."""
    kube = FakeKube()
    kube.list_error = KubeError(status, "Unauthorized" if status == 401 else "jobs is forbidden")
    _wire(monkeypatch, kube)

    with pytest.raises(LabError) as dry:
        lab.reconcile(apply=False)
    assert f"HTTP {status}" in str(dry.value) and says in str(dry.value)
    assert str(dry.value).count("oc login") == 1
    [line] = _pass_lines(capsys)
    assert line.endswith(HINT) and f"HTTP {status}" in line and line.count("oc login") == 1

    rep = lab.reconcile(apply=True)
    assert rep["openshift_pass"].startswith("failed") and "oc login" in rep["openshift_pass"]
    assert rep["pass_errors"].keys() == {"openshift_orphans"}
    assert any(o["pass"] == "openshift_orphans" and o["outcome"] == "unknown"
               for o in rep["destroy_outcomes"])
    err = capsys.readouterr().err
    lines = [ln for ln in err.splitlines() if ln.startswith(PASS_LINE)]
    assert len(lines) == 1 and lines[0].endswith(HINT) and lines[0].count("oc login") == 1
    assert "[lab] reconcile openshift_orphans:" not in err  # one line, not two


def test_a_listing_failure_that_is_not_a_login_problem_keeps_its_wording(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    kube = FakeKube()
    kube.list_error = KubeError(500, "etcdserver: request timed out")
    _wire(monkeypatch, kube)
    with pytest.raises(LabError) as dry:
        lab.reconcile(apply=False)
    assert "oc login" not in str(dry.value) and _pass_lines(capsys) == []


def test_a_malformed_kubeconfig_is_said_on_stderr(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The real kubeconfig reader on a file that exists but does not parse: the machine is set
    up for a cluster, and this pass covers nothing until it is fixed."""
    kc = pytest.importorskip("kubernetes.config.kube_config")
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("apiVersion: v1\nkind: Config\ncontexts: 7\n")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    monkeypatch.setattr(kc, "KUBE_CONFIG_DEFAULT_LOCATION", str(kubeconfig))
    monkeypatch.delenv("LAB_OCP_NAMESPACE", raising=False)
    rep = lab.reconcile(apply=False)
    assert rep["openshift_pass"].startswith("skipped: the kubeconfig cannot be used")
    [line] = _pass_lines(capsys)
    assert line.startswith(SKIP_LINE) and line.endswith(HINT) and line.count("oc login") == 1


@pytest.mark.parametrize("error, says", [
    (ConfigException("Invalid kube-config file. Expected key current-context in kubeconfig"),
     "Expected key current-context"),
    (ConfigException("File does not exist: /home/x/.kube/ca.crt"), "ca.crt"),
], ids=["bad-context", "missing-cert"])
def test_a_kubeconfig_that_cannot_build_a_client_is_said_on_stderr(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str], error: Exception, says: str,
) -> None:
    """What ``kubernetes.config.new_client_from_config`` raises for a context that is not there
    or a certificate file that is gone: the client cannot even be built."""
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("apiVersion: v1\n")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    monkeypatch.setenv("LAB_OCP_NAMESPACE", "ns1")

    def broken(ns: str, *, in_cluster: bool, context: str | None = None) -> Any:
        raise error

    monkeypatch.setattr(kube_mod, "real_kube_ops", broken)
    rep = lab.reconcile(apply=False)
    assert rep["openshift_pass"].startswith("skipped: ") and rep["openshift_orphans"] == []
    [line] = _pass_lines(capsys)
    assert line.startswith(SKIP_LINE) and line.endswith(HINT) and says in line


@pytest.mark.parametrize("case", ["no-kubeconfig", "no-namespace", "no-extra"])
def test_a_skip_for_an_unconfigured_machine_stays_silent(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str], case: str,
) -> None:
    from lab.openshift import client as ocp_client

    kubeconfig = tmp_path / "kubeconfig"
    if case != "no-kubeconfig":
        kubeconfig.write_text("apiVersion: v1\n")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    monkeypatch.setenv("LAB_OCP_NAMESPACE", "ns1")
    errors: dict[str, Exception] = {
        "no-kubeconfig": ConfigException("Invalid kube-config file. No configuration found."),
        "no-extra": ImportError("No module named 'kubernetes'"),
    }

    def broken(ns: str, *, in_cluster: bool, context: str | None = None) -> Any:
        raise errors[case]

    monkeypatch.setattr(kube_mod, "real_kube_ops", broken)
    if case == "no-namespace":
        monkeypatch.delenv("LAB_OCP_NAMESPACE")
        monkeypatch.setattr(ocp_client, "ocp_namespace", lambda context=None: (_ for _ in ()).throw(
            LabError("no OpenShift namespace: set LAB_OCP_NAMESPACE in .env")))
    rep = lab.reconcile(apply=False)
    assert rep["openshift_pass"].startswith("skipped: ")
    assert _pass_lines(capsys) == []


def test_one_terminal_state_set_shared_with_the_store() -> None:
    """The controller, the reconcile pass and the laptop backend judge "terminal" by the job
    store's own set -- the same object, so they cannot drift apart."""
    import lab.backends.openshift as backend_mod
    import lab.openshift.reconcile as reconcile_mod
    import lab.openshift.state as state_mod
    import lab.store as store_mod

    shared = store_mod.TERMINAL_STATES
    assert shared is store_mod._TERMINAL_STATES
    assert state_mod.TERMINAL is shared
    assert reconcile_mod._TERMINAL is shared
    assert backend_mod._TERMINAL is shared
    assert {s.value for s in shared} == {"succeeded", "failed", "cancelled", "timed_out",
                                         "preempted"}


def test_one_cancel_configmap_name() -> None:
    """The cancel list the laptop writes is the one the controller reads."""
    from lab.openshift import client as ocp_client
    from lab.openshift import controller

    assert ocp_client.CANCEL_CONFIGMAP == kube_mod.CANCEL_CONFIGMAP == "lab-cancel"
    assert controller.CANCEL_CONFIGMAP is kube_mod.CANCEL_CONFIGMAP


def test_mcp_reconcile_says_openshift_orphans_hold_gpus_not_money(tmp_path: Path) -> None:
    """M10: an agent reads the tool's description. OpenShift orphans are not billed: they hold a
    shared cluster's GPUs -- other people's time -- and the description must not file them under
    "still billing"."""
    import asyncio

    from fastmcp import Client

    from lab.mcp_server import build_server

    lab = Lab(backend=LocalBackend(home=tmp_path, repo=tmp_path), repo=tmp_path, home=tmp_path)

    async def go() -> str:
        async with Client(build_server(lab)) as c:
            return next(t.description or "" for t in await c.list_tools()
                        if t.name == "reconcile")

    doc = asyncio.run(go())
    billing = doc.split("may still be billing")[0]
    assert "openshift_orphans" not in billing.rsplit(".", 1)[-1]
    assert "other people's" in doc and "not money" in doc


# ------------------------------------------------------------------ M11: leftovers


def test_a_finished_segment_job_with_no_live_pod_is_a_leftover_not_an_orphan(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M11: a finished segment Job (its pods gone, or Succeeded/Failed) awaiting its TTL holds no
    GPU. It is listed as `openshift_leftovers`, cleaned on --apply, and no reason for a dry run's
    exit 3 ("orphans found"); only a Job with a Pending/Running pod is an orphan."""
    kube = FakeKube()
    for jid in (JOB, JOB2, STRANGER):
        _job(lab, jid, JobState.succeeded)
    gone = _seg(kube, JOB, runs_dir_hash(lab.home))
    kube.set_phase(gone, "failed")
    kube.drop_pods(gone)  # finished, and its pod already removed
    done = _seg(kube, JOB2, runs_dir_hash(lab.home))
    kube.set_phase(done, "succeeded")
    live = _seg(kube, STRANGER, runs_dir_hash(lab.home))  # its pod is Pending: holds GPUs
    _wire(monkeypatch, kube)
    monkeypatch.setattr(cli_mod, "_lab", lambda backend="local": lab)

    dry = lab.reconcile(apply=False)
    assert [o["name"] for o in dry["openshift_orphans"]] == [live]
    assert sorted(x["name"] for x in dry["openshift_leftovers"]) == sorted([gone, done])
    assert kube.deleted == []

    del kube.jobs[live]
    res = runner.invoke(cli_mod.app, ["reconcile"])
    assert res.exit_code == 0, res.output  # leftovers alone: nothing to act on urgently
    assert len(json.loads(res.stdout)["openshift_leftovers"]) == 2

    res = runner.invoke(cli_mod.app, ["reconcile", "--apply"])  # no tty: listed, refused
    assert res.exit_code == 4 and kube.deleted == []
    assert sum("openshift_leftovers:" in x for x in json.loads(res.stdout)["would_destroy"]) == 2

    out = lab.reconcile(apply=True)
    assert sorted(out["openshift_destroyed"]) == sorted([gone, done])
    assert out["destroy_outcomes"] == [] and gone not in kube.jobs and done not in kube.jobs
    assert ("mark", JOB) in kube.history and ("mark", JOB2) in kube.history


def test_a_segment_job_whose_pods_cannot_be_listed_stays_an_orphan(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    kube = FakeKube()
    _job(lab, JOB, JobState.failed)
    name = _seg(kube, JOB, runs_dir_hash(lab.home))
    kube.pods_errors[name] = KubeError(503, "unavailable")
    _wire(monkeypatch, kube)
    rep = lab.reconcile(apply=False)
    assert [o["name"] for o in rep["openshift_orphans"]] == [name]
    assert rep["openshift_leftovers"] == []


@pytest.mark.parametrize("phase", ["pending", "running"])
def test_an_unfinished_segment_job_with_no_pod_yet_stays_an_orphan(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    """Task 18 #2: a Job that is still active with no pod yet (its pod create refused by a quota,
    retried) can still make a GPU pod before its deadline: an orphan, never a quiet leftover.
    Only a *finished* Job with no Pending/Running pod is a leftover."""
    kube = FakeKube()
    _job(lab, JOB, JobState.cancelled)
    name = _seg(kube, JOB, runs_dir_hash(lab.home))
    kube.set_phase(name, phase)
    kube.pods[name] = []  # no pod at all (FailedCreate)
    _wire(monkeypatch, kube)
    rep = lab.reconcile(apply=False)
    assert [o["name"] for o in rep["openshift_orphans"]] == [name]
    assert rep["openshift_leftovers"] == []
    kube.set_phase(name, "deadline_exceeded")  # finished: over its deadline
    kube.pods[name] = []
    rep = lab.reconcile(apply=False)
    assert rep["openshift_orphans"] == [] and [x["name"] for x in rep["openshift_leftovers"]] == [
        name]


# ------------------------------------------------------------------ I7: workload workers

WID = "w-20261207-141500-3fa2c1"


def _worker(kube: FakeKube, job_id: str, runs_hash: str, wid: str) -> str:
    """A workload's worker segment Job, labelled as the controller labels it."""
    name = _seg(kube, job_id, runs_hash)
    kube.jobs[name].manifest["metadata"]["labels"]["lab-workload"] = wid
    return name


@pytest.mark.parametrize("proof", ["pointer", "index"])
def test_a_worker_of_this_stores_workload_is_owned_never_destroyed_nor_unattributed(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, proof: str
) -> None:
    """I7: a worker Job's id is the controller's (no manifest here, no index entry), so it was
    reported unattributed. Its `lab-workload` label names a workload this store proves it owns
    -- the pointer `lab workload create` wrote, or the user-global index entry for the
    workload id -- so it is ours: listed as a workload worker, never destroyed (workers are
    the controller's to stop), and no alarm."""
    kube = FakeKube()
    if proof == "pointer":
        (lab.home / "workloads").mkdir()
        (lab.home / "workloads" / f"{WID}.json").write_text("{}")
    else:
        attribution.record_job(WID, project="myproj", runs_dir=lab.home)
    name = _worker(kube, STRANGER, runs_dir_hash(lab.home), WID)
    _wire(monkeypatch, kube)

    rep = lab.reconcile(apply=True)
    assert rep["openshift_unattributed"] == [] and rep["openshift_orphans"] == []
    assert rep["openshift_workload_workers"] == [
        {"name": name, "job_id": STRANGER, "workload_id": WID}]
    assert kube.deleted == [] and rep["destroy_outcomes"] == []
    res = runner.invoke(cli_mod.app, ["reconcile"])
    assert res.exit_code == 0, res.output


def test_a_worker_of_a_workload_this_store_does_not_own_stays_unproven(
    lab: Lab, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kube = FakeKube()
    elsewhere = tmp_path / "other-runs"
    elsewhere.mkdir()
    attribution.record_job(WID, project="myproj", runs_dir=elsewhere)  # someone else's clone
    names = [_worker(kube, STRANGER, runs_dir_hash(lab.home), WID),  # our hash: label only
             _worker(kube, JOB2, runs_dir_hash(lab.home), "../../etc/passwd"),  # not an id
             _worker(kube, JOB, "f" * 16, WID)]  # another runs dir
    _wire(monkeypatch, kube)

    rep = lab.reconcile(apply=True)
    assert sorted(rep["openshift_unattributed"]) == sorted(names[:2])
    assert [o["resource"] for o in rep["openshift_other_projects"]] == [names[2]]
    assert rep["openshift_workload_workers"] == [] and kube.deleted == []
