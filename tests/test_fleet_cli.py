"""`lab sweep --embarrassingly-parallel`: the Lab fleet path, its validation, the budget
confirmation (exit 4 with no tty and no --yes), CLI/MCP parity, and the fleet preflight.

Nothing here rents anything: the loop spawn is monkeypatched, R2 is a FakeS3, and the preflight
reads only the *presence* of the Vast key (a dummy env value here)."""

from __future__ import annotations

import asyncio
import json
import os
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
from lab.fleet.model import FleetMode, FleetSpec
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
    "yes": False,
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
