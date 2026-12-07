"""Operator controls and results on the laptop: ``lab workload pause|resume|cancel|retry|results``
(library, CLI and MCP), the controller's files route (an accepted attempt's committed files only),
and the API-compatibility check every workload write makes (C-5)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_openshift_server import TOKEN
from test_workload_client_wire import HttpTransport, OldController
from test_workload_model import WID
from test_workload_routes import serve
from test_workload_service_running import GONE_LONG_AGO, W1, W2, started, view
from test_workloads_laptop import (
    RES,
    Env,
    env,  # noqa: F401 — fixture
)
from typer.testing import CliRunner

import lab
from lab import cli
from lab.core import Lab, LabError
from lab.events.record import read_only_key
from lab.openshift.client import (
    ControllerClient,
    ControllerError,
    ControllerUnavailable,
    WorkloadsUnsupported,
)
from lab.openshift.workload.results import COMMITTED, STAGING, commit_staging, item_dir_name
from lab.openshift.workload.service import WorkloadService
from lab.workloads import MANIFEST_PAGE

REQ = {"request_id": "r1",
       "params": [{"id": "p1", "values": {"k": 1}}, {"id": "p2", "values": {"k": 2}}],
       "items": [{"group": "g1", "params": ["p1", "p2"]}, {"group": "g2", "params": ["p1"]}]}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def claim(svc: WorkloadService, wid: str, worker: str) -> dict[str, Any]:
    got: dict[str, Any] = svc.claim(wid, worker, wait_s=0)["item"]
    assert got is not None
    return got


def commit(svc: WorkloadService, item: dict[str, Any], files: dict[str, bytes]) -> dict[str, str]:
    """Write ``files`` (names may hold ``/``) into ``item``'s staging and commit them."""
    adir = svc.dir.parent / item["attempt_dir"]
    for name, data in files.items():
        p = adir / STAGING / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return commit_staging(adir)


def finish(svc: WorkloadService, wid: str, worker: str, item: dict[str, Any],
           files: dict[str, bytes]) -> str:
    """Commit ``files`` as ``item``'s result and complete it (accepted)."""
    sums = commit(svc, item, files)
    assert svc.complete(wid, worker, item["lease_id"], sums)["accepted"] is True
    return str(item["key"])


def succeed(svc: WorkloadService, wid: str, worker: str, files: dict[str, bytes]) -> str:
    return finish(svc, wid, worker, claim(svc, wid, worker), files)


def fail_next(svc: WorkloadService, wid: str, worker: str, reason: str = "boom") -> str:
    got = claim(svc, wid, worker)
    svc.fail(wid, worker, got["lease_id"], reason)
    return str(got["key"])


# ------------------------------------------------------------------ the CLI


@pytest.fixture()
def run(env: Env, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    the_lab = Lab(backend=env.backend, repo=env.repo, home=env.home)
    wl = env.make()
    monkeypatch.setattr(Lab, "workloads", property(lambda self: wl))
    monkeypatch.setattr(cli, "_lab", lambda backend="local": the_lab)
    runner = CliRunner()

    def go(*args: str) -> Any:
        return runner.invoke(cli.app, ["workload", *args])

    go.env = env  # type: ignore[attr-defined]
    return go


def ok(r: Any) -> Any:
    assert r.exit_code == 0, r.output
    return json.loads(r.stdout)


def ready(run: Any, tmp_path: Path, *create: str) -> tuple[str, WorkloadService]:
    """A workload with REQ's three items (g1/p1, g1/p2, g2/p1) and two registered workers."""
    wid = str(ok(run("create", "-c", "python a.py", "--max-workers", "2", "--no-preflight",
                     *create))["workload_id"])
    path = tmp_path / "req.json"
    path.write_text(json.dumps(REQ))
    ok(run("append", wid, "--file", str(path)))
    svc: WorkloadService = run.env.fake.service
    for w in (W1, W2):
        svc.register_worker(wid, w)
    return wid, svc


def test_pause_resume_cancel_round_trip_through_the_cli(run: Any, tmp_path: Path) -> None:
    wid, _ = ready(run, tmp_path)
    assert ok(run("pause", wid)) == {"workload_id": wid, "phase": "open", "paused": True,
                                     "already": False}
    assert ok(run("pause", wid))["already"] is True  # idempotent, and says so
    status = ok(run("status", wid))
    assert status["paused"] is True and status["waiting_reason"] == "paused"
    assert ok(run("resume", wid))["paused"] is False
    out = ok(run("cancel", wid))
    assert out["phase"] == "cancelled" and out["already"] is False
    assert ok(run("status", wid))["items"]["cancelled"] == 3
    refused = run("resume", wid)  # the controller's 409, passed through
    assert refused.exit_code == 1 and "cancelled" in json.loads(refused.stdout)["error"]


def test_retry_every_failed_item_or_only_the_listed_ones(run: Any, tmp_path: Path) -> None:
    wid, svc = ready(run, tmp_path, "--max-attempts", "1")
    first, second = fail_next(svc, wid, W1), fail_next(svc, wid, W1)
    assert (first, second) == ("g1/p1", "g1/p2")
    out = ok(run("retry", wid, "--items", first))
    assert out["retried"] == [first] and out["already"] is False
    assert ok(run("retry", wid, "--items", first))["already"] is True  # queued now: a no-op
    assert ok(run("retry", wid))["retried"] == [second]  # every failed item
    assert [c for c in run.env.fake.calls if c.startswith("retry")] == [
        "retry:['g1/p1']", "retry:['g1/p1']", "retry:None"]
    unknown = run("retry", wid, "--items", "g9/p1")
    assert unknown.exit_code == 1 and "g9/p1" in json.loads(unknown.stdout)["error"]


def test_results_lists_the_accepted_results(run: Any, tmp_path: Path) -> None:
    wid, svc = ready(run, tmp_path)
    succeed(svc, wid, W1, {"r.txt": b"1", "sub/more.csv": b"a,b\n"})
    out = ok(run("results", wid))
    assert out["next_cursor"] is None
    assert out["results"] == [{
        "key": "g1/p1", "group": "g1", "param_id": "p1", "params": {"k": 1}, "attempt": 1,
        "files": {"r.txt": sha(b"1"), "sub/more.csv": sha(b"a,b\n")}}]
    assert not any(c.startswith("file:") for c in run.env.fake.calls)  # listing downloads nothing


def test_results_to_downloads_verified_files_and_skips_what_is_there(
        run: Any, tmp_path: Path) -> None:
    wid, svc = ready(run, tmp_path)
    succeed(svc, wid, W1, {"r.txt": b"1", "sub/more.csv": b"a,b\n"})
    succeed(svc, wid, W1, {"r.txt": b"2"})
    to = tmp_path / "out"
    out = ok(run("results", wid, "--to", str(to)))
    assert [r["key"] for r in out["results"]] == ["g1/p1", "g1/p2"]
    assert (to / "g1" / "p1" / "r.txt").read_bytes() == b"1"
    assert (to / "g1" / "p1" / "sub" / "more.csv").read_bytes() == b"a,b\n"
    assert (to / "g1" / "p2" / "r.txt").read_bytes() == b"2"
    assert (out["files_downloaded"], out["files_present"]) == (3, 0)
    assert out["to"] == str(to)
    rel = f"items/{item_dir_name('g1/p1')}/attempts/1/{COMMITTED}/r.txt"
    assert f"file:{rel}" in run.env.fake.calls  # the layout comes from results.attempt_dir
    fetched = len([c for c in run.env.fake.calls if c.startswith("file:")])
    again = ok(run("results", wid, "--to", str(to)))  # a re-run fetches nothing it has
    assert (again["files_downloaded"], again["files_present"]) == (0, 3)
    assert len([c for c in run.env.fake.calls if c.startswith("file:")]) == fetched
    # a local file that differs is never overwritten
    (to / "g1" / "p2" / "r.txt").write_bytes(b"edited by hand")
    r = run("results", wid, "--to", str(to))
    assert r.exit_code == 1 and "r.txt" in json.loads(r.stdout)["error"]
    assert (to / "g1" / "p2" / "r.txt").read_bytes() == b"edited by hand"


def test_a_corrupted_download_exits_1_naming_the_file(run: Any, tmp_path: Path) -> None:
    wid, svc = ready(run, tmp_path)
    succeed(svc, wid, W1, {"r.txt": b"the real bytes"})
    run.env.fake.corrupt = {"r.txt"}
    to = tmp_path / "out"
    r = run("results", wid, "--to", str(to))
    assert r.exit_code == 1
    error = json.loads(r.stdout)["error"]
    assert "r.txt" in error and "g1/p1" in error and "sha256" in error
    leaf = to / "g1" / "p1"
    assert not leaf.exists() or list(leaf.iterdir()) == []  # nothing unverified is left


def test_retry_and_results_help_name_their_options(run: Any) -> None:
    assert "--items" in run("retry", "--help").stdout
    text = run("results", "--help").stdout
    assert "--to" in text and "--limit" in text and "--cursor" in text


# ------------------------------------------------------------------ the library


def test_results_pages_hold_at_most_limit_and_continue(env: Env) -> None:  # noqa: F811
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=2)["workload_id"]
    w.append(wid, REQ)
    svc = env.fake.service
    for worker in (W1, W2):
        svc.register_worker(wid, worker)
    a, b = claim(svc, wid, W1), claim(svc, wid, W2)  # g1/p1 and g2/p1 (g1 is busy)
    finish(svc, wid, W1, a, {"r": b"a"})
    finish(svc, wid, W2, b, {"r": b"b"})  # g1/p2, in between, stays queued
    one = w.results(wid, limit=1)
    assert [r["key"] for r in one["results"]] == ["g1/p1"] and one["next_cursor"]
    rest = w.results(wid, limit=1, cursor=one["next_cursor"])
    assert [r["key"] for r in rest["results"]] == ["g2/p1"] and rest["next_cursor"] is None
    whole = w.results(wid)
    assert [r["key"] for r in whole["results"]] == ["g1/p1", "g2/p1"]
    assert whole["next_cursor"] is None
    assert [r["key"] for r in w.results(wid, limit=50)["results"]] == ["g1/p1", "g2/p1"]
    with pytest.raises(LabError, match="limit"):
        w.results(wid, limit=0)


def test_results_with_a_limit_read_whole_manifest_pages(env: Env) -> None:  # noqa: F811
    """A limit bounds what is returned, never the page asked for: every manifest call goes
    through the tunnel, and paging by "results still wanted" made 1,111 of them for 10 results
    in 1e5 items at the MCP's limit of 100 (20 without a limit)."""
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    n, hits = 100_000, [i * 9_973 + 17 for i in range(10)]
    calls: list[tuple[int | None, str | None]] = []

    def item(i: int) -> dict[str, Any]:
        ok = i in hits
        return {"key": f"g{i}/p", "group": f"g{i}", "param_id": "p", "params": {},
                "state": "succeeded" if ok else "queued",
                "result": {"attempt": 1, "files": {}} if ok else None}

    def manifest(wid: str, *, limit: int | None = None,
                 cursor: str | None = None) -> dict[str, Any]:
        calls.append((limit, cursor))
        start = int(cursor or 0)
        page = [item(i) for i in range(start, min(n, start + (limit or 0)))]
        end = start + len(page)
        return {"items": page, "next_cursor": str(end) if page and end < n else None}

    env.fake.workload_manifest = manifest  # type: ignore[method-assign]
    got = w.results(wid, limit=100)
    assert [r["key"] for r in got["results"]] == [f"g{i}/p" for i in hits]
    assert got["next_cursor"] is None
    assert len(calls) == 20 and {lim for lim, _ in calls} == {MANIFEST_PAGE}
    # A limit reached mid-page continues right after the last result returned: walking with
    # limit=3 returns every result once, in order, still a page per call.
    calls.clear()
    seen: list[str] = []
    at: str | None = None
    for _ in range(10):
        page = w.results(wid, limit=3, cursor=at)
        seen += [r["key"] for r in page["results"]]
        at = page["next_cursor"]
        if at is None:
            break
    assert seen == [f"g{i}/p" for i in hits] and at is None
    assert {lim for lim, _ in calls} == {MANIFEST_PAGE} and len(calls) <= 4 * 20
    assert w.results(wid, limit=3)["next_cursor"] == str(hits[2] + 1)


def test_results_say_upgrade_when_the_manifest_has_no_results(env: Env) -> None:  # noqa: F811
    """A controller older than the manifest's ``result`` would read as "no results yet"."""
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    w.append(wid, REQ)
    svc = env.fake.service
    svc.register_worker(wid, W1)
    succeed(svc, wid, W1, {"r": b"a"})
    real = env.fake.workload_manifest

    def old(wid: str, **kw: Any) -> dict[str, Any]:
        page = real(wid, **kw)
        page["items"] = [{k: v for k, v in i.items() if k != "result"} for i in page["items"]]
        return page

    env.fake.workload_manifest = old  # type: ignore[method-assign]
    with pytest.raises(LabError, match="lab openshift setup"):
        w.results(wid)


def test_results_refuse_a_name_that_would_leave_the_folder(
        env: Env, tmp_path: Path) -> None:  # noqa: F811
    """The names come from the controller: a ``..`` never writes outside ``--to``."""
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    rows = [{"key": "g1/p1", "group": "g1", "param_id": "p1", "params": {}, "state": "succeeded",
             "result": {"attempt": 1, "files": {"../../escape": sha(b"x")}}}]
    env.fake.workload_manifest = (  # type: ignore[method-assign]
        lambda wid, **kw: {"items": rows, "next_cursor": None})
    with pytest.raises(LabError, match="escape"):
        w.results(wid, to=tmp_path / "out")
    assert not (tmp_path / "escape").exists()
    assert not any(c.startswith("file:") for c in env.fake.calls)


# ------------------------------------------------------------------ C-5: API compatibility


def _writes(w: Any, wid: str) -> list[Any]:
    return [lambda: w.append(wid, {**REQ, "request_id": "r-other"}), lambda: w.seal(wid),
            lambda: w.pause(wid), lambda: w.resume(wid), lambda: w.cancel(wid),
            lambda: w.retry(wid)]


@pytest.mark.parametrize("theirs", ["0.15.1", "0.14.9", "1.0.0", "1.15.2"])
def test_a_write_refuses_an_older_or_other_major_controller(
        env: Env, monkeypatch: pytest.MonkeyPatch, theirs: str) -> None:  # noqa: F811
    monkeypatch.setattr(lab, "__version__", "0.15.2")
    env.fake.version = "0.15.2"
    wid = env.make().create(command="x", resources=RES, max_workers=1)["workload_id"]
    env.fake.version = theirs
    sent = list(env.fake.calls)
    for write in _writes(env.make(), wid):  # a fresh client asks again
        with pytest.raises(LabError) as ei:
            write()
        msg = str(ei.value)
        assert theirs in msg and "0.15.2" in msg and "lab openshift setup" in msg
    assert env.fake.calls == sent  # nothing was sent
    with pytest.raises(LabError, match="lab openshift setup"):
        env.make().create(command="x", resources=RES, max_workers=1)
    assert "bundle" not in env.fake.calls[len(sent):]
    # reads never refuse on version
    reader = env.make()
    assert reader.status(wid)["workload_id"] == wid
    reader.items(wid)
    reader.manifest(wid)
    assert reader.results(wid)["results"] == []


@pytest.mark.parametrize("theirs", ["0.15.2", "0.15.3", "0.16.0"])
def test_a_same_or_newer_controller_within_the_major_is_fine_and_asked_once(
        env: Env, monkeypatch: pytest.MonkeyPatch, theirs: str) -> None:  # noqa: F811
    monkeypatch.setattr(lab, "__version__", "0.15.2")
    env.fake.version = theirs
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    w.append(wid, REQ)
    w.pause(wid)
    w.resume(wid)
    w.seal(wid)
    assert env.fake.health_calls == 1  # once per client, not once per write


@pytest.mark.parametrize("theirs", [None, "0.0.0+unknown", "dev-build"])
def test_an_unreadable_controller_version_never_blocks(
        env: Env,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        theirs: str | None) -> None:
    monkeypatch.setattr(lab, "__version__", "0.15.2")
    env.fake.version = theirs
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    w.append(wid, REQ)
    w.pause(wid)
    err = capsys.readouterr()
    assert err.out == "" and err.err.count("\n") == 1 and str(theirs) in err.err


def test_an_unreadable_client_version_never_blocks(
        env: Env,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(lab, "__version__", "0.0.0+unknown")
    env.fake.version = "0.15.2"
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    w.seal(wid)
    assert capsys.readouterr().err.count("\n") == 1


def test_a_health_check_that_fails_does_not_block_but_its_version_counts(
        env: Env,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(lab, "__version__", "0.15.2")
    env.fake.version = "0.15.2"
    wid = env.make().create(command="x", resources=RES, max_workers=1)["workload_id"]
    capsys.readouterr()
    env.fake.version = ControllerUnavailable("the tunnel broke")
    env.make().pause(wid)  # cannot tell: one line on stderr, and the write goes ahead
    assert "the tunnel broke" in capsys.readouterr().err
    stale = ControllerUnavailable("tick stale")
    setattr(stale, "reply", {"ok": False, "lab_version": "0.14.0"})  # a stale tick's 503 says it
    env.fake.version = stale
    with pytest.raises(LabError, match="0.14.0"):
        env.make().resume(wid)


# ------------------------------------------------------------------ MCP


@pytest.fixture()
def call(env: Env, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    from fastmcp import Client

    from lab import mcp_server
    from lab.backends.local import LocalBackend
    from lab.mcp_server import build_server

    the_lab = Lab(backend=env.backend, repo=env.repo, home=env.home)
    wl = env.make()
    monkeypatch.setattr(Lab, "workloads", property(lambda self: wl))
    monkeypatch.setattr(mcp_server, "default_lab", lambda **kw: the_lab)
    server = build_server(Lab(backend=LocalBackend(home=env.home, repo=env.repo),
                              repo=env.repo, home=env.home))

    def go(tool: str, **args: Any) -> Any:
        async def run_() -> Any:
            async with Client(server) as c:
                return (await c.call_tool(tool, args)).data

        return asyncio.run(run_())

    go.env = env  # type: ignore[attr-defined]
    go.wl = wl  # type: ignore[attr-defined]
    return go


def test_mcp_operator_tools_and_results(call: Any, tmp_path: Path) -> None:
    from fastmcp.exceptions import ToolError

    wid = call("workload_create", command="x", max_workers=2, preflight=False)["workload_id"]
    call("workload_append", workload_id=wid, request=REQ)
    svc = call.env.fake.service
    svc.register_worker(wid, W1)
    succeed(svc, wid, W1, {"r.txt": b"1"})
    assert call("workload_pause", workload_id=wid)["paused"] is True
    assert call("workload_resume", workload_id=wid)["paused"] is False
    assert call("workload_retry", workload_id=wid)["already"] is True
    with pytest.raises(ToolError, match="g9/p1"):
        call("workload_retry", workload_id=wid, items=["g9/p1"])
    got = call("workload_results", workload_id=wid)
    assert [r["key"] for r in got["results"]] == ["g1/p1"] and got["next_cursor"] is None
    to = tmp_path / "mcp-out"
    got = call("workload_results", workload_id=wid, to=str(to))
    assert (to / "g1" / "p1" / "r.txt").read_bytes() == b"1" and got["files_downloaded"] == 1
    assert call("workload_cancel", workload_id=wid)["phase"] == "cancelled"


def test_mcp_results_page_is_small_for_an_agents_context(call: Any) -> None:
    wid = call("workload_create", command="x", max_workers=1, preflight=False)["workload_id"]
    seen: list[int | None] = []
    real = call.wl.results

    def spy(wid: str, **kw: Any) -> Any:
        seen.append(kw.get("limit"))
        return real(wid, **kw)

    call.wl.results = spy
    call("workload_results", workload_id=wid)
    assert seen == [100]


def test_read_only_actions_include_results_and_not_the_controls() -> None:
    assert read_only_key("workload results") is not None
    assert read_only_key("workload_results") is not None
    for a in ("pause", "resume", "cancel", "retry"):
        assert read_only_key(f"workload {a}") is None


# ------------------------------------------------------------------ the manifest's result


def test_manifest_items_carry_the_accepted_attempt_and_its_checksums(tmp_path: Path) -> None:
    s, _, _ = started(tmp_path, {"g1": 1, "g2": 1})
    a = claim(s, WID, W1)
    sums = commit(s, a, {"r.txt": b"x"})
    s.complete(WID, W1, a["lease_id"], sums)
    by = {i["key"]: i for i in s.manifest(WID)["items"]}
    assert by["g1/p0"]["result"] == {"attempt": 1, "files": {"r.txt": sha(b"x")}}
    assert by["g2/p0"]["result"] is None


# ------------------------------------------------------------------ the files route


def _p2r11(tmp_path: Path) -> tuple[WorkloadService, dict[str, Any], dict[str, Any]]:
    """g1/p0's accepted attempt is 1, a lost one whose late result won (P2-R11), while its
    latest, attempt 2, failed after committing files of its own. g2/p0 never succeeded."""
    s, clock, _ = started(tmp_path, {"g1": 1, "g2": 1})
    a = claim(s, WID, W1)
    clock.advance(GONE_LONG_AGO)
    s.tick(WID, clock(), [view(W1)])  # W1's lease expires: attempt 1 is lost
    s.tick(WID, clock(), [view(W1, gone=True)])  # and W1 is reported gone (wrongly)
    b = claim(s, WID, W2)
    assert (b["key"], b["attempt"]) == ("g1/p0", 2)
    commit(s, b, {"r.txt": b"attempt 2"})
    s.fail(WID, W2, b["lease_id"], "boom")
    late = commit(s, a, {"r.txt": b"attempt 1", "sub/deep.txt": b"deep"})
    assert s.complete(WID, W1, a["lease_id"], late)["accepted"] is True
    got = next(i for i in s.manifest(WID)["items"] if i["key"] == "g1/p0")
    assert got["accepted_attempt"] == 1 and got["result"]["attempt"] == 1
    return s, a, b


@pytest.fixture()
def files_rig(tmp_path: Path) -> Iterator[tuple[Any, WorkloadService, Path]]:
    s, _, _ = _p2r11(tmp_path)
    for r in serve(tmp_path, s):
        yield r, s, tmp_path


def _url(rel: str) -> str:
    return f"/v1/workloads/{WID}/files/{rel}"


D1 = item_dir_name("g1/p0")


def test_files_route_serves_the_accepted_attempts_committed_files(files_rig: Any) -> None:
    r, _, _ = files_rig
    got = r.req("GET", _url(f"items/{D1}/attempts/1/committed/r.txt"))
    assert got.status == 200 and got.body == b"attempt 1"
    got = r.req("GET", _url(f"items/{D1}/attempts/1/committed/sub/deep.txt"))
    assert got.status == 200 and got.body == b"deep"


def test_files_route_needs_the_admin_token(files_rig: Any) -> None:
    r, s, _ = files_rig
    path = _url(f"items/{D1}/attempts/1/committed/r.txt")
    assert r.req("GET", path, token=None).status == 401
    assert r.req("GET", path, token=None, worker=s.worker_token(WID)).status == 401


REFUSED = [
    f"items/{D1}/attempts/2/committed/r.txt",  # the latest attempt, but not the accepted one
    f"items/{item_dir_name('g2/p0')}/attempts/1/committed/r.txt",  # never succeeded
    f"items/{D1}/attempts/01/committed/r.txt",  # not the accepted number's spelling
    f"items/{D1}/attempts/1/committed/../../2/committed/r.txt",
    f"items/{D1}/attempts/1/committed/%2e%2e/%2e%2e/2/committed/r.txt",
    f"items/{D1}/attempts/1/committed/..%2F..%2F2%2Fcommitted%2Fr.txt",
    f"items/{D1}/attempts/1/committed/../../../../../workload.json",
    f"items/{D1}/attempts/1/committed",
    f"items/{D1}/attempts/1/committed/",
    f"items/{D1}/attempts/1/committed/sub",  # a directory
    f"items/{D1}/attempts/1/committed/nope.txt",
    f"items/{D1}/attempts/1/result.json",
    f"items/{D1}/checkpoint/x",
    f"items/{D1}/attempts/1/staging/r.txt",
    "items/0000000000000000-g1_p0/attempts/1/committed/r.txt",  # no such item
    "workload.json",
    "worker.token",
    f"groups/{item_dir_name('g1')}/x",
    "items",
    "",
]


def test_files_route_refuses_everything_else_with_404(files_rig: Any) -> None:
    r, _, root = files_rig
    (root / "workloads" / WID / "items" / D1 / "checkpoint").mkdir(parents=True, exist_ok=True)
    (root / "workloads" / WID / "items" / D1 / "checkpoint" / "x").write_text("ckpt")
    stage = root / "workloads" / WID / "items" / D1 / "attempts" / "1" / STAGING
    stage.mkdir(exist_ok=True)
    (stage / "r.txt").write_text("staged")
    wrong = []
    for rel in REFUSED:  # one answer for every refusal: it never says which rule it was
        got = r.req("GET", _url(rel))
        if (got.status, got.body) != (404, b'{"error": "no such file"}'):
            wrong.append((rel, got.status, got.body))
    assert wrong == []


def test_files_route_follows_no_link_out_of_committed(files_rig: Any) -> None:
    r, _, root = files_rig
    wdir = root / "workloads" / WID
    committed = wdir / "items" / D1 / "attempts" / "1" / COMMITTED
    (committed / "leak").symlink_to(wdir / "workload.json")  # planted after acceptance
    (committed / "out").symlink_to(wdir / "items" / D1 / "attempts" / "2" / COMMITTED)
    assert r.req("GET", _url(f"items/{D1}/attempts/1/committed/leak")).status == 404
    assert r.req("GET", _url(f"items/{D1}/attempts/1/committed/out/r.txt")).status == 404
    # committed/ itself swapped for a link (even one that resolves to a real result) is refused
    committed.rename(committed.parent / "elsewhere")
    committed.symlink_to(committed.parent / "elsewhere")
    assert r.req("GET", _url(f"items/{D1}/attempts/1/committed/r.txt")).status == 404


@pytest.mark.parametrize("link", ["attempt", "item", "items"])
def test_files_route_follows_no_link_above_committed(files_rig: Any, link: str) -> None:
    """A linked parent would serve another attempt's files under the accepted one's URL: here
    attempt 1 (accepted) is swapped for a link to attempt 2 (failed, with its own r.txt)."""
    r, _, root = files_rig
    wdir = root / "workloads" / WID
    rel = _url(f"items/{D1}/attempts/1/committed/r.txt")
    if link == "attempt":
        one = wdir / "items" / D1 / "attempts" / "1"
        one.rename(one.parent / "1-moved")
        one.symlink_to(one.parent / "2")
    elif link == "item":  # the item's folder a link to a copy whose attempt 1 is attempt 2
        item = wdir / "items" / D1
        copy = wdir / "items" / "copy"
        item.rename(copy)
        (copy / "attempts" / "1").rename(copy / "attempts" / "1-moved")
        (copy / "attempts" / "2").rename(copy / "attempts" / "1")
        item.symlink_to(copy)
    else:  # the whole items/ folder a link to a copy that resolves inside the workload
        items = wdir / "items"
        items.rename(wdir / "items-real")
        items.symlink_to(wdir / "items-real")
    got = r.req("GET", rel)
    assert (got.status, got.body) == (404, b'{"error": "no such file"}')


def test_files_route_on_a_controller_without_workloads_is_404(tmp_path: Path) -> None:
    for r in serve(tmp_path, None):
        assert r.req("GET", _url(f"items/{D1}/attempts/1/committed/r.txt")).status == 404


# ------------------------------------------------------------------ the client, over the wire


def test_client_operator_calls_and_workload_file_over_the_wire(tmp_path: Path) -> None:
    s, _, _ = _p2r11(tmp_path)
    for r in serve(tmp_path, s):
        port = urllib.parse.urlsplit(r.base).port
        assert port is not None
        cl = ControllerClient(None, "ns", TOKEN, transport=HttpTransport(port))
        dest = tmp_path / "dl" / "r.txt"
        cl.workload_file(WID, f"items/{D1}/attempts/1/{COMMITTED}/r.txt", dest)
        assert dest.read_bytes() == b"attempt 1"
        other = tmp_path / "dl" / "two.txt"
        with pytest.raises(ControllerError) as ei:
            cl.workload_file(WID, f"items/{D1}/attempts/2/{COMMITTED}/r.txt", other)
        assert ei.value.status == 404 and not other.exists()
        assert list((tmp_path / "dl").iterdir()) == [dest]  # no partial file left behind
        assert cl.workload_pause(WID)["paused"] is True
        assert cl.workload_resume(WID)["paused"] is False
        assert cl.workload_retry(WID, None)["already"] is True
        with pytest.raises(ControllerError) as ei:
            cl.workload_retry(WID, ["g9/p0"])
        assert ei.value.status == 400
        assert cl.workload_cancel(WID)["phase"] == "cancelled"


def test_an_older_controller_says_upgrade_for_the_new_calls(tmp_path: Path) -> None:
    cl = ControllerClient(None, "ns", TOKEN, transport=OldController())  # type: ignore[arg-type]
    for go in [lambda: cl.workload_pause(WID), lambda: cl.workload_resume(WID),
               lambda: cl.workload_cancel(WID), lambda: cl.workload_retry(WID, None),
               lambda: cl.workload_file(WID, "items/x/attempts/1/committed/r", tmp_path / "r")]:
        with pytest.raises(WorkloadsUnsupported, match=r"\(lab 0\.14\.0\)"):
            go()
    assert not (tmp_path / "r").exists()
