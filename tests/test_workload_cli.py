"""``lab workload``: the CLI shell over ``Lab.workloads``, on the Task 5 fake controller."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from lab import cli
from lab.core import Lab
from lab.events.record import read_only_key
from test_workloads_laptop import Env  # noqa: F401 — shared fake controller
from test_workloads_laptop import env  # noqa: F401 — fixture

REQ = {"request_id": "r1", "params": [{"id": "p1", "values": {"x": 1}}],
       "items": [{"group": "g", "params": ["p1"]}]}


@pytest.fixture()
def run(env: Env, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    lab = Lab(backend=env.backend, repo=env.repo, home=env.home)
    wl = env.make()
    monkeypatch.setattr(Lab, "workloads", property(lambda self: wl))
    monkeypatch.setattr(cli, "_lab", lambda backend="local": lab)
    runner = CliRunner()

    def go(*args: str) -> Any:
        return runner.invoke(cli.app, ["workload", *args])

    go.env = env  # type: ignore[attr-defined]
    return go


def _create(run: Any, *extra: str) -> str:
    r = run("create", "-c", "python a.py", "--max-workers", "2", "--no-preflight", *extra)
    assert r.exit_code == 0, r.output
    return str(json.loads(r.stdout)["workload_id"])


def _req(tmp_path: Path, body: dict[str, Any] = REQ) -> str:
    p = tmp_path / "req.json"
    p.write_text(json.dumps(body))
    return str(p)


def test_create_emits_the_id(run: Any) -> None:
    out = json.loads(run("create", "-c", "python a.py", "--max-workers", "2",
                         "--no-preflight", "--mount", "data:/data").stdout)
    assert out["workload_id"].startswith("w-") and out["replayed"] is False


def test_create_requires_command_and_max_workers(run: Any) -> None:
    assert run("create", "--max-workers", "2").exit_code == 2
    assert run("create", "-c", "x").exit_code == 2


def test_create_refuses_a_bad_limit_on_stdout(run: Any) -> None:
    r = run("create", "-c", "x", "--max-workers", "0", "--no-preflight")
    assert r.exit_code == 1 and "max_workers" in json.loads(r.stdout)["error"]


def test_append_then_resend_is_replayed(run: Any, tmp_path: Path) -> None:
    wid = _create(run)
    first = json.loads(run("append", wid, "--file", _req(tmp_path)).stdout)
    again = json.loads(run("append", wid, "--file", _req(tmp_path)).stdout)
    assert not first.get("replayed") and again["replayed"] is True


def test_append_request_id_fills_or_must_match(run: Any, tmp_path: Path) -> None:
    wid = _create(run)
    body = {k: v for k, v in REQ.items() if k != "request_id"}
    ok = run("append", wid, "--file", _req(tmp_path, body), "--request-id", "r9")
    assert ok.exit_code == 0 and json.loads(ok.stdout)["request_id"] == "r9"
    bad = run("append", wid, "--file", _req(tmp_path), "--request-id", "other")
    assert bad.exit_code == 2


def test_append_unreadable_file_exits_2(run: Any, tmp_path: Path) -> None:
    wid = _create(run)
    (tmp_path / "bad.json").write_text("{nope")
    assert run("append", wid, "--file", str(tmp_path / "bad.json")).exit_code == 2
    assert run("append", wid, "--file", str(tmp_path / "missing.json")).exit_code == 2


def test_conflict_exits_1_with_error_on_stdout(run: Any, tmp_path: Path) -> None:
    wid = _create(run)
    run("append", wid, "--file", _req(tmp_path))
    changed = {**REQ, "params": [{"id": "p1", "values": {"x": 2}}]}
    r = run("append", wid, "--file", _req(tmp_path, changed))
    assert r.exit_code == 1 and "error" in json.loads(r.stdout)


def test_status_stdout_is_only_json(run: Any) -> None:
    wid = _create(run)
    r = run("status", wid)
    assert r.exit_code == 0 and json.loads(r.stdout)["workload_id"] == wid


def test_items_manifest_seal_list(run: Any, tmp_path: Path) -> None:
    wid = _create(run)
    run("append", wid, "--file", _req(tmp_path))
    assert run("items", wid, "--state", "queued", "--limit", "5").exit_code == 0
    assert run("manifest", wid).exit_code == 0
    assert run("seal", wid).exit_code == 0
    rows = json.loads(run("list").stdout)
    assert any(r["workload_id"] == wid for r in rows) or rows.get("workloads")


def test_unknown_workload_exits_1(run: Any) -> None:
    r = run("status", "w-20260101-000000-abcdef")
    assert r.exit_code == 1 and "error" in json.loads(r.stdout)


def test_wait_timeout_exits_1_with_last_status(run: Any, tmp_path: Path) -> None:
    wid = _create(run)
    run("append", wid, "--file", _req(tmp_path))  # queued items: working, not caught up
    r = run("wait", wid, "--until", "caught-up", "--timeout", "1s")
    assert r.exit_code == 1
    assert json.loads(r.stdout)["workload_id"] == wid


def test_wait_reaches_target_and_cancelled_counts(run: Any) -> None:
    wid = _create(run)
    run.env.fake.script = [{"workload_id": wid, "progress": "cancelled"}]
    r = run("wait", wid, "--until", "finished", "--timeout", "1m")
    assert r.exit_code == 0 and json.loads(r.stdout)["progress"] == "cancelled"


def test_wait_bad_args_exit_2(run: Any) -> None:
    wid = _create(run)
    assert run("wait", wid, "--until", "never").exit_code == 2
    assert run("wait", wid, "--until", "finished", "--timeout", "soon").exit_code == 2
    assert run("wait", wid, "--until", "finished", "--poll", "x").exit_code == 2


def test_read_actions_are_rate_limited_reads() -> None:
    for a in ("status", "items", "manifest", "list"):
        assert read_only_key(f"workload {a}") is not None
        assert read_only_key(f"workload_{a}") is not None
    for a in ("create", "append", "seal", "wait"):
        assert read_only_key(f"workload {a}") is None
