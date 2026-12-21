"""`lab sweep --embarrassingly-parallel`: the Lab fleet path, its validation, the budget
confirmation (exit 4 with no tty and no --yes), CLI/MCP parity, and the fleet preflight.

Nothing here rents anything: the loop spawn is monkeypatched, R2 is a FakeS3, and the preflight
reads only the *presence* of the Vast key (a dummy env value here)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from core_fixtures import local_lab, make_repo
from fakes.fake_s3 import FakeS3
from fastmcp import Client
from typer.testing import CliRunner

import lab.backends.fleet as fleet_backend
import lab.core as core_mod
from lab import doctor
from lab.backends.local import LocalBackend
from lab.cli import app
from lab.core import Lab, LabError
from lab.fleet.coord import FleetStore
from lab.fleet.model import DIGEST_DEFAULTS, FleetMode, FleetSpec
from lab.mcp_server import build_server
from lab.models import JobState, ResourceRequest
from lab.storage import R2Store

FLEET_PARAMS = {
    "embarrassingly_parallel": False,
    "optimize": False,
    "budget": None,
    "machines": None,
    "max_machines": 20,
    "work_key": None,
    "cycles_metric": None,
    "image": None,
    "uv_project": ".",
    "verifier": None,
    "referee": None,
    "live_poll_s": None,
    "yes": False,
    "providers": "vast",
    "salad_priority": "batch",
    "vast_interruptible": False, "vast_unverified": False,
}


@pytest.fixture
def fleet_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A committed repo (cwd), fake R2, a dummy Vast key (presence only) and a recording spawn."""
    repo = make_repo(tmp_path, {"x.py": "print('hi')\n"})
    monkeypatch.chdir(repo)
    monkeypatch.setenv("VAST_API_KEY", "dummy-not-a-key")
    monkeypatch.setenv("LAB_R2_ENDPOINT", "https://r2.fake.test")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "dummy")
    fake = FakeS3()
    store = R2Store("https://r2.fake.test", "bkt", client=fake)
    monkeypatch.setattr(fleet_backend, "_r2_store", lambda: store)
    spawned: list[list[str]] = []

    def spawn(argv: list[str], **_: Any) -> int:
        spawned.append(argv)
        return os.getpid()

    monkeypatch.setattr(fleet_backend, "_spawn_loop", spawn)
    return {"repo": repo, "fake": fake, "store": store, "spawned": spawned}


def _runs(repo: Path) -> list[str]:
    runs = repo / "runs"
    return sorted(p.name for p in runs.iterdir()) if runs.exists() else []


# ------------------------------------------------------------------------------------ Lab.sweep


def test_sweep_fleet_path_submits_one_run(fleet_env: dict[str, Any]) -> None:
    repo = fleet_env["repo"]
    lab = local_lab(repo)
    run_id, job_ids = lab.sweep(
        "python x.py",
        {"alpha": ["0.1", "0.2"], "n": ["10", "30"]},
        seeds="0-2",
        resources=ResourceRequest(accelerators="RTX_4090:1", timeout="20m"),
        embarrassingly_parallel=True,
        budget_usd=5.0,
        machines=2,
        work_key="n",
        yes=True,
    )
    assert job_ids == [run_id]
    m = lab.manifest(run_id)
    assert m.backend.provisioner == "fleet"
    assert m.sweep_id == run_id  # `lab wait --sweep <run_id>` / `sweep-status` find it
    assert m.fleet is not None and m.fleet.loop_pid == os.getpid()
    assert m.status is JobState.queued  # the loop marks it running
    assert fleet_env["spawned"] == [[sys.executable, "-m", "lab.fleet.loop", run_id]]

    spec = FleetSpec.model_validate_json((repo / "runs" / run_id / "fleet_spec.json").read_text())
    assert spec.run_id == run_id and spec.project == repo.name
    assert spec.mode is FleetMode.fixed
    assert spec.accelerators == ["RTX_4090"] and spec.machines == 2
    assert spec.budget_usd == 5.0 and spec.task_timeout_s == 1200
    assert spec.image == "vastai/base-image:cuda-12.8.1-auto"
    assert len(spec.tasks) == 2 * 2 * 3  # grid x seeds
    assert len({t.task_id for t in spec.tasks}) == len(spec.tasks)
    by_n = {t.cycles for t in spec.tasks if "n=30" in t.overrides}
    assert by_n == {30.0}
    assert sorted({t.seed for t in spec.tasks}) == [0, 1, 2]
    assert all(sorted(o.split("=")[0] for o in t.overrides) == ["alpha", "n"] for t in spec.tasks)

    fs = FleetStore(fleet_env["store"], run_id)
    assert {fs.bundle_key(), fs.worker_key(), fs.spec_key()} <= set(fleet_env["fake"].blobs)


def test_sweep_fleet_cycles_default_to_one(fleet_env: dict[str, Any]) -> None:
    lab = local_lab(fleet_env["repo"])
    run_id, _ = lab.sweep(
        "python x.py", {}, seeds="0-3", resources=ResourceRequest(accelerators="RTX_4090"),
        embarrassingly_parallel=True, optimize=True, budget_usd=2.0, yes=True,
    )
    spec = FleetSpec.model_validate_json(
        (fleet_env["repo"] / "runs" / run_id / "fleet_spec.json").read_text()
    )
    assert spec.mode is FleetMode.optimize
    assert [t.cycles for t in spec.tasks] == [1.0] * 4


_OK: dict[str, Any] = {
    "embarrassingly_parallel": True,
    "budget_usd": 5.0,
    "machines": 2,
}


@pytest.mark.parametrize(
    ("kwargs", "resources", "match"),
    [
        ({"embarrassingly_parallel": True, "machines": 2}, {"accelerators": "RTX_4090"},
         "requires --budget"),
        ({"optimize": True}, {}, "--optimize requires --embarrassingly-parallel"),
        ({"budget_usd": 5.0}, {}, "--embarrassingly-parallel"),
        ({"machines": 3}, {}, "--embarrassingly-parallel"),
        (_OK, {}, "--accelerators"),
        (_OK, {"accelerators": "RTX_4090,RTX_3090"}, "one GPU model"),
        (_OK, {"accelerators": "RTX_4090:2"}, "one GPU"),
        ({**_OK, "machines": None}, {"accelerators": "RTX_4090"}, "--machines"),
        (_OK, {"accelerators": "RTX_4090", "cloud": "do"}, "--cloud"),
        (_OK, {"accelerators": "RTX_4090", "max_hourly_usd": 0.5}, "--price-cap"),
        ({**_OK, "budget_usd": -1.0}, {"accelerators": "RTX_4090"}, "positive"),
        ({**_OK, "work_key": "nope"}, {"accelerators": "RTX_4090"}, "--work-key"),
        ({**_OK, "shard_size": 2}, {"accelerators": "RTX_4090"}, "--shard-size"),
        ({**_OK, "verifier": "missing.py:check"}, {"accelerators": "RTX_4090"}, "--verifier"),
    ],
)
def test_sweep_fleet_validation_errors(
    fleet_env: dict[str, Any], kwargs: dict[str, Any], resources: dict[str, Any], match: str
) -> None:
    lab = local_lab(fleet_env["repo"])
    with pytest.raises(LabError, match=match):
        lab.sweep(
            "python x.py", {"n": ["1", "2"]}, seeds="0-1",
            resources=ResourceRequest(**resources), yes=True, **kwargs,
        )
    assert _runs(fleet_env["repo"]) == [], "a refused fleet sweep left a run dir behind"
    assert fleet_env["spawned"] == []


def test_a_plain_sweep_is_unchanged(fleet_env: dict[str, Any], monkeypatch) -> None:
    """No fleet flag: the regular path, untouched (no preflight, no fleet backend)."""
    monkeypatch.setattr(
        core_mod.Lab, "_sweep_fleet", lambda *a, **k: pytest.fail("fleet path taken")
    )
    lab = local_lab(fleet_env["repo"])
    sweep_id, job_ids = lab.sweep("true", {"n": ["1", "2"]})
    assert sweep_id.startswith("sweep-") and len(job_ids) == 2
    assert all(lab.manifest(j).backend.provisioner == "local" for j in job_ids)


def test_fleet_preflight_refuses_before_any_run(fleet_env: dict[str, Any], monkeypatch) -> None:
    monkeypatch.delenv("LAB_R2_ENDPOINT")
    lab = local_lab(fleet_env["repo"])
    with pytest.raises(LabError, match="preflight"):
        lab.sweep(
            "python x.py", {}, seeds="0-1", resources=ResourceRequest(accelerators="RTX_4090"),
            embarrassingly_parallel=True, budget_usd=5.0, machines=1, yes=True,
        )
    assert _runs(fleet_env["repo"]) == []


# ------------------------------------------------------------------------------------ CLI


_CLI = [
    "sweep", "-c", "python x.py", "--seeds", "0-1", "--embarrassingly-parallel",
    "--budget", "5", "--accelerators", "RTX_4090", "--machines", "2",
]


def test_budget_confirmation_refuses_without_tty_or_yes(fleet_env: dict[str, Any]) -> None:
    result = CliRunner().invoke(app, _CLI)  # CliRunner's stdin is not a tty
    assert result.exit_code == 4, result.output
    assert "$5.00" in result.output  # the budget was shown (stderr) before refusing
    assert "--yes" in result.output
    assert _runs(fleet_env["repo"]) == []
    assert fleet_env["spawned"] == []


def test_budget_confirmation_with_yes_launches(fleet_env: dict[str, Any]) -> None:
    result = CliRunner().invoke(app, [*_CLI, "--yes"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout[result.stdout.index("{"):])
    assert payload["count"] == 1 and payload["job_ids"] == [payload["sweep_id"]]
    assert len(fleet_env["spawned"]) == 1


def test_cli_refuses_a_fleet_flag_without_embarrassingly_parallel(
    fleet_env: dict[str, Any],
) -> None:
    result = CliRunner().invoke(app, ["sweep", "-c", "true", "--seeds", "0-1", "--budget", "5"])
    assert result.exit_code == 1, result.output
    assert "--embarrassingly-parallel" in result.output
    assert _runs(fleet_env["repo"]) == []


# ------------------------------------------------------------------------------------ MCP


def _sweep_schema() -> dict[str, Any]:
    lab = Lab(backend=LocalBackend(home=Path("/nonexistent"), repo=Path(".")), repo=Path("."),
              home=Path("/nonexistent"))

    async def go() -> dict[str, Any]:
        async with Client(build_server(lab)) as c:
            return next(t.inputSchema for t in await c.list_tools() if t.name == "sweep")

    return asyncio.run(go())


def test_mcp_sweep_has_fleet_params() -> None:
    props = _sweep_schema()["properties"]
    for name, default in FLEET_PARAMS.items():
        assert name in props, f"MCP sweep lacks {name}"
        assert props[name].get("default") == default, name


def test_mcp_sweep_without_yes_is_refused(fleet_env: dict[str, Any]) -> None:
    repo = fleet_env["repo"]
    home = repo / "runs"
    server = build_server(Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home))

    async def go() -> None:
        async with Client(server) as c:
            await c.call_tool("sweep", {
                "command": "python x.py", "seeds": "0-1", "embarrassingly_parallel": True,
                "budget": 5.0, "accelerators": "RTX_4090", "machines": 2,
            })

    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError, match="yes"):
        asyncio.run(go())
    assert _runs(repo) == []


# ------------------------------------------------------------------------------------ doctor


def test_fleet_preflight_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    monkeypatch.delenv("VAST_API_KEY", raising=False)
    monkeypatch.delenv("LAB_R2_ENDPOINT", raising=False)
    by_name = {r.name: r for r in doctor.run_checks("fleet", quick=True)}
    assert by_name["vast_key"].status == "fail"
    assert by_name["r2"].status == "fail"
    assert by_name["fleet_extra"].status == "ok"  # the dev venv carries the `fleet` extra

    key = tmp_path / "home" / ".config" / "vastai" / "vast_api_key"
    key.parent.mkdir(parents=True)
    key.write_text("a-secret-the-check-must-never-read\n")
    monkeypatch.setenv("LAB_R2_ENDPOINT", "https://r2.fake.test")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "dummy")
    by_name = {r.name: r for r in doctor.run_checks("fleet", quick=True)}
    assert by_name["vast_key"].status == "ok"
    assert "a-secret" not in by_name["vast_key"].detail
    assert by_name["r2"].status == "ok"
    assert doctor.validate_doctor_cloud("fleet") == "fleet"


# ------------------------------------------------------------------------------- lab status


def test_status_shows_a_fleet_runs_money_and_progress() -> None:
    """Regression (T7 live smoke): ``lab status`` on a fleet run showed no money at all --
    ``cost`` and ``estimated_running_usd`` were null and the ``fleet`` block was not in the
    view -- so a "stop above $X" rule watching ``lab status`` could never fire. The view now
    carries ``manifest.fleet`` and a live run's burn is ``fleet.spent_usd`` (the figure
    ``lab list`` already counts; no new meter)."""
    from datetime import timedelta

    from helpers import make_manifest

    from lab._util import now
    from lab.core import _status_fields
    from lab.fleet.model import FleetRuntime
    from lab.models import BackendInfo

    fleet = FleetRuntime(tasks_total=8, tasks_verified=3, spent_usd=0.0123456789,
                         committed_usd=0.05, machines_live=2, machines_total=2)
    live = make_manifest("20261217-195340-e552d1", "python x.py").model_copy(update={
        "backend": BackendInfo(provisioner="fleet"),
        "status": JobState.running,
        "started_at": now() - timedelta(minutes=7),
        "fleet": fleet,
    })
    view = _status_fields(live, state="running", mirrored=False)
    assert view["cost"] is None  # a fleet run has no single-machine CostInfo
    assert view["estimated_running_usd"] == pytest.approx(0.012346)
    assert view["fleet"]["spent_usd"] == pytest.approx(0.0123456789)
    assert view["fleet"]["committed_usd"] == 0.05
    assert (view["fleet"]["tasks_verified"], view["fleet"]["tasks_total"]) == (3, 8)
    assert view["fleet"]["machines_live"] == 2
    json.dumps(view, default=str)  # the CLI prints it

    done = live.model_copy(update={"status": JobState.succeeded, "ended_at": now()})
    view = _status_fields(done, state="succeeded", mirrored=False)
    assert view["estimated_running_usd"] is None  # a live estimate only, as for every job
    assert view["fleet"]["spent_usd"] == pytest.approx(0.0123456789)

    plain = make_manifest("20261217-195341-a1b2c3", "python x.py")
    assert _status_fields(plain, state="queued", mirrored=False)["fleet"] is None


# ------------------------------------------------------------- providers (Task 9: --providers)

RUNPOD_KEY = "rpa_TESTKEY0123456789abcdefghijklmnopqrstuv"
SALAD_KEY = "salad_TESTKEY0123456789abcdefghijklmnop"
_PROVIDER_ENV = ("RUNPOD_API_KEY", "RUNPOD_API_KEY_FILE", "SALAD_API_KEY", "SALAD_API_KEY_FILE",
                 "SALAD_ORG", "SALAD_PROJECT")


@pytest.fixture
def providers_env(fleet_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """``fleet_env`` with no RunPod or Salad setting, a preflight that records the providers it
    is asked about (and blocks nothing), and a ``FleetBackend.submit`` that records its calls."""
    for var in _PROVIDER_ENV:
        monkeypatch.delenv(var, raising=False)
    asked: list[list[str]] = []

    def preflight(cloud: Any, res: Any, **kw: Any) -> list[Any]:
        assert cloud == "fleet"
        asked.append(list(kw.get("providers", ("vast",))))
        return []

    monkeypatch.setattr(doctor, "preflight", preflight)
    submits: list[str] = []
    real_submit = fleet_backend.FleetBackend.submit

    def submit(self: Any, manifest: Any, spec: Any = None) -> str:
        submits.append(manifest.job_id)
        return real_submit(self, manifest, spec)

    monkeypatch.setattr(fleet_backend.FleetBackend, "submit", submit)
    return {**fleet_env, "asked": asked, "submits": submits}


def _salad_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SALAD_API_KEY", SALAD_KEY)
    monkeypatch.setenv("SALAD_ORG", "lab-org")
    monkeypatch.setenv("SALAD_PROJECT", "lab-proj")


def _fleet_sweep(lab: Lab, **kw: Any) -> str:
    run_id, _ = lab.sweep(
        "python x.py", {}, seeds="0-1", resources=ResourceRequest(accelerators="RTX_4090"),
        embarrassingly_parallel=True, budget_usd=5.0, machines=1, yes=True, **kw,
    )
    return run_id


def _spec_of(repo: Path, run_id: str) -> FleetSpec:
    return FleetSpec.model_validate_json((repo / "runs" / run_id / "fleet_spec.json").read_text())


def test_providers_default_is_vast_and_spec_unchanged(providers_env: dict[str, Any]) -> None:
    """No --providers: Vast alone, and the run is exactly what it was before the flag existed
    -- the spec digests as one written without the new fields, the manifest says cloud vast
    and carries no providers, and the preflight is asked about Vast alone."""
    repo = providers_env["repo"]
    lab = local_lab(repo)
    for kw in ({}, {"providers": "vast"}, {"providers": ["vast"], "salad_priority": "batch"}):
        run_id = _fleet_sweep(lab, **kw)
        spec = _spec_of(repo, run_id)
        assert spec.providers == ["vast"] and spec.salad_priority == "batch"
        assert spec.salad_org is None and spec.salad_project is None
        old = {k: v for k, v in json.loads(spec.model_dump_json()).items()
               if k not in DIGEST_DEFAULTS}
        assert FleetSpec.model_validate(old).digest() == spec.digest()
        m = lab.manifest(run_id)
        assert m.resources.cloud == "vast"
        cfg = m.run.resolved_config
        assert "providers" not in cfg and "salad_priority" not in cfg
    assert providers_env["asked"] == [["vast"]] * 3


@pytest.mark.parametrize(
    ("providers", "match"),
    [
        ("vast,aws", "unknown provider 'aws'"),
        ("gcp", "unknown provider 'gcp'"),
        ("", "--providers names no provider"),
        (" , ", "--providers names no provider"),
        ("vast,runpod,vast", "'vast' more than once"),
        (["runpod", "runpod"], "'runpod' more than once"),
        ([], "--providers names no provider"),
    ],
)
def test_unknown_provider_refused(
    providers_env: dict[str, Any], providers: Any, match: str
) -> None:
    lab = local_lab(providers_env["repo"])
    with pytest.raises(LabError, match=match):
        _fleet_sweep(lab, providers=providers)
    assert _runs(providers_env["repo"]) == []
    assert providers_env["spawned"] == [] and providers_env["submits"] == []
    assert providers_env["asked"] == []  # refused before the preflight


def test_unknown_provider_refused_on_the_cli(providers_env: dict[str, Any]) -> None:
    result = CliRunner().invoke(app, [*_CLI, "--yes", "--providers", "vast,aws"])
    assert result.exit_code == 1, result.output
    assert "unknown provider 'aws'" in result.output
    assert "vast, runpod, salad" in result.output  # the known ones are named
    assert _runs(providers_env["repo"]) == []


@pytest.mark.parametrize("providers", [[], ["vast", "vast"], ["vast", "aws"]])
def test_fleet_spec_refuses_bad_providers(providers: list[str]) -> None:
    """Ruling 1: on the model, so every path (CLI, MCP, scheduler, loop) gets it -- an empty
    list would make a destroy round read "succeeded" over no provider at all."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="providers"):
        FleetSpec(run_id="r", project="p", command="c", tasks=[], budget_usd=1.0,
                  mode=FleetMode.fixed, image="img", providers=providers)
    ok = FleetSpec(run_id="r", project="p", command="c", tasks=[], budget_usd=1.0,
                   mode=FleetMode.fixed, image="img", providers=["salad", "vast", "runpod"])
    assert ok.providers == ["salad", "vast", "runpod"]


def test_missing_key_refused_before_anything_rented(
    providers_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 5: a provider named without its key (or Salad without its org and
    project) is refused at submit, naming the variable to set -- before the preflight, the run
    dir, the backend or the loop."""
    repo = providers_env["repo"]
    lab = local_lab(repo)
    with pytest.raises(LabError, match=r"RUNPOD_API_KEY \(or RUNPOD_API_KEY_FILE\)"):
        _fleet_sweep(lab, providers="vast,runpod")
    with pytest.raises(LabError, match=r"SALAD_API_KEY \(or SALAD_API_KEY_FILE\)"):
        _fleet_sweep(lab, providers="salad")
    _salad_settings(monkeypatch)
    monkeypatch.delenv("SALAD_ORG")
    with pytest.raises(LabError, match="SALAD_ORG") as e:
        _fleet_sweep(lab, providers="vast,salad")
    assert "SALAD_PROJECT" not in str(e.value)
    monkeypatch.setenv("SALAD_ORG", "lab-org")
    monkeypatch.setenv("SALAD_PROJECT", "Not_A_Salad_Name")
    with pytest.raises(LabError, match="SALAD_PROJECT"):
        _fleet_sweep(lab, providers="vast,salad")
    monkeypatch.delenv("SALAD_PROJECT")
    with pytest.raises(LabError, match="SALAD_PROJECT"):
        _fleet_sweep(lab, providers="vast,salad")
    assert _runs(repo) == []
    assert providers_env["submits"] == [] and providers_env["spawned"] == []
    assert providers_env["asked"] == []
    assert SALAD_KEY not in str(e.value)


def test_runpod_key_short_of_a_scope_refused_before_anything_rented(
    fleet_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 5 (ruling R22): the fleet sweep's own preflight is asked about the run's
    providers, so a RunPod key that lacks a scope (a 403 on its probe) is refused before
    anything is rented: no run dir, no backend submit, no loop."""
    from fakes.fake_runpod import FakeResponse, FakeRunPod

    from lab.fleet.providers import runpod as runpod_mod

    for var in _PROVIDER_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("RUNPOD_API_KEY", RUNPOD_KEY)
    fake = FakeRunPod()
    fake.script["catalog"] = [403]
    fake.script.setdefault("other", []).append(FakeResponse(200, {"balance": 25.0}))
    monkeypatch.setattr(runpod_mod, "_new_session", lambda: fake)
    monkeypatch.setattr(doctor, "_watcher_r2", lambda: None)
    monkeypatch.setattr(fleet_backend.FleetBackend, "submit",
                        lambda *a, **k: pytest.fail("the backend was asked to submit"))
    lab = local_lab(fleet_env["repo"])
    with pytest.raises(LabError, match="preflight") as e:
        _fleet_sweep(lab, providers="vast,runpod")
    assert "catalog:read" in str(e.value)
    assert RUNPOD_KEY not in str(e.value)
    assert _runs(fleet_env["repo"]) == [] and fleet_env["spawned"] == []
    assert [c["path"] for c in fake.calls] == [
        "/v2/pods", "/v2/catalog/gpus", "/v2/billing/balance"]  # read-only probes only


def test_key_file_that_names_nothing_refused(
    providers_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Ruling 2: a ``_FILE`` that names a missing file -- or an empty one -- is refused naming
    that variable, never read as "no file set"."""
    repo = providers_env["repo"]
    lab = local_lab(repo)
    monkeypatch.setenv("RUNPOD_API_KEY_FILE", str(tmp_path / "missing-key"))
    with pytest.raises(LabError, match="RUNPOD_API_KEY_FILE"):
        _fleet_sweep(lab, providers="vast,runpod")
    empty = tmp_path / "empty-key"
    empty.write_text("  \n")
    monkeypatch.setenv("RUNPOD_API_KEY_FILE", str(empty))
    with pytest.raises(LabError, match="RUNPOD_API_KEY_FILE .*empty"):
        _fleet_sweep(lab, providers="runpod")
    _salad_settings(monkeypatch)
    monkeypatch.delenv("SALAD_API_KEY")
    monkeypatch.setenv("SALAD_API_KEY_FILE", str(empty))
    with pytest.raises(LabError, match="SALAD_API_KEY_FILE .*empty"):
        _fleet_sweep(lab, providers="salad")
    assert _runs(repo) == [] and providers_env["submits"] == []

    # a key file that holds a key is enough
    good = tmp_path / "runpod-key"
    good.write_text(RUNPOD_KEY + "\n")
    monkeypatch.setenv("RUNPOD_API_KEY_FILE", str(good))
    run_id = _fleet_sweep(lab, providers="vast,runpod")
    assert _spec_of(repo, run_id).providers == ["vast", "runpod"]


def test_salad_priority_requires_salad(
    providers_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = local_lab(providers_env["repo"])
    with pytest.raises(LabError, match="--salad-priority .*salad"):
        _fleet_sweep(lab, salad_priority="low")
    _salad_settings(monkeypatch)
    with pytest.raises(LabError, match="--salad-priority 'urgent'.*batch, low, medium, high"):
        _fleet_sweep(lab, providers="salad", salad_priority="urgent")
    # both are fleet-only: a plain sweep refuses them, naming the flag
    with pytest.raises(LabError, match="--providers only applies to --embarrassingly-parallel"):
        lab.sweep("true", {"n": ["1"]}, providers="vast,runpod")
    with pytest.raises(LabError, match="--salad-priority only applies"):
        lab.sweep("true", {"n": ["1"]}, salad_priority="high")
    assert _runs(providers_env["repo"]) == [] and providers_env["submits"] == []


def test_salad_run_pins_its_scope_and_priority(
    providers_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ruling R19: a run naming Salad carries ``SALAD_ORG``/``SALAD_PROJECT`` as read at
    submit; the confirmation lists the providers; the manifest says cloud ``multi``; the
    preflight is asked about the run's providers. A RunPod-only run pins no Salad scope."""
    repo = providers_env["repo"]
    lab = local_lab(repo)
    _salad_settings(monkeypatch)
    monkeypatch.setenv("RUNPOD_API_KEY", RUNPOD_KEY)
    run_id = _fleet_sweep(lab, providers="vast,runpod,salad", salad_priority="low")
    spec = _spec_of(repo, run_id)
    assert spec.providers == ["vast", "runpod", "salad"] and spec.salad_priority == "low"
    assert (spec.salad_org, spec.salad_project) == ("lab-org", "lab-proj")
    m = lab.manifest(run_id)
    assert m.resources.cloud == "multi"
    assert m.run.resolved_config["providers"] == ["vast", "runpod", "salad"]
    assert m.run.resolved_config["salad_priority"] == "low"
    err = capsys.readouterr().err
    assert "Vast, RunPod and Salad (low priority)" in err
    assert SALAD_KEY not in err and RUNPOD_KEY not in err
    assert providers_env["asked"] == [["vast", "runpod", "salad"]]
    assert providers_env["submits"] == [run_id]

    run_id = _fleet_sweep(lab, providers="runpod")
    spec = _spec_of(repo, run_id)
    assert spec.providers == ["runpod"] and spec.salad_org is None and spec.salad_project is None
    assert lab.manifest(run_id).resources.cloud == "multi"
    assert "salad_priority" not in lab.manifest(run_id).run.resolved_config
    assert "RunPod machines rented directly" in capsys.readouterr().err


def test_cli_providers_reach_the_spec(
    providers_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _salad_settings(monkeypatch)
    result = CliRunner().invoke(
        app, [*_CLI, "--yes", "--providers", "vast, salad", "--salad-priority", "medium"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout[result.stdout.index("{"):])
    spec = _spec_of(providers_env["repo"], payload["sweep_id"])
    assert spec.providers == ["vast", "salad"] and spec.salad_priority == "medium"
    assert SALAD_KEY not in result.output

    result = CliRunner().invoke(app, ["sweep", "-c", "true", "--seeds", "0-1",
                                      "--providers", "runpod"])
    assert result.exit_code == 1, result.output
    assert "--providers only applies to --embarrassingly-parallel" in result.output


def test_mcp_sweep_has_provider_params(
    providers_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    props = _sweep_schema()["properties"]
    assert props["providers"]["default"] == "vast"
    assert props["salad_priority"]["default"] == "batch"

    repo = providers_env["repo"]
    home = repo / "runs"
    server = build_server(Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home))
    monkeypatch.setenv("RUNPOD_API_KEY", RUNPOD_KEY)

    async def go(providers: Any) -> Any:
        async with Client(server) as c:
            return await c.call_tool("sweep", {
                "command": "python x.py", "seeds": "0-1", "embarrassingly_parallel": True,
                "budget": 5.0, "accelerators": "RTX_4090", "machines": 2, "yes": True,
                "providers": providers,
            })

    out = asyncio.run(go(["vast", "runpod"]))
    run_id = out.data["sweep_id"]
    assert _spec_of(repo, run_id).providers == ["vast", "runpod"]

    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError, match="unknown provider"):
        asyncio.run(go("vast,aws"))


# ------------------------------------------------------- spec 7.6: a stale watcher at submit


def _stale_watcher(monkeypatch: pytest.MonkeyPatch, age_s: float = 900.0) -> None:
    """The real fleet preflight for a RunPod run, every probe answered by a fake: RunPod's key
    has every scope, and the bucket's fleet watcher heartbeat is ``age_s`` old."""
    from datetime import datetime, timedelta, timezone

    from fakes.fake_runpod import FakeResponse, FakeRunPod

    from lab.fleet.coord import WATCHER_HEARTBEAT_KEY
    from lab.fleet.providers import runpod as runpod_mod

    monkeypatch.setenv("RUNPOD_API_KEY", RUNPOD_KEY)
    fake = FakeRunPod()
    fake.script.setdefault("other", []).append(FakeResponse(200, {"balance": 25.0}))
    monkeypatch.setattr(runpod_mod, "_new_session", lambda: fake)
    r2 = R2Store("https://r2.fake.test", "bkt", client=FakeS3())
    r2.put_text(WATCHER_HEARTBEAT_KEY, json.dumps({
        "at": (datetime.now(timezone.utc) - timedelta(seconds=age_s)).isoformat(),
        "lab_version": "0.15.1", "bucket": "bkt", "providers": ["vast", "runpod"],
        "configured": ["vast", "runpod"], "salad_org": None, "salad_project": None,
        "watcher_id": "lab-fleet-watcher-1"}))
    monkeypatch.setattr(doctor, "_watcher_r2", lambda: r2)


def test_runpod_sweep_warns_of_a_stale_watcher_and_still_submits(
    fleet_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 7.6, final review Important 3: ``lab sweep --embarrassingly-parallel`` warns when
    the fleet watcher is stale. For a RunPod run that is a warning, not a block: the sweep
    prints it to stderr (before the budget is confirmed), still submits, and carries it in its
    result as ``warnings`` -- in the CLI's JSON and the MCP tool's -- with no secret in it."""
    for var in _PROVIDER_ENV:
        monkeypatch.delenv(var, raising=False)
    _stale_watcher(monkeypatch)
    argv = ["sweep", "-c", "python x.py", "--seeds", "0-1", "--embarrassingly-parallel",
            "--budget", "5", "--accelerators", "RTX_4090", "--machines", "1",
            "--providers", "runpod", "--yes"]
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout[result.stdout.index("{"):])
    assert payload["job_ids"] == [payload["sweep_id"]] and len(fleet_env["spawned"]) == 1
    warnings = payload["warnings"]
    assert len(warnings) == 1 and warnings[0].startswith("fleet_watcher: RunPod:")
    assert "the fleet watcher's heartbeat is 9" in warnings[0] and " s old" in warnings[0]
    err = result.stderr
    assert "[lab] preflight warning: fleet_watcher: RunPod:" in err
    assert err.index("preflight warning") < err.index("Hard budget")  # shown before the ask
    assert RUNPOD_KEY not in result.output
    spec = _spec_of(fleet_env["repo"], payload["sweep_id"])
    assert spec.providers == ["runpod"]

    repo = fleet_env["repo"]
    home = repo / "runs"
    server = build_server(Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home))

    async def go() -> Any:
        async with Client(server) as c:
            return await c.call_tool("sweep", {
                "command": "python x.py", "seeds": "0-1", "embarrassingly_parallel": True,
                "budget": 5.0, "accelerators": "RTX_4090", "machines": 1, "yes": True,
                "providers": "runpod",
            })

    out = asyncio.run(go()).data
    assert out["job_ids"] == [out["sweep_id"]] and len(fleet_env["spawned"]) == 2
    def shape(lines: list[str]) -> list[str]:  # the heartbeat ages a second between the two
        return [re.sub(r"\d+ s old", "N s old", ln) for ln in lines]

    assert shape(out["warnings"]) == shape(warnings)


def test_a_vast_only_sweep_result_has_no_warnings_key(
    fleet_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Vast-only fleet sweep asks nothing of the watcher and has no warning: its result has
    exactly the shape it always had, in the CLI and the MCP tool -- even with a stale watcher
    in the bucket."""
    _stale_watcher(monkeypatch)
    result = CliRunner().invoke(app, [*_CLI, "--yes"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout[result.stdout.index("{"):])
    assert set(payload) == {"sweep_id", "count", "job_ids"}
    assert "preflight warning" not in result.stderr

    repo = fleet_env["repo"]
    home = repo / "runs"
    server = build_server(Lab(backend=LocalBackend(home=home, repo=repo), repo=repo, home=home))

    async def go() -> Any:
        async with Client(server) as c:
            return await c.call_tool("sweep", {
                "command": "python x.py", "seeds": "0-1", "embarrassingly_parallel": True,
                "budget": 5.0, "accelerators": "RTX_4090", "machines": 1, "yes": True,
            })

    assert set(asyncio.run(go()).data) == {"sweep_id", "job_ids"}


# ------------------------------------------------------------------- doctor --providers (R22)


def test_doctor_providers_reach_the_checks(
    fleet_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Any, Any]] = []

    def run_checks(cloud: Any, res: Any, **kw: Any) -> list[Any]:
        seen.append((cloud, kw.get("providers")))
        return []

    monkeypatch.setattr(doctor, "run_checks", run_checks)
    result = CliRunner().invoke(
        app, ["doctor", "--cloud", "fleet", "--providers", "runpod,salad", "--json"])
    assert result.exit_code == 0, result.output
    assert seen == [("fleet", ["runpod", "salad"])]
    result = CliRunner().invoke(app, ["doctor", "--cloud", "fleet", "--json"])
    assert result.exit_code == 0, result.output
    assert seen[-1] == ("fleet", ["vast"])

    for argv, match in (
        (["--cloud", "fleet", "--providers", "vast,aws"], "unknown provider 'aws'"),
        (["--cloud", "gcp", "--providers", "runpod"], "--providers applies only to --cloud fleet"),
    ):
        result = CliRunner().invoke(app, ["doctor", *argv])
        assert result.exit_code == 2, result.output
        assert match in result.output
    assert len(seen) == 2

    lab = local_lab(fleet_env["repo"])

    async def go(args: dict[str, Any]) -> Any:
        async with Client(build_server(lab)) as c:
            schema = next(t.inputSchema for t in await c.list_tools() if t.name == "doctor")
            assert schema["properties"]["providers"]["default"] == "vast"
            return await c.call_tool("doctor", args)

    asyncio.run(go({"cloud": "fleet", "providers": ["vast", "runpod"]}))
    assert seen[-1] == ("fleet", ["vast", "runpod"])
    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError, match="--providers applies only to --cloud fleet"):
        asyncio.run(go({"cloud": "vast", "providers": "salad"}))


# ------------------------------------------------------------ lab status: per-provider figures


def test_status_shows_per_provider_breakdown() -> None:
    """``manifest.fleet.providers``: machines and spend per provider, in ``lab status``'s
    ``fleet`` block; a run that names Vast alone has none, and its manifest's ``fleet`` is
    shaped exactly as before (no ``providers`` key)."""
    from datetime import timedelta

    from helpers import make_manifest

    from lab._util import now
    from lab.core import _status_fields
    from lab.fleet.model import FleetRuntime, ProviderRuntime
    from lab.models import BackendInfo

    fleet = FleetRuntime(
        tasks_total=8, spent_usd=0.75, machines_live=3, machines_total=4,
        providers={
            "vast": ProviderRuntime(machines_live=1, machines_total=2, spent_usd=0.5),
            "runpod": ProviderRuntime(machines_live=2, machines_total=2, spent_usd=0.25),
        },
    )
    live = make_manifest("20261220-195340-e552d1", "python x.py").model_copy(update={
        "backend": BackendInfo(provisioner="fleet"),
        "status": JobState.running,
        "started_at": now() - timedelta(minutes=7),
        "fleet": fleet,
    })
    view = _status_fields(live, state="running", mirrored=False)
    by = view["fleet"]["providers"]
    assert by == {
        "vast": {"machines_live": 1, "machines_total": 2, "spent_usd": 0.5},
        "runpod": {"machines_live": 2, "machines_total": 2, "spent_usd": 0.25},
    }
    json.dumps(view, default=str)

    vast_only = FleetRuntime(tasks_total=8, spent_usd=0.5)
    assert "providers" not in vast_only.model_dump()
    assert "providers" not in json.loads(vast_only.model_dump_json())
    m = live.model_copy(update={"fleet": vast_only})
    assert "providers" not in _status_fields(m, state="running", mirrored=False)["fleet"]
    assert '"providers"' not in m.model_dump_json(indent=2)
    # read back: a manifest without the key loads with none; one with it round-trips
    assert FleetRuntime.model_validate_json(vast_only.model_dump_json()).providers == {}
    assert FleetRuntime.model_validate_json(fleet.model_dump_json()) == fleet


def test_state_breaks_machines_and_spend_down_by_provider() -> None:
    """``FleetState.by_provider``: each named provider's live and total machines and spend
    (summed as ``spent_usd`` sums them, each machine at its own tail), zeros for a named
    provider with none; the per-provider spend sums to the run's."""
    from datetime import datetime, timedelta, timezone

    from lab.fleet.model import FleetState, MachinePhase, MachineRecord, ProviderRuntime

    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

    def machine(key: str, provider: str, dph: float, *, ended: bool) -> MachineRecord:
        return MachineRecord(
            key=key, provider=provider, instance_id=1 if provider == "vast" else f"{provider}:x",
            offer_id=1 if provider == "vast" else f"{provider}:o", host_id=None, gpu_name="g",
            offer_dph=dph, billed_dph=dph, rented_at=t0,
            ended_at=t0 + timedelta(hours=1) if ended else None, slice_usd=1.0,
            deadline_at=t0 + timedelta(hours=2), phase=MachinePhase.running,
            billing_tail_s=60.0 if provider != "vast" else None)

    st = FleetState(spec_digest="d", machines={
        "m01": machine("m01", "vast", 0.4, ended=True),
        "m02": machine("m02", "vast", 0.4, ended=False),
        "m03": machine("m03", "runpod", 0.3, ended=False),
    })
    at = t0 + timedelta(hours=2)
    by = st.by_provider(["vast", "runpod", "salad"], at, billing_tail_s=600)
    assert list(by) == ["vast", "runpod", "salad"]
    assert by["salad"] == ProviderRuntime(machines_live=0, machines_total=0, spent_usd=0.0)
    assert (by["vast"].machines_live, by["vast"].machines_total) == (1, 2)
    assert (by["runpod"].machines_live, by["runpod"].machines_total) == (1, 1)
    total = st.spent_usd(at, billing_tail_s=600)
    assert sum(p.spent_usd for p in by.values()) == pytest.approx(total)
    assert by["runpod"].spent_usd == pytest.approx(
        st.machines["m03"].spent_usd(at, billing_tail_s=600))


# ------------------------------------------------------------------------------------ live flags


def _live_sweep(fleet_env: dict[str, Any], **kw: Any) -> Any:
    lab = local_lab(fleet_env["repo"])
    args: dict[str, Any] = {
        "seeds": "0-1", "resources": ResourceRequest(accelerators="RTX_4090"),
        "embarrassingly_parallel": True, "budget_usd": 5.0, "machines": 2, "yes": True,
    }
    return lab.sweep("python x.py", {}, **{**args, **kw})


def test_sweep_referee_reaches_the_spec(fleet_env: dict[str, Any]) -> None:
    run_id, _ = _live_sweep(fleet_env, referee="x.py:referee")
    spec = _spec_of(fleet_env["repo"], run_id)
    assert spec.referee == "x.py:referee" and spec.live_poll_s == 2.0


def test_live_poll_s_reaches_the_spec(fleet_env: dict[str, Any]) -> None:
    run_id, _ = _live_sweep(fleet_env, referee="x.py:referee", live_poll_s=1.0)
    assert _spec_of(fleet_env["repo"], run_id).live_poll_s == 1.0


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"embarrassingly_parallel": False, "referee": "x.py:referee"}, "--referee"),
        ({"embarrassingly_parallel": False, "live_poll_s": 2.0}, "--live-poll-s"),
        ({"live_poll_s": 2.0}, "--live-poll-s only applies with --referee"),
        ({"referee": "x.py:referee", "live_poll_s": 0.5}, "--live-poll-s"),
        ({"referee": "x.py:referee", "live_poll_s": 61.0}, "--live-poll-s"),
        ({"referee": "missing.py:referee"}, "--referee"),
        ({"referee": "x.py"}, "--referee"),
    ],
)
def test_live_flags_refused(fleet_env: dict[str, Any], kw: dict[str, Any], match: str) -> None:
    with pytest.raises(LabError, match=match):
        _live_sweep(fleet_env, **kw)
    assert _runs(fleet_env["repo"]) == []
    assert fleet_env["spawned"] == []


def test_vast_interruptible_reaches_the_spec_and_is_refused_where_it_cannot_apply(
    providers_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--vast-interruptible``: off by default (the spec and config as before), on it reaches
    the spec and the config and the confirmation says so; refused without vast in the
    providers, and on a plain sweep. CLI and MCP alike."""
    repo = providers_env["repo"]
    lab = local_lab(repo)
    run_id = _fleet_sweep(lab)
    assert _spec_of(repo, run_id).vast_interruptible is False
    assert "vast_interruptible" not in lab.manifest(run_id).run.resolved_config
    run_id = _fleet_sweep(lab, vast_interruptible=True)
    assert _spec_of(repo, run_id).vast_interruptible is True
    assert lab.manifest(run_id).run.resolved_config["vast_interruptible"] is True
    assert "interruptible" in capsys.readouterr().err
    monkeypatch.setenv("RUNPOD_API_KEY", RUNPOD_KEY)
    with pytest.raises(LabError, match="--vast-interruptible applies only when vast"):
        _fleet_sweep(lab, providers="runpod", vast_interruptible=True)
    with pytest.raises(LabError, match="--vast-interruptible only applies"):
        lab.sweep("true", {"n": ["1"]}, vast_interruptible=True)

    result = CliRunner().invoke(app, [*_CLI, "--yes", "--vast-interruptible"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout[result.stdout.index("{"):])
    assert _spec_of(repo, payload["sweep_id"]).vast_interruptible is True
    assert _sweep_schema()["properties"]["vast_interruptible"]["default"] is False


def test_vast_unverified_reaches_the_spec_and_is_refused_where_it_cannot_apply(
    providers_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--vast-unverified``: off by default (spec and config as before); on, it reaches the
    spec and the config and the confirmation says so; refused without vast in the providers,
    and on a plain sweep. CLI and MCP alike."""
    repo = providers_env["repo"]
    lab = local_lab(repo)
    run_id = _fleet_sweep(lab)
    assert _spec_of(repo, run_id).vast_unverified is False
    assert "vast_unverified" not in lab.manifest(run_id).run.resolved_config
    run_id = _fleet_sweep(lab, vast_unverified=True)
    assert _spec_of(repo, run_id).vast_unverified is True
    assert lab.manifest(run_id).run.resolved_config["vast_unverified"] is True
    assert "unverified" in capsys.readouterr().err
    monkeypatch.setenv("RUNPOD_API_KEY", RUNPOD_KEY)
    with pytest.raises(LabError, match="--vast-unverified applies only when vast"):
        _fleet_sweep(lab, providers="runpod", vast_unverified=True)
    with pytest.raises(LabError, match="--vast-unverified only applies"):
        lab.sweep("true", {"n": ["1"]}, vast_unverified=True)

    result = CliRunner().invoke(app, [*_CLI, "--yes", "--vast-unverified"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout[result.stdout.index("{"):])
    assert _spec_of(repo, payload["sweep_id"]).vast_unverified is True
    assert _sweep_schema()["properties"]["vast_unverified"]["default"] is False
