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
