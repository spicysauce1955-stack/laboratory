"""`lab doctor` and `lab reconcile` cover the RunPod and Salad fleet providers (Task 10).

Doctor: ``runpod_key``/``salad_key``/``fleet_watcher`` run in the ``"fleet"`` registry only for
the providers a run names (``preflight("fleet", ..., providers=...)``); the default
(``("vast",)``) runs exactly the checks it ran before. Only a definitive negative blocks: a
403 on a scope probe (named), a key or setting that is missing, a Salad org or project that is
not there. A probe that cannot answer is ``skip``; a key file readable by others is ``warn``.

Reconcile: ``runpod_pass``/``salad_pass`` over each account's fleet-labelled instances, under
the Vast fleet pass's ownership proof (the run in this ``runs/`` or the index naming this
runs_dir, and not protected by a live loop). Nothing another store owns -- or that nobody can
prove -- is ever destroyed.

Nothing here touches a real service: RunPod and Salad are ``FakeRunPod``/``FakeSalad`` behind
the adapters' ``_new_session`` seam, R2 is a ``FakeS3``.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fakes.fake_runpod import FakeResponse, FakeRunPod
from fakes.fake_s3 import FakeS3
from fakes.fake_salad import ORG as SALAD_ORG
from fakes.fake_salad import PROJECT as SALAD_PROJECT
from fakes.fake_salad import FakeResponse as SaladResponse
from fakes.fake_salad import FakeSalad
from fakes.fake_vast import FakeVast
from test_fleet_backend import FOREIGN, OTHER_RUN, PROJECT, RUN, _fake_clouds, _fleet_run, _use_vast
from typer.testing import CliRunner

import lab.cli as cli_mod
import lab.core as core_mod
from lab import doctor as D
from lab.backends.local import LocalBackend
from lab.core import Lab, LabError
from lab.fleet.coord import WATCHER_HEARTBEAT_KEY
from lab.fleet.providers import runpod as runpod_mod
from lab.fleet.providers import salad as salad_mod
from lab.fleet.vast import fleet_label
from lab.models import JobState, ResourceRequest
from lab.storage import R2Store

KEY = "rpa_TESTKEY0123456789abcdefghijklmnopqrstuv"
SALAD_KEY = "salad_TESTKEY0123456789abcdefghijklmnop"
BUCKET = "bkt"


# ------------------------------------------------------------------------------------ helpers


def _runpod(monkeypatch: pytest.MonkeyPatch, fake: FakeRunPod | None = None) -> FakeRunPod:
    """RunPod's session seam answers with ``fake`` (a ``FakeRunPod``)."""
    fake = fake if fake is not None else FakeRunPod()
    monkeypatch.setattr(runpod_mod, "_new_session", lambda: fake)
    return fake


def _salad(monkeypatch: pytest.MonkeyPatch, fake: FakeSalad | None = None) -> FakeSalad:
    fake = fake if fake is not None else FakeSalad()
    monkeypatch.setattr(salad_mod, "_new_session", lambda: fake)
    return fake


def _salad_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SALAD_API_KEY", SALAD_KEY)
    monkeypatch.setenv("SALAD_ORG", SALAD_ORG)
    monkeypatch.setenv("SALAD_PROJECT", SALAD_PROJECT)


def _balance_ok(fake: FakeRunPod) -> None:
    """``GET /v2/billing/balance`` (the fake routes it as ``other``) answers 200."""
    fake.script.setdefault("other", []).append(FakeResponse(200, {"balance": 25.0}))


def _checks(providers: list[str], *, quick: bool = True) -> dict[str, D.CheckResult]:
    return {r.name: r for r in D.run_checks("fleet", ResourceRequest(), quick=quick,
                                            providers=providers)}


def _heartbeat(age_s: float, **kw: Any) -> dict[str, Any]:
    hb: dict[str, Any] = {
        "at": (datetime.now(timezone.utc) - timedelta(seconds=age_s)).isoformat(),
        "lab_version": "0.15.1", "bucket": BUCKET, "providers": ["vast", "runpod", "salad"],
        "salad_org": SALAD_ORG, "salad_project": SALAD_PROJECT,
        "watcher_id": "lab-fleet-watcher-1",
    }
    hb.update(kw)
    return hb


def _bucket(monkeypatch: pytest.MonkeyPatch, hb: dict[str, Any] | None) -> R2Store:
    """The doctor's R2 seam reads a fake bucket holding ``hb`` (none: no heartbeat object)."""
    r2 = R2Store("https://r2.fake.test", BUCKET, client=FakeS3())
    if hb is not None:
        r2.put_text(WATCHER_HEARTBEAT_KEY, json.dumps(hb))
    monkeypatch.setattr(D, "_watcher_r2", lambda: r2)
    return r2


# ------------------------------------------------------------------------- doctor: selection


def test_preflight_fleet_default_providers_runs_todays_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default (``providers=("vast",)``) runs exactly the checks it ran before Task 10, in
    the same order -- and nothing of RunPod, Salad or the watcher, even with their keys set."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    _salad_env(monkeypatch)
    monkeypatch.setattr("lab.backends.skypilot.vast_balance", lambda: 12.5)
    rp, sl = _runpod(monkeypatch), _salad(monkeypatch)
    monkeypatch.setattr(D, "_watcher_r2", lambda: pytest.fail("the watcher check ran"))

    quick = [r.name for r in D.run_checks("fleet", ResourceRequest(), quick=True)]
    assert quick == ["fleet_extra", "vast_key", "r2"]
    full = [r.name for r in D.run_checks("fleet", ResourceRequest())]
    assert full == ["fleet_extra", "vast_key", "r2", "balance"]
    assert [r.name for r in D.run_checks("fleet", ResourceRequest(), providers=["vast"])] == full
    # preflight's default is Vast too: the same blocking findings as before (no key, no R2).
    blocking = D.preflight("fleet", ResourceRequest())
    assert sorted(r.name for r in blocking) == ["r2", "vast_key"]
    assert rp.calls == [] and sl.calls == []


def test_fleet_checks_follow_the_requested_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    _bucket(monkeypatch, _heartbeat(30))
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    _balance_ok(_runpod(monkeypatch))
    _salad_env(monkeypatch)
    _salad(monkeypatch)
    assert list(_checks(["runpod"])) == ["fleet_extra", "runpod_key", "r2", "fleet_watcher"]
    assert list(_checks(["salad"])) == ["fleet_extra", "salad_key", "r2", "fleet_watcher"]
    assert list(_checks(["vast", "runpod", "salad"])) == [
        "fleet_extra", "vast_key", "runpod_key", "salad_key", "r2", "fleet_watcher"]
    for name in ("runpod_key", "salad_key", "fleet_watcher"):
        assert name in D.QUICK_CHECKS and name in D._NEVER_CACHE


# ---------------------------------------------------------------------------- doctor: RunPod


def test_runpod_key_missing_scope_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review Focus 5: a key short of a scope is refused before anything is rented, the scope
    named. Every probe is a read-only GET, and the key is never in the finding."""
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    fake = _runpod(monkeypatch)
    fake.script["catalog"] = [403]
    _balance_ok(fake)

    blocking = {r.name: r for r in D.preflight("fleet", ResourceRequest(), providers=["runpod"])}
    finding = blocking["runpod_key"]
    assert finding.status == "fail"
    assert "catalog:read" in finding.detail and "catalog:read" in (finding.fix or "")
    assert "pods:read" not in finding.detail.split("lacks", 1)[-1]
    assert KEY not in finding.model_dump_json()
    assert [(c["method"], c["path"]) for c in fake.calls] == [
        ("GET", "/v2/pods"), ("GET", "/v2/catalog/gpus"), ("GET", "/v2/billing/balance")]
    assert fake.calls[0]["params"] == {"limit": 1}
    assert fake.calls[1]["params"] == {"product": "POD", "include": "AVAILABILITY"}
    assert all(c["timeout"] is not None and c["timeout"] <= 10 for c in fake.calls)
    assert all(c["headers"]["Authorization"] == f"Bearer {KEY}" for c in fake.calls)


def test_runpod_key_every_scope_present_is_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    _balance_ok(_runpod(monkeypatch))
    finding = _checks(["runpod"])["runpod_key"]
    assert finding.status == "ok", finding
    for scope in ("pods:read", "catalog:read", "billing:read"):
        assert scope in finding.detail
    assert KEY not in finding.detail


def test_runpod_key_rejected_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    fake = _runpod(monkeypatch)
    fake.script["list"] = [401]
    _balance_ok(fake)
    finding = _checks(["runpod"])["runpod_key"]
    assert finding.status == "fail" and "401" in finding.detail


def test_runpod_key_missing_or_unreadable_file_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 5: no key at all, or a ``_FILE`` that names nothing, is a definitive
    negative -- and nothing is sent."""
    fake = _runpod(monkeypatch)
    finding = _checks(["runpod"])["runpod_key"]
    assert finding.status == "fail"
    assert "RUNPOD_API_KEY" in finding.detail

    monkeypatch.setenv("RUNPOD_API_KEY_FILE", str(tmp_path / "nowhere.key"))
    finding = _checks(["runpod"])["runpod_key"]
    assert finding.status == "fail"
    assert "RUNPOD_API_KEY_FILE" in finding.detail and "nowhere.key" in finding.detail
    assert fake.calls == []


def test_runpod_key_file_mode_warns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A key file readable by group or others is a warning (spec 7.3), never a block; a 600
    file is fine. The key is read (it is what the probes send), never printed."""
    path = tmp_path / "runpod.key"
    path.write_text(KEY + "\n")
    path.chmod(0o644)
    monkeypatch.setenv("RUNPOD_API_KEY_FILE", str(path))
    fake = _runpod(monkeypatch)
    _balance_ok(fake)

    finding = _checks(["runpod"])["runpod_key"]
    assert finding.status == "warn", finding
    assert str(path) in finding.detail and "chmod 600" in (finding.fix or "")
    assert KEY not in finding.model_dump_json()
    assert fake.calls and fake.calls[0]["headers"]["Authorization"] == f"Bearer {KEY}"
    _balance_ok(fake)
    assert not any(r.name == "runpod_key"
                   for r in D.preflight("fleet", ResourceRequest(), providers=["runpod"]))

    path.chmod(0o600)
    _balance_ok(fake)
    assert _checks(["runpod"])["runpod_key"].status == "ok"


def test_runpod_probe_unreadable_is_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe that cannot answer -- a 5xx, a timeout, a rate limit -- is ``skip``: it never
    blocks a launch."""
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    fake = _runpod(monkeypatch)
    fake.script["list"] = [503]
    fake.script["catalog"] = [TimeoutError("read timed out")]
    fake.script["other"] = [429]
    finding = _checks(["runpod"])["runpod_key"]
    assert finding.status == "skip", finding
    assert not any(r.name == "runpod_key"
                   for r in D.preflight("fleet", ResourceRequest(), providers=["runpod"]))


# ----------------------------------------------------------------------------- doctor: Salad


def test_salad_key_ok_reads_the_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    _salad_env(monkeypatch)
    fake = _salad(monkeypatch, FakeSalad(quota=7))
    finding = _checks(["salad"])["salad_key"]
    assert finding.status == "ok", finding
    assert "7" in finding.detail
    assert SALAD_KEY not in finding.model_dump_json()
    paths = [(c["method"], c["path"]) for c in fake.calls]
    assert paths == [
        ("GET", f"/api/public/organizations/{SALAD_ORG}/quotas"),
        ("GET", f"/api/public/organizations/{SALAD_ORG}/projects/{SALAD_PROJECT}/containers"),
    ]
    assert all(c["timeout"] is not None and c["timeout"] <= 10 for c in fake.calls)


def test_salad_quota_unreadable_is_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    _salad_env(monkeypatch)
    fake = _salad(monkeypatch)
    fake.script["quotas"] = [500]
    assert _checks(["salad"])["salad_key"].status == "skip"

    fake.script["quotas"] = [SaladResponse(200, {"container_groups_quotas": {}})]
    finding = _checks(["salad"])["salad_key"]
    assert finding.status == "skip", finding
    assert not any(r.name == "salad_key"
                   for r in D.preflight("fleet", ResourceRequest(), providers=["salad"]))


def test_salad_key_without_org_fails_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SALAD_API_KEY", SALAD_KEY)
    monkeypatch.setenv("SALAD_PROJECT", SALAD_PROJECT)
    fake = _salad(monkeypatch)
    finding = _checks(["salad"])["salad_key"]
    assert finding.status == "fail"
    assert "SALAD_ORG" in finding.detail and "SALAD_PROJECT" not in finding.detail
    assert fake.calls == []


def test_salad_forbidden_or_missing_project_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    _salad_env(monkeypatch)
    fake = _salad(monkeypatch)
    fake.script["quotas"] = [403]
    finding = _checks(["salad"])["salad_key"]
    assert finding.status == "fail" and "403" in finding.detail

    monkeypatch.setenv("SALAD_PROJECT", "no-such-project")
    finding = _checks(["salad"])["salad_key"]
    assert finding.status == "fail"
    assert "SALAD_PROJECT" in finding.detail and "no-such-project" in finding.detail


# --------------------------------------------------------------------------- doctor: watcher


def test_watcher_stale_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale heartbeat blocks a run with Salad in it (the gate would refuse every Salad offer)
    and is a warning for a RunPod-only run (the watcher is its backstop, not a requirement)."""
    _salad_env(monkeypatch)
    _bucket(monkeypatch, _heartbeat(600))
    finding = D.check_fleet_watcher(ResourceRequest(), {"providers": ("salad",)})
    assert finding.status == "fail", finding
    assert "600" in finding.detail or "s old" in finding.detail
    finding = D.check_fleet_watcher(ResourceRequest(), {"providers": ("runpod",)})
    assert finding.status == "warn", finding

    _bucket(monkeypatch, _heartbeat(20))
    for providers in (("salad",), ("runpod",), ("runpod", "salad")):
        finding = D.check_fleet_watcher(ResourceRequest(), {"providers": providers})
        assert finding.status == "ok", (providers, finding)
        assert "lab-fleet-watcher-1" in finding.detail


def test_watcher_missing_or_not_covering(monkeypatch: pytest.MonkeyPatch) -> None:
    _salad_env(monkeypatch)
    _bucket(monkeypatch, None)
    assert D.check_fleet_watcher(ResourceRequest(), {"providers": ("salad",)}).status == "fail"
    assert D.check_fleet_watcher(ResourceRequest(), {"providers": ("runpod",)}).status == "warn"

    # Fresh, but watching another Salad project: Salad is not covered; RunPod is.
    _bucket(monkeypatch, _heartbeat(20, salad_project="someone-else"))
    finding = D.check_fleet_watcher(ResourceRequest(), {"providers": ("salad",)})
    assert finding.status == "fail" and "someone-else" in finding.detail
    assert D.check_fleet_watcher(ResourceRequest(), {"providers": ("runpod",)}).status == "ok"

    # Fresh, but not watching RunPod: only a warning, even beside a covered Salad.
    _bucket(monkeypatch, _heartbeat(20, providers=["vast", "salad"]))
    finding = D.check_fleet_watcher(ResourceRequest(), {"providers": ("runpod", "salad")})
    assert finding.status == "warn" and "RunPod" in finding.detail

    # Final review, Important 2: holding the keys is not covering. A watcher whose last pass
    # could not list a provider (``configured`` but not ``providers``) is said so, and covers
    # neither Salad (fail) nor RunPod (warn).
    _bucket(monkeypatch, _heartbeat(20, providers=["vast"],
                                    configured=["vast", "runpod", "salad"]))
    finding = D.check_fleet_watcher(ResourceRequest(), {"providers": ("runpod", "salad")})
    assert finding.status == "fail"
    assert "could not list Salad" in finding.detail and "could not list RunPod" in finding.detail


def test_watcher_unreadable_is_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    _salad_env(monkeypatch)
    monkeypatch.setattr(D, "_watcher_r2", lambda: None)  # no R2 configured: the r2 check says so
    assert D.check_fleet_watcher(ResourceRequest(), {"providers": ("salad",)}).status == "skip"

    class Broken:
        bucket = BUCKET

        def get_text(self, key: str) -> str | None:
            raise TimeoutError("R2 get_text did not answer within 10s")

    monkeypatch.setattr(D, "_watcher_r2", lambda: Broken())
    assert D.check_fleet_watcher(ResourceRequest(), {"providers": ("salad",)}).status == "skip"


# ------------------------------------------------------------------------------- reconcile


def _lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, alive: bool | None,
         status: JobState = JobState.running) -> Lab:
    """A Lab over a repo named PROJECT; with ``alive`` not None, the fleet run RUN in its
    ``runs/`` (its loop alive or dead). Vast, sky, DO and GCP are empty or not set up."""
    repo = tmp_path / PROJECT
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(core_mod, "local_project", lambda: PROJECT)
    home = repo / "runs"
    if alive is not None:
        _fleet_run(home, alive=alive, status=status)
    vast = FakeVast(instances=[])
    _fake_clouds(monkeypatch, vast)
    _use_vast(monkeypatch, vast)
    return Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home)


OURS = fleet_label(RUN, 1, project=PROJECT)
SIBLING = fleet_label(OTHER_RUN, 1, project=PROJECT)  # our project's name, unprovable store


def _runpod_account(monkeypatch: pytest.MonkeyPatch) -> FakeRunPod:
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    fake = _runpod(monkeypatch)
    fake.add_pod("ours00000001", OURS)
    fake.add_pod("ours00000002", fleet_label(RUN, 2, project=PROJECT), status="EXITED")
    fake.add_pod("sib000000001", SIBLING)
    fake.add_pod("for000000001", FOREIGN)
    fake.add_pod("note00000001", "my-notebook")  # not fleet-shaped: never even listed
    return fake


def _deleted(fake: FakeRunPod) -> list[str]:
    return [c["path"].rsplit("/", 1)[1] for c in fake.calls_to("delete")]


def test_reconcile_runpod_orphan_destroyed_only_when_owned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = _lab(tmp_path, monkeypatch, alive=True)
    fake = _runpod_account(monkeypatch)

    live = lab.reconcile(apply=False)
    assert live["runpod_pass"] == "ran"
    assert live["runpod_orphans"] == [] and live["runpod_destroyed"] == []
    assert any(o["pass"] == "runpod_orphans" and FOREIGN in o["resource"]
               for o in live["other_projects"])
    assert SIBLING in live["unattributed"]

    # The loop dies: the run's pods are provably this store's orphans (the run is in runs/).
    store = lab.store
    rt = store.read_runtime(RUN)
    store.write_runtime(RUN, runner_start_time=rt["runner_start_time"] + 1)
    dead = lab.reconcile(apply=False)
    assert {o["label"] for o in dead["runpod_orphans"]} == {
        OURS, fleet_label(RUN, 2, project=PROJECT)}
    assert {o["id"] for o in dead["runpod_orphans"]} == {
        "runpod:ours00000001", "runpod:ours00000002"}
    assert _deleted(fake) == [], "a dry run destroyed something"

    applied = lab.reconcile(apply=True)
    assert sorted(applied["runpod_destroyed"]) == ["runpod:ours00000001", "runpod:ours00000002"]
    assert sorted(_deleted(fake)) == ["ours00000001", "ours00000002"]
    assert sorted(fake.pods) == ["for000000001", "note00000001", "sib000000001"]
    assert applied["destroy_outcomes"] == []


def test_reconcile_runpod_orphan_of_non_terminal_job_not_destroyed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run whose loop is alive protects its pods, even under ``--apply --yes``."""
    lab = _lab(tmp_path, monkeypatch, alive=True)
    fake = _runpod_account(monkeypatch)
    report = lab.reconcile(apply=True)
    assert report["runpod_orphans"] == [] and report["runpod_destroyed"] == []
    assert _deleted(fake) == []
    assert lab.store.read_manifest(RUN).status is JobState.running


def test_reconcile_runpod_orphan_of_a_terminal_run_is_destroyed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = _lab(tmp_path, monkeypatch, alive=False, status=JobState.succeeded)
    fake = _runpod_account(monkeypatch)
    report = lab.reconcile(apply=True)
    assert sorted(report["runpod_destroyed"]) == ["runpod:ours00000001", "runpod:ours00000002"]
    assert "sib000000001" in fake.pods and "for000000001" in fake.pods


def test_reconcile_runpod_unconfirmed_destroys_are_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A destroy RunPod refused (``failed``) or did not answer (``unknown``) is never read as
    done: it goes into ``destroy_outcomes``, which the CLI's exit 5 reads."""
    lab = _lab(tmp_path, monkeypatch, alive=False, status=JobState.failed)
    fake = _runpod_account(monkeypatch)
    fake.script["delete"] = [500, 403]
    report = lab.reconcile(apply=True)
    assert report["runpod_destroyed"] == []
    outcomes = {o["resource"]: o["outcome"] for o in report["destroy_outcomes"]}
    assert sorted(outcomes.values()) == ["failed", "unknown"]
    assert set(outcomes) == {"runpod:ours00000001", "runpod:ours00000002"}
    assert all(o["pass"] == "runpod_orphans" for o in report["destroy_outcomes"])


def test_reconcile_salad_other_project_never_destroyed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = _lab(tmp_path, monkeypatch, alive=False, status=JobState.succeeded)
    _salad_env(monkeypatch)
    fake = _salad(monkeypatch)
    fake.add_group(OURS)
    fake.add_group(FOREIGN)
    fake.add_group(SIBLING)
    fake.add_group("some-other-group")

    dry = lab.reconcile(apply=False)
    assert dry["salad_pass"] == "ran"
    assert [o["id"] for o in dry["salad_orphans"]] == [f"salad:{OURS}"]
    assert any(o["pass"] == "salad_orphans" and FOREIGN in o["resource"]
               for o in dry["other_projects"])
    assert SIBLING in dry["unattributed"]
    assert fake.calls_to("delete") == [] and fake.calls_to("stop") == []

    applied = lab.reconcile(apply=True)
    assert applied["salad_destroyed"] == [f"salad:{OURS}"]
    assert sorted(fake.groups) == sorted([FOREIGN, SIBLING, "some-other-group"])
    assert applied["destroy_outcomes"] == []


def test_reconcile_fleet_passes_skipped_without_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No key (or, for Salad, no org/project): the pass is skipped with the reason -- never an
    error, and no client is built (conftest would refuse one)."""
    lab = _lab(tmp_path, monkeypatch, alive=None)
    report = lab.reconcile(apply=False)
    assert report["runpod_pass"].startswith("skipped (") and "RUNPOD_API_KEY" in report[
        "runpod_pass"]
    assert report["salad_pass"].startswith("skipped (") and "SALAD_API_KEY" in report[
        "salad_pass"]
    for k in ("runpod_orphans", "salad_orphans", "runpod_destroyed", "salad_destroyed"):
        assert report[k] == []

    monkeypatch.setenv("SALAD_API_KEY", SALAD_KEY)
    monkeypatch.setenv("SALAD_ORG", SALAD_ORG)
    report = lab.reconcile(apply=True)
    assert report["salad_pass"].startswith("skipped (") and "SALAD_PROJECT" in report["salad_pass"]
    assert SALAD_KEY not in json.dumps(report)
    assert report["destroy_outcomes"] == [] and report["pass_errors"] == {}


def test_reconcile_salad_client_is_the_bounded_builder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reconcile's Salad pass builds its client through the read path's bounded builder
    (``lab.backends.fleet._salad_fleet``) on ``SALAD_ORG``/``SALAD_PROJECT``, as its RunPod
    pass uses ``_runpod_fleet`` -- not a client of its own."""
    import lab.backends.fleet as fleet_backend

    _salad_env(monkeypatch)
    seen: list[dict[str, Any]] = []
    sentinel = object()
    real = fleet_backend._salad_fleet

    def build(**kw: Any) -> Any:
        seen.append(kw)
        return sentinel

    monkeypatch.setattr(fleet_backend, "_salad_fleet", build)
    client, why, configured = core_mod._fleet_reconcile_client("salad")
    assert client is sentinel and why == "" and configured
    assert seen == [{"org": None, "project": None}]

    # the real builder, on a fake session: the same bounds the destroy round's client has
    monkeypatch.setattr(fleet_backend, "_salad_fleet", real)
    _salad(monkeypatch)
    client, why, _ = core_mod._fleet_reconcile_client("salad")
    assert why == "" and isinstance(client, salad_mod.SaladProvider)
    assert (client.org, client.project) == (SALAD_ORG, SALAD_PROJECT)
    assert client._timeout == fleet_backend._SALAD_CALL_TIMEOUT_S
    assert client._spacing is fleet_backend._read_path_spacing("salad")


def test_reconcile_runpod_listing_error_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A listing that is not whole is a blind pass, like every other: a dry run raises (a report
    that read clean while blind would be a lie); under ``--apply`` the pass reads
    ``unreadable``, nothing is destroyed from it, and it is a cleanup this run cannot vouch for
    (exit 5)."""
    lab = _lab(tmp_path, monkeypatch, alive=False, status=JobState.succeeded)
    fake = _runpod_account(monkeypatch)
    fake.script["list"] = [503]
    with pytest.raises(LabError, match="RunPod") as raised:
        lab.reconcile(apply=False)
    assert KEY not in str(raised.value)
    assert "runpod" in capsys.readouterr().err.lower()
    assert _deleted(fake) == []

    fake.script["list"] = [503]
    applied = lab.reconcile(apply=True)
    assert applied["runpod_pass"].startswith("unreadable (")
    assert applied["runpod_destroyed"] == [] and _deleted(fake) == []
    assert "runpod_orphans" in applied["pass_errors"]
    assert [o["outcome"] for o in applied["destroy_outcomes"]
            if o["pass"] == "runpod_orphans"] == ["unknown"]
    assert KEY not in json.dumps(applied)


# ----------------------------------------------------------------------------------- the CLI


def _cli_dry_run(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> Any:
    """``lab reconcile`` (a dry run) at the CLI, over ``lab``."""
    monkeypatch.setattr(cli_mod, "_lab", lambda backend="local": lab)
    return CliRunner().invoke(cli_mod.app, ["reconcile"])


def test_cli_blind_runpod_dry_run_exits_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing else found, only an unreadable RunPod listing: exit 2, never the 0 that scripts
    read as "nothing to do" -- a RunPod outage must not hide billing pods."""
    lab = _lab(tmp_path, monkeypatch, alive=None)
    _runpod_account(monkeypatch).script["list"] = [503]
    result = _cli_dry_run(lab, monkeypatch)
    assert result.exit_code == 2, result.output
    assert "RunPod" in result.output and KEY not in result.output


def test_cli_blind_salad_dry_run_exits_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab = _lab(tmp_path, monkeypatch, alive=None)
    _salad_env(monkeypatch)
    fake = _salad(monkeypatch)
    fake.add_group(OURS)
    fake.script["list"] = [503]
    result = _cli_dry_run(lab, monkeypatch)
    assert result.exit_code == 2, result.output
    assert "Salad" in result.output and SALAD_KEY not in result.output
    assert fake.calls_to("delete") == [] and fake.calls_to("stop") == []


def test_cli_skipped_fleet_passes_are_not_blind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No key set up is a skipped pass, not a blind one: with nothing found the dry run exits 0."""
    lab = _lab(tmp_path, monkeypatch, alive=None)
    result = _cli_dry_run(lab, monkeypatch)
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["runpod_pass"].startswith("skipped (")
    assert report["salad_pass"].startswith("skipped (")


def test_cli_reconcile_treats_runpod_and_salad_orphans_as_orphans(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dry run with RunPod/Salad orphans exits 3; ``--apply`` previews them and the approval
    names exactly them."""
    pod = {"id": "runpod:ours00000001", "label": OURS, "status": "RUNNING", "bills": True}
    group = {"id": f"salad:{OURS}", "label": OURS, "status": "running", "bills": True}

    class FakeLab:
        only: set[str] | None = None

        def reconcile(self, apply: bool = False, only: set[str] | None = None) -> dict[str, Any]:
            FakeLab.only = only
            return {"runpod_orphans": [pod], "salad_orphans": [group], "applied": apply}

    monkeypatch.setattr(cli_mod, "_lab", lambda backend="local": FakeLab())
    monkeypatch.setattr(cli_mod, "_stdin_is_a_tty", lambda: True)
    runner = CliRunner()
    assert runner.invoke(cli_mod.app, ["reconcile"]).exit_code == 3
    result = runner.invoke(cli_mod.app, ["reconcile", "--apply"], input="y\n")
    assert "runpod:ours00000001" in result.output
    assert FakeLab.only == {"runpod_orphans:runpod:ours00000001", f"salad_orphans:salad:{OURS}"}
