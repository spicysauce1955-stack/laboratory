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
    assert [r["workload_id"] for r in rows] == [wid] and rows[0]["local"] is True


def test_unknown_workload_exits_1(run: Any) -> None:
    r = run("status", "w-20260101-000000-abcdef")
    assert r.exit_code == 1 and "error" in json.loads(r.stdout)


def test_wait_timeout_exits_1_with_last_status(run: Any, tmp_path: Path) -> None:
    wid = _create(run)
    run("append", wid, "--file", _req(tmp_path))  # queued items: working, not caught up
    r = run("wait", wid, "--until", "caught-up", "--timeout", "1s")
    assert r.exit_code == 1
    assert json.loads(r.stdout)["workload_id"] == wid


def test_wait_exits_0_only_on_the_target_and_4_when_cancelled(run: Any) -> None:
    """M-8: ``lab workload wait && publish`` must not publish a cancelled workload."""
    wid = _create(run)
    run.env.fake.script = [{"workload_id": wid, "progress": "cancelled"}]
    r = run("wait", wid, "--until", "finished", "--timeout", "1m")
    assert r.exit_code == 4 and json.loads(r.stdout)["progress"] == "cancelled"
    run.env.fake.script = [{"workload_id": wid, "progress": "cancelled"}]
    assert run("wait", wid, "--until", "caught-up").exit_code == 4
    run.env.fake.script = [{"workload_id": wid, "progress": "finished"}]
    r = run("wait", wid, "--until", "caught-up")
    assert r.exit_code == 0 and json.loads(r.stdout)["progress"] == "finished"
    help_text = run("wait", "--help").stdout
    assert "4" in help_text and "cancelled" in help_text


def test_status_help_promises_only_what_it_returns(run: Any, call: Any) -> None:
    """M-5: no "spend" -- the status has none."""
    import asyncio

    from fastmcp import Client

    from lab.mcp_server import build_server

    assert "spend" not in run("status", "--help").stdout
    from core_fixtures import local_lab

    async def desc() -> str:
        async with Client(build_server(local_lab(call.env.repo))) as cl:
            return next(t.description or "" for t in await cl.list_tools()
                        if t.name == "workload_status")

    assert "spend" not in asyncio.run(desc())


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


# ------------------------------------------------------------------ MCP tools


@pytest.fixture()
def call(env: Env, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    import asyncio

    from fastmcp import Client

    from lab import mcp_server
    from lab.backends.local import LocalBackend
    from lab.mcp_server import build_server

    lab = Lab(backend=env.backend, repo=env.repo, home=env.home)
    wl = env.make()
    seen: dict[str, Any] = {}
    real_create = wl.create

    def spy(**kw: Any) -> Any:
        seen.update(kw)
        return real_create(**kw)

    wl.create = spy  # type: ignore[method-assign]
    monkeypatch.setattr(Lab, "workloads", property(lambda self: wl))
    monkeypatch.setattr(mcp_server, "default_lab", lambda **kw: lab)
    server = build_server(Lab(backend=LocalBackend(home=env.home, repo=env.repo),
                              repo=env.repo, home=env.home))

    def go(tool: str, **args: Any) -> Any:
        async def run_() -> Any:
            async with Client(server) as c:
                return (await c.call_tool(tool, args)).data

        return asyncio.run(run_())

    go.seen = seen  # type: ignore[attr-defined]
    go.env = env  # type: ignore[attr-defined]
    return go


def test_mcp_create_passes_the_inverted_flags_through(call: Any) -> None:
    out = call("workload_create", command="python a.py", max_workers=2, allow_dirty=False,
               preflight=False)
    assert out["workload_id"].startswith("w-")
    assert call.seen["allow_dirty"] is False and call.seen["preflight"] is False
    call("workload_create", command="python a.py", max_workers=2, preflight=False)
    assert call.seen["allow_dirty"] is True


def test_mcp_append_request_id_mismatch_is_a_tool_error(call: Any) -> None:
    from fastmcp.exceptions import ToolError

    wid = call("workload_create", command="x", max_workers=1, preflight=False)["workload_id"]
    with pytest.raises(ToolError, match="differs"):
        call("workload_append", workload_id=wid, request=REQ, request_id="other")
    ok = call("workload_append", workload_id=wid, request=REQ)
    assert ok["request_id"] == "r1"


def test_mcp_wait_timeout_returns_last_status(call: Any) -> None:
    wid = call("workload_create", command="x", max_workers=1, preflight=False)["workload_id"]
    call("workload_append", workload_id=wid, request=REQ)
    out = call("workload_wait", workload_id=wid, until="caught-up", timeout="1s")
    assert out["timed_out"] is True and out["workload_id"] == wid


def test_mcp_wait_reaches_target_and_rejects_bad_until(call: Any) -> None:
    from fastmcp.exceptions import ToolError

    wid = call("workload_create", command="x", max_workers=1, preflight=False)["workload_id"]
    out = call("workload_wait", workload_id=wid, until="caught-up")
    assert "timed_out" not in out and out["progress"] == "caught_up"
    with pytest.raises(ToolError, match="until"):
        call("workload_wait", workload_id=wid, until="never")


def test_cli_manifest_is_whole_unless_paged(run: Any, tmp_path: Path) -> None:
    wid = _create(run)
    body = {"request_id": "rm", "params": [{"id": "p", "values": {}}],
            "items": [{"group": f"g{i}", "params": ["p"]} for i in range(3)]}
    run("append", wid, "--file", _req(tmp_path, body))
    whole = json.loads(run("manifest", wid).stdout)
    assert len(whole["items"]) == 3 and "next_cursor" not in whole
    page = json.loads(run("manifest", wid, "--limit", "1").stdout)
    assert len(page["items"]) == 1 and page["next_cursor"] == "1"


def test_mcp_pages_default_small_for_an_agents_context(call: Any) -> None:
    """I-4: an agent's context gets a page, not the whole set (manifest 100, items 50)."""
    wid = call("workload_create", command="x", max_workers=1, preflight=False)["workload_id"]
    body = {"request_id": "rm", "params": [{"id": "p", "values": {}}],
            "items": [{"group": f"g{i}", "params": ["p"]} for i in range(120)]}
    call("workload_append", workload_id=wid, request=body)
    m = call("workload_manifest", workload_id=wid)
    assert len(m["items"]) == 100 and m["next_cursor"] == "100" and m["item_count"] == 120
    rest = call("workload_manifest", workload_id=wid, cursor=m["next_cursor"])
    assert len(rest["items"]) == 20 and rest["next_cursor"] is None
    items = call("workload_items", workload_id=wid)
    assert len(items["items"]) == 50 and items["next_cursor"] == "50"
