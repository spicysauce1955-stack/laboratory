"""scripts/powchain_report.py on a synthetic live run directory whose live/ files are written by
the lab's own ``LiveRun`` (so the log's shape is the real one), plus a partial run."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from lab.fleet.live import LiveRun, Message

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("powchain_report", REPO / "scripts/powchain_report.py")
assert _spec is not None and _spec.loader is not None
pr = importlib.util.module_from_spec(_spec)
sys.modules["powchain_report"] = pr
_spec.loader.exec_module(pr)

T0 = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
PARAMS = {"difficulty": "10", "groups": "4", "group_size": "100"}


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def referee(state: dict[str, Any] | None, messages: list[dict[str, Any]],
            params: dict[str, str]) -> dict[str, Any]:
    swaps = 0 if state is None else state["swaps"]
    verdicts = []
    accepted = False
    for m in messages:
        kind = m["payload"].get("kind")
        if kind == "good" and not accepted:
            accepted = True
            swaps += 1
            verdicts.append({"verdict": "accepted", "why": "x"})
        else:
            verdicts.append({"verdict": kind if kind in ("stale", "invalid") else "stale",
                             "why": "x"})
    return {"state": {"swaps": swaps}, "public": {"swaps": swaps}, "verdicts": verdicts,
            "done": False, "reason": "", "summary": {}}


def msg(task: str, seq: int, read: float, received: float, kind: str, machine: str = "m01"
        ) -> Message:
    return Message(task_id=task, attempt=1, machine=machine, seq=seq, read_at=at(read),
                   received_at=at(received), payload={"kind": kind})


def machine(key: str, gpu: str, provider: str, dph: float, end_s: float) -> dict[str, Any]:
    return {"key": key, "provider": provider, "gpu_name": gpu, "offer_dph": dph,
            "billed_dph": dph, "rented_at": at(0).isoformat(), "ended_at": at(end_s).isoformat()}


def make_run(root: Path) -> Path:
    run = root / "20261221-120000-abc123"
    (run / "tasks").mkdir(parents=True)
    live = LiveRun.open(run, referee, PARAMS, at(0))  # version 0, published at t=0
    live.state_doc(at(0))
    # solution 1 at t=10: read at 4, loop read at 8; solution 2 at t=40: read 33, loop read 38
    live.deliver([msg("t0", 1, 4, 8, "good"), msg("t1", 1, 5, 8, "stale")], at(10))
    live.state_doc(at(10))
    live.note_seen("m01", [(1, at(13))])  # down 3 s
    live.note_seen("m02", [(1, at(15))])  # down 5 s
    live.deliver([msg("t0", 2, 33, 38, "good"), msg("t1", 2, 34, 38, "invalid")], at(40))
    live.state_doc(at(40))
    live.note_seen("m01", [(2, at(42))])  # down 2 s
    live.note_seen("m02", [(2, at(46))])  # down 6 s
    (run / "manifest.json").write_text(json.dumps({
        "job_id": run.name, "status": "succeeded", "end_reason": "goal reached: x",
        "fleet": {"tasks_total": 2, "tasks_verified": 2, "machines_total": 2, "spent_usd": 0.5,
                  "committed_usd": 0.5,
                  "live": {"version": 2, "messages": 4, "dropped": 0, "done": True,
                           "pass_s": {"n": 3, "median_s": 0.4, "max_s": 0.9},
                           "up_s": {"n": 4, "median_s": 5, "max_s": 6},
                           "down_s": {"n": 4, "median_s": 4, "max_s": 6}}}}))
    att = lambda m, s, e: {"n": 1, "machine_key": m, "started_at": at(s).isoformat(),  # noqa: E731
                           "ended_at": at(e).isoformat(), "outcome": "ok"}
    (run / "fleet_state.json").write_text(json.dumps({
        "machines": {"m01": machine("m01", "RTX 4080", "vast", 0.36, 3600),
                     "m02": machine("m02", "RTX 5080", "runpod", 0.72, 3600)},
        "tasks": {"t0": {"state": "verified", "attempts": [att("m01", 0, 100)]},
                  "t1": {"state": "verified", "attempts": [att("m02", 0, 200)]}}}))
    for tid, tries, rate, sw in (("t0", 4e10, 0.4e9, 12.0), ("t1", 1.2e11, 0.6e9, 14.0)):
        d = run / "tasks" / tid
        d.mkdir()
        (d / "result.json").write_text(json.dumps({
            "tries": tries, "switches": [
                {"swaps": 0, "first_step": 0, "at": T0.timestamp()},
                {"swaps": 1, "first_step": 5, "at": (T0 + timedelta(seconds=sw)).timestamp()}]}))
        (d / "metrics.jsonl").write_text(json.dumps(
            {"name": "tries_per_s", "value": rate, "step": 1}) + "\n")
    return run


def test_computed_figures(tmp_path: Path) -> None:
    rf = pr.RunFiles(make_run(tmp_path))
    assert rf.problems == ["fleet_decisions.jsonl: missing"]
    # verdicts: only call lines are read (seen lines have no verdicts)
    assert dict(pr.verdict_counts(rf)) == {"accepted": 2, "stale": 1, "invalid": 1}
    rows, fleet_rate, per_machine = pr.rate_rows(rf)
    assert per_machine == {"m01": 0.4e9, "m02": 0.6e9} and fleet_rate == pytest.approx(1.0e9)
    by = {(r[0], r[1]): r for r in rows}
    assert by[("vast", "RTX 4080")][3] == "0.400"            # in-task G/s
    assert by[("vast", "RTX 4080")][4] == "0.400"            # 4e10 tries / 100 s
    assert by[("runpod", "RTX 5080")][4] == "0.600"          # 1.2e11 / 200 s
    # $ per 1e12: 0.36 $/h * 100 s / 4e10 tries -> 0.36*100/3600 = 0.01 $ per 4e10 -> 0.25
    assert by[("vast", "RTX 4080")][5] == "0.25"
    rt = pr.roundtrip(rf)
    assert rt["up"] == [6.0, 7.0] and rt["referee"] == [2.0, 2.0]
    assert sorted(rt["down"]) == [2.0, 3.0, 5.0, 6.0]
    assert rt["switch"] == [12.0 - 13.0, 14.0 - 15.0]  # t0 on m01 (v1 seen 13), t1 on m02 (15)
    srows, note = pr.swap_rows(rf, fleet_rate)
    assert note == ""
    # intervals 10 s then 30 s; open before: 4 then 3 -> both in the ">= 1 open" bucket
    assert srows == [[">= 1 open", "2", "20.0", "20.0",
                      f"{(2**10/(1e9*4*100) + 2**10/(1e9*3*100))/2:,.1f}",
                      f"{0.6931471805599453*(2**10/(1e9*4*100) + 2**10/(1e9*3*100))/2:,.1f}"]]


def test_latency_per_provider_and_machine(tmp_path: Path) -> None:
    run = make_run(tmp_path)
    # the helper's msg() defaults every machine to m01; say m02 owns the second message
    log = run / "live" / "log.jsonl"
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    for r in lines:
        if r.get("kind") == "call":
            r["machines"] = ["m01", "m02"]
    log.write_text("\n".join(json.dumps(r) for r in lines) + "\n")
    prows, mrows = pr.latency_rows(pr.RunFiles(run))
    # up: m01 read 4 and 33 -> 6, 7; m02 read 5 and 34 -> 5, 6. down: m01 3, 2; m02 5, 6
    assert prows == [["runpod", "2", "5.500", "6.000", "2", "5.500", "6.000"],
                     ["vast", "2", "6.500", "7.000", "2", "2.500", "3.000"]]
    assert mrows == [["m01", "vast", "2", "6.500", "7.000", "2", "2.500", "3.000"],
                     ["m02", "runpod", "2", "5.500", "6.000", "2", "5.500", "6.000"]]
    text = pr.render(pr.RunFiles(run))
    assert "## Latency per provider" in text and "## Latency per machine" in text


def test_render_names_everything(tmp_path: Path) -> None:
    text = pr.render(pr.RunFiles(make_run(tmp_path)))
    for needle in ("## Swap times", "## Round trip per swap", "## Referee verdicts",
                   "RTX 5080", "| accepted | 2 |", "Outbox pass times", "runpod"):
        assert needle in text


def test_a_partial_run_reports_what_is_missing(tmp_path: Path) -> None:
    run = tmp_path / "20261221-130000-def456"
    run.mkdir()
    (run / "manifest.json").write_text("{not json")
    (run / "live").mkdir()
    (run / "live" / "log.jsonl").write_text('{"kind":"call"}\nnot json\n')
    text = pr.render(pr.RunFiles(run))
    assert "manifest.json: unreadable" in text and "fleet_state.json: missing" in text
    assert "tasks/: missing" in text and "line(s) skipped" in text
    assert pr.main([str(run)]) == 0
    assert pr.main([str(tmp_path / "nope")]) == 2


def test_out_file(tmp_path: Path) -> None:
    out = tmp_path / "sub" / "r.md"
    assert pr.main([str(make_run(tmp_path)), "--out", str(out)]) == 0
    assert out.read_text().startswith("# powchain run report")


# ---- rotate mode ---------------------------------------------------------------------------------

RPARAMS = {"difficulty": "10", "groups": "4", "group_size": "100", "v_mode": "rotate",
           "rotate_s": "30"}


def rotate_referee(state: dict[str, Any] | None, messages: list[dict[str, Any]],
                   params: dict[str, str]) -> dict[str, Any]:
    """Accepts every 'good' claim on a not-yet-solved group in one call (no stale)."""
    solved = [] if state is None else list(state["solved"])
    verdicts = []
    for m in messages:
        kind, grp = m["payload"].get("kind"), m["payload"].get("group")
        if kind == "good" and grp not in solved:
            solved.append(grp)
            verdicts.append({"verdict": "accepted", "why": "x"})
        elif kind == "good":
            verdicts.append({"verdict": "already_solved", "why": "x"})
        else:
            verdicts.append({"verdict": kind, "why": "x"})
    return {"state": {"solved": solved},
            "public": {"mode": "rotate", "solved": len(solved), "solved_hex": "0"},
            "verdicts": verdicts, "done": len(solved) == 4, "reason": "", "summary": {}}


def rmsg(task: str, seq: int, read: float, received: float, kind: str, group: int | None = None
         ) -> Message:
    return Message(task_id=task, attempt=1, machine="m01", seq=seq, read_at=at(read),
                   received_at=at(received), payload={"kind": kind, "group": group})


def make_rotate_run(root: Path, stat: bool = False) -> Path:
    run = root / "20261221-140000-rot111"
    (run / "tasks").mkdir(parents=True)
    live = LiveRun.open(run, rotate_referee, RPARAMS, at(0))
    live.state_doc(at(0))
    # t=10: two groups solved in one call (+ a duplicate); t=40: a third; t=70: the last
    live.deliver([rmsg("t0", 1, 4, 8, "good", 1), rmsg("t1", 1, 5, 8, "good", 2),
                  rmsg("t0", 2, 5, 8, "good", 2), rmsg("t1", 2, 5, 8, "duplicate")], at(10))
    extra = [Message(task_id="t0", attempt=1, machine="m01", seq=9, read_at=at(35),
                     received_at=at(38), payload={"type": "stat", "kind": "ignored",
                                                  "epoch": 7})] if stat else []
    live.deliver([rmsg("t0", 3, 33, 38, "good", 3), rmsg("t1", 3, 34, 38, "invalid"), *extra],
                 at(40))
    live.deliver([rmsg("t0", 4, 60, 65, "good", 4)], at(70))
    (run / "manifest.json").write_text(json.dumps({
        "job_id": run.name, "status": "succeeded", "end_reason": "goal reached: x",
        "fleet": {"tasks_total": 2, "tasks_verified": 2, "machines_total": 1, "spent_usd": 0.5,
                  "committed_usd": 0.5, "live": {"version": 3, "messages": 9 + stat, "dropped": 0,
                                                 "done": True}}}))
    att = {"n": 1, "machine_key": "m01", "started_at": at(0).isoformat(),
           "ended_at": at(100).isoformat(), "outcome": "ok"}
    (run / "fleet_state.json").write_text(json.dumps({
        "machines": {"m01": machine("m01", "RTX 4080", "vast", 0.36, 3600)},
        "tasks": {"t0": {"state": "verified", "attempts": [att]},
                  "t1": {"state": "verified", "attempts": [att]}}}))
    for tid in ("t0", "t1"):
        d = run / "tasks" / tid
        d.mkdir()
        (d / "result.json").write_text(json.dumps({"tries": 5e10, "switches": [
            {"epoch": 5, "first_step": 0, "at": T0.timestamp()}]}))
        (d / "metrics.jsonl").write_text(json.dumps(
            {"name": "tries_per_s", "value": 0.5e9, "step": 1}) + "\n")
    return run


def test_rotate_report_per_solution_figures(tmp_path: Path) -> None:
    rf = pr.RunFiles(make_rotate_run(tmp_path))
    assert pr.run_mode(rf) == "rotate"
    assert dict(pr.verdict_counts(rf)) == {"accepted": 4, "already_solved": 1, "duplicate": 1,
                                           "invalid": 1}
    # every accepted verdict counts, not one per call; the first interval runs from version 0
    sols = pr.accepted_all(rf)
    assert [round((a - T0).total_seconds()) for a, *_ in sols] == [10, 10, 40, 70]
    stats = pr.rotate_stats(rf, fleet_rate=1.0e9)
    assert stats["solutions"] == 4 and stats["intervals"] == [10.0, 0.0, 30.0, 30.0]
    assert stats["messages"] == 9 and stats["messages_per_solution"] == pytest.approx(9 / 4)
    # search-alone expectation: sum over u = 4..1 open groups of 2^D / (rate * u * mean size)
    mbar, rate = 100.0, 1.0e9
    assert stats["expected_total_s"] == pytest.approx(
        sum(2**10 / (rate * u * mbar) for u in (4, 3, 2, 1)))
    assert stats["measured_rate"] == 1.0e9
    assert stats["by_verdict"] == {"already_solved": 1, "duplicate": 1, "invalid": 1}


def test_rotate_report_renders_without_the_chain_round_trip_model(tmp_path: Path) -> None:
    text = pr.render(pr.RunFiles(make_rotate_run(tmp_path)))
    assert "## Solutions (rotate mode)" in text and "messages per solution" in text
    assert "total from search alone" in text and "| already_solved | 1 |" in text
    assert "## Swap times" not in text and "## Round trip per swap" not in text
    # the chain run still renders its own sections
    chain = pr.render(pr.RunFiles(make_run(tmp_path)))
    assert "## Swap times" in chain and "Solutions (rotate mode)" not in chain


def test_stat_lines_are_counted_apart_from_claims(tmp_path: Path) -> None:
    rf = pr.RunFiles(make_rotate_run(tmp_path, stat=True))
    assert pr.stat_count(rf) == 1
    assert "ignored" not in pr.verdict_counts(rf)  # a stat is not a claim the referee ignored
    stats = pr.rotate_stats(rf, fleet_rate=1.0e9)
    assert stats["messages"] == 9 and stats["messages_per_solution"] == pytest.approx(9 / 4)
    assert "Stat lines (ignored by the referee" in pr.render(rf)
