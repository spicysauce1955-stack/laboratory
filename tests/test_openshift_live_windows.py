"""F8a: the live OpenShift test's windows are long enough for the controller to start a segment
in them. Runs without a cluster: it only imports the live module's constants."""

from __future__ import annotations

import importlib.util
from datetime import timedelta
from pathlib import Path
from types import ModuleType

from lab._util import parse_duration
from lab.openshift.schedule import Schedule


def _live() -> ModuleType:
    path = Path(__file__).parent / "live" / "test_openshift_live.py"
    spec = importlib.util.spec_from_file_location("_openshift_live_constants", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_live_windows_exceed_the_minimum_slice() -> None:
    """Live test 3 failed both tests: 9- and 7-minute windows with a 60 s grace, when nothing
    starts with less than grace + 10 min (11 min) left. The windows are now derived from the
    schedule's own ``min_slice_s``: test 1 >= 14 min, test 2 >= 12 min."""
    live = _live()
    grace = int(parse_duration(live.GRACE) or 0)
    min_slice = timedelta(seconds=Schedule(tz="UTC", ranges=[], gpu_caps={},
                                           grace_s=grace).min_slice_s)
    assert live.MIN_SLICE == min_slice
    assert live.WINDOW_1 >= timedelta(minutes=14) and live.WINDOW_1 > min_slice
    assert live.WINDOW_2 >= timedelta(minutes=12) and live.WINDOW_2 > min_slice


def test_live_cleanup_waits_for_terminal_and_reports_only_this_runs_jobs() -> None:
    """F20: the cleanup waits (one 120 s bound for all) for each submitted job to read terminal
    on the controller before fetch + gc, and reports what gc left of *this run's* jobs only --
    never another project's in the shared namespace."""
    live = _live()
    assert live.CLEANUP_WAIT_S <= 120
    a, b = "20261203-101500-a1b2c3", "20261203-101600-b2c3d4"
    reads = {a: ["running", "running", "cancelled"], b: ["running"] * 100}
    clock = [0.0]

    def sleep(s: float) -> None:
        clock[0] += s

    states = live.wait_terminal([a, b], 120.0, read=lambda j: reads[j].pop(0) if len(
        reads[j]) > 1 else reads[j][0], clock=lambda: clock[0], sleep=sleep)
    assert states == {a: "cancelled", b: "running"} and clock[0] == 120.0

    other = "20261203-090000-0f0f0f"
    out = {"deleted": [a], "failed": [], "freed_bytes": 1,
           "other_projects": [{"job_id": other, "state": "succeeded", "project": "x"}],
           "unattributed": [{"job_id": "20261203-080000-0e0e0e", "state": "failed"}],
           "unfetched": []}
    assert live.cleanup_problems(out, [a], {a: "cancelled"}) == {}
    assert live.cleanup_problems(out, [a, b], states) == {
        "not_deleted": [{"job_id": b, "state": "running"}]}
    out["unfetched"] = [{"job_id": b, "state": "cancelled", "reason": "not fetched"}]
    assert live.cleanup_problems(out, [a, b], states) == {"unfetched": out["unfetched"]}
    assert live.cleanup_problems({"_raw": "boom", "_rc": 1}, [a], {}) == {
        "gc": {"_raw": "boom", "_rc": 1}}
