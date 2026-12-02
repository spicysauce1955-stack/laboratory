from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from lab.openshift.schedule import (
    Schedule,
    WindowRange,
    next_open,
    open_interval,
    parse_caps,
    parse_ranges,
    schedule_from_configmap,
    schedule_to_configmap,
)

BERLIN = ZoneInfo("Europe/Berlin")
UTC = timezone.utc
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def berlin(y: int, mo: int, d: int, h: int, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=BERLIN)


def _night() -> Schedule:
    return Schedule(tz="Europe/Berlin", ranges=parse_ranges("20:00-08:00"), gpu_caps={"H100": 4})


def test_crossing_midnight_contains_both_sides() -> None:
    s = _night()
    assert open_interval(s, berlin(2026, 12, 2, 23, 0)) is not None
    assert open_interval(s, berlin(2026, 12, 3, 7, 59)) is not None
    assert open_interval(s, berlin(2026, 12, 3, 8, 0)) is None  # end-exclusive
    assert open_interval(s, berlin(2026, 12, 2, 19, 59)) is None


def test_close_at_is_next_morning() -> None:
    iv = open_interval(_night(), berlin(2026, 11, 30, 21, 0))  # Monday
    assert iv is not None
    assert iv.close_at == berlin(2026, 12, 1, 8, 0).astimezone(UTC)
    assert iv.open_at == berlin(2026, 11, 30, 20, 0).astimezone(UTC)
    assert iv.close_at.tzinfo is not None and iv.close_at.utcoffset() == timedelta(0)


def test_weekend_merge_stops_at_midnight_without_a_sunday_night_range() -> None:
    # Mon 00:00-08:00 belongs to *Sunday's* 20:00 start, which "mon-fri" does not include.
    s = Schedule(
        tz="Europe/Berlin",
        ranges=parse_ranges("mon-fri 20:00-08:00, sat,sun 00:00-24:00"),
        gpu_caps={"H100": 4},
    )
    iv = open_interval(s, berlin(2026, 12, 4, 21, 0))
    assert iv is not None and iv.close_at == berlin(2026, 12, 7, 0, 0)


def test_adjacent_ranges_merge_across_weekend() -> None:
    s = Schedule(
        tz="Europe/Berlin",
        ranges=parse_ranges("sun,mon-fri 20:00-08:00, sat,sun 00:00-24:00"),
        gpu_caps={"H100": 4},
    )
    iv = open_interval(s, berlin(2026, 12, 4, 21, 0))  # Friday 21:00
    assert iv is not None
    assert iv.close_at == berlin(2026, 12, 7, 8, 0)
    assert iv.open_at == berlin(2026, 12, 4, 20, 0)


def test_dst_spring_forward_gap() -> None:
    s = Schedule(tz="Europe/Berlin", ranges=parse_ranges("02:30-06:00"), gpu_caps={})
    iv = open_interval(s, berlin(2027, 3, 28, 4, 0))
    assert iv is not None
    assert iv.open_at == datetime(2027, 3, 28, 1, 0, tzinfo=UTC)  # 03:00 CEST
    assert iv.close_at == berlin(2027, 3, 28, 6, 0)


def test_dst_fall_back_interval_length() -> None:
    iv = open_interval(_night(), berlin(2026, 10, 24, 21, 0))
    assert iv is not None
    assert iv.close_at - iv.open_at == timedelta(hours=13)


def test_day_filter_uses_start_day() -> None:
    s = Schedule(tz="Europe/Berlin", ranges=parse_ranges("fri 20:00-08:00"), gpu_caps={})
    assert open_interval(s, berlin(2026, 12, 5, 7, 0)) is not None  # Sat morning
    assert open_interval(s, berlin(2026, 12, 5, 21, 0)) is None  # Sat evening
    assert open_interval(s, berlin(2026, 12, 4, 21, 0)) is not None  # Fri evening


def test_next_open_when_closed() -> None:
    nxt = next_open(_night(), berlin(2026, 12, 2, 12, 0))
    assert nxt == berlin(2026, 12, 2, 20, 0).astimezone(UTC)
    # when open now, the next opening is the following evening
    nxt2 = next_open(_night(), berlin(2026, 12, 2, 21, 0))
    assert nxt2 == berlin(2026, 12, 3, 20, 0).astimezone(UTC)


def test_no_ranges_never_open() -> None:
    s = Schedule(tz="UTC", ranges=[], gpu_caps={})
    assert open_interval(s, NOW) is None and next_open(s, NOW) is None


def test_min_slice() -> None:
    assert Schedule(tz="UTC", ranges=[], gpu_caps={}).min_slice_s == 1200


def test_parse_ranges_shapes() -> None:
    r = parse_ranges("mon-fri 20:00-08:00, sat,sun 00:00-24:00")
    assert r[0].days == [0, 1, 2, 3, 4] and r[0].start == time(20) and r[0].end == time(8)
    assert r[1].days == [5, 6]
    assert parse_ranges("22:00-06:00")[0].days is None
    assert parse_ranges("") == []


@pytest.mark.parametrize("bad", ["25:00-08:00", "20:00", "xyz 20:00-08:00", "20:00-20:00",
                                 "00:00-00:00", "sat", "24:00-08:00"])
def test_parse_ranges_rejects_garbage(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_ranges(bad)


def test_window_range_rejects_equal_ends() -> None:
    with pytest.raises(ValueError):
        WindowRange(start=time(5), end=time(5))


def test_parse_caps_rejects_negative_and_garbage() -> None:
    assert parse_caps("h100=4, A100=2") == {"H100": 4, "A100": 2}
    assert parse_caps("H100=0") == {"H100": 0}
    for bad in ("H100=-1", "H100", "H100=x", "=3"):
        with pytest.raises(ValueError):
            parse_caps(bad)


def test_configmap_roundtrip_and_missing_is_none() -> None:
    s = Schedule(
        tz="Europe/Berlin",
        ranges=parse_ranges("mon-fri 20:00-08:00, sat,sun 00:00-24:00"),
        gpu_caps={"H100": 4, "A100": 2},
        grace_s=300,
    )
    back = schedule_from_configmap(schedule_to_configmap(s))
    assert back == s
    assert schedule_from_configmap({}) is None
    assert schedule_from_configmap({"tz": "", "windows": ""}) is None


@pytest.mark.parametrize(
    "text", ["00:00-24:00", "mon-sun 20:00-08:00, mon-sun 08:00-20:00"]
)
def test_always_open_is_not_truncated(text: str) -> None:
    s = Schedule(tz="Europe/Berlin", ranges=parse_ranges(text), gpu_caps={})
    iv = open_interval(s, NOW)
    assert iv is not None and iv.close_at >= NOW + timedelta(days=365)
    assert next_open(s, NOW) is None


def test_dangling_day_item_rejected() -> None:
    with pytest.raises(ValueError):
        parse_ranges("sat, 20:00-08:00")


def test_unknown_tz_rejected() -> None:
    with pytest.raises(ValueError):
        Schedule(tz="Mars/Olympus", ranges=[], gpu_caps={})


def test_open_interval_is_fast() -> None:
    import time as _t

    s = Schedule(
        tz="Europe/Berlin",
        ranges=parse_ranges("mon-fri 20:00-08:00, sat 00:00-24:00, sun 06:00-22:00"),
        gpu_caps={},
    )
    t0 = _t.perf_counter()
    open_interval(s, NOW)
    # A bound on accidental blow-ups (it expands a year of ranges), not a benchmark: a loaded CI
    # machine must not fail it (triage: < 50 ms was flaky).
    assert _t.perf_counter() - t0 < 2.0


# ------------------------------------------------------------------ F8b: windows too short to use


def test_short_ranges_names_each_range_no_job_could_start_in() -> None:
    """F8b: a segment starts only with the minimum slice (grace + 10 min) left. A range shorter
    than that -- unless it merges with a neighbour into a longer interval -- can never run
    anything."""
    from lab.openshift.schedule import short_ranges

    s = Schedule(tz="Europe/Berlin", ranges=parse_ranges("20:00-20:15, 06:00-06:30, 21:00-23:00"),
                 gpu_caps={}, grace_s=600)  # minimum slice 20 min
    assert short_ranges(s, NOW) == ["20:00-20:15"]
    merged = Schedule(tz="UTC", ranges=parse_ranges("20:00-20:15, 20:15-22:00"), gpu_caps={})
    assert short_ranges(merged, NOW) == []  # together one long interval
    weekly = Schedule(tz="UTC", ranges=parse_ranges("sat 10:00-10:05"), gpu_caps={}, grace_s=60)
    assert short_ranges(weekly, NOW) == ["sat 10:00-10:05"]


def test_usable_within_seven_days() -> None:
    from lab.openshift.schedule import usable_within

    week = timedelta(days=7)
    assert usable_within(_night(), NOW, week)
    tiny = Schedule(tz="UTC", ranges=parse_ranges("20:00-20:15"), gpu_caps={}, grace_s=600)
    assert not usable_within(tiny, NOW, week)
    rare = Schedule(tz="UTC", ranges=parse_ranges("sun 00:00-24:00"), gpu_caps={})
    assert usable_within(rare, NOW, week)  # NOW is a Wednesday: Sunday is within the week
    # open now, but too little left of it; the next one is long enough
    late = datetime(2026, 12, 2, 7, 55, tzinfo=UTC)
    assert usable_within(Schedule(tz="UTC", ranges=parse_ranges("20:00-08:00"), gpu_caps={}),
                         late, week)
    assert not usable_within(Schedule(tz="UTC", ranges=parse_ranges("20:00-08:00"),
                                      gpu_caps={}), late, timedelta(hours=1))
