"""Daily GPU windows: parsing, merging and DST-correct interval search. Pure, no I/O.

Semantics match ``lab.scheduler.models.DailyWindow``: tz-aware, may cross midnight, end-exclusive.
A range belongs to the day it *starts* on. ``00:00-24:00`` (all day) is stored as
``start == end == 00:00``; any other range needs ``start != end``. A range whose end is
``<= start`` runs into the next day, so the all-day form is exactly 24h.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from pydantic import BaseModel, field_validator, model_validator

from lab.openshift.gpus import cap_key

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_LOOKBACK_DAYS = 8
HORIZON_DAYS = 366  # lookahead; an interval open at this edge is clamped to it
_MIDNIGHT = time(0, 0)


class WindowRange(BaseModel):
    start: time
    end: time
    days: list[int] | None = None  # 0=Mon; the day the range *starts* on

    @model_validator(mode="after")
    def _check(self) -> WindowRange:
        if self.start == self.end and self.start != _MIDNIGHT:
            raise ValueError("window start and end must differ (use 00:00-24:00 for all day)")
        if self.days is not None and any(not 0 <= d <= 6 for d in self.days):
            raise ValueError("days must be in 0..6")
        return self


class Schedule(BaseModel):
    tz: str
    ranges: list[WindowRange]
    gpu_caps: dict[str, int]
    grace_s: int = 600

    @field_validator("tz")
    @classmethod
    def _check_tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ValueError, KeyError, OSError):
            raise ValueError(f"unknown IANA timezone {v!r}") from None
        return v

    @property
    def min_slice_s(self) -> int:
        return self.grace_s + 600


class Interval(NamedTuple):
    open_at: datetime  # UTC
    close_at: datetime  # UTC


# ---------------------------------------------------------------- parsing

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_RANGE_RE = re.compile(r"^(?:(?P<days>[a-z][a-z\-]*)\s+)?(?P<t>\d{1,2}:\d{2}-\d{1,2}:\d{2})$")


def _parse_time(text: str, *, allow_24: bool) -> time:
    m = _TIME_RE.match(text)
    if not m:
        raise ValueError(f"bad time {text!r}; expected HH:MM")
    h, mi = int(m.group(1)), int(m.group(2))
    if h == 24 and mi == 0 and allow_24:
        return _MIDNIGHT
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError(f"bad time {text!r}")
    return time(h, mi)


def _day_index(name: str) -> int:
    if name not in _DAYS:
        raise ValueError(f"unknown day {name!r}; use mon..sun")
    return _DAYS.index(name)


def _parse_days(spec: str) -> list[int]:
    if "-" in spec:
        a, _, b = spec.partition("-")
        i, j = _day_index(a), _day_index(b)
        return [(i + k) % 7 for k in range(((j - i) % 7) + 1)]
    return [_day_index(spec)]


def parse_ranges(text: str) -> list[WindowRange]:
    """``"mon-fri 20:00-08:00, sat,sun 00:00-24:00"`` -> ranges. Blank -> ``[]``."""
    out: list[WindowRange] = []
    pending: list[int] = []
    for raw in text.split(","):
        tok = raw.strip().lower()
        if not tok:
            continue
        m = _RANGE_RE.match(tok)
        if m is None:
            if re.fullmatch(r"[a-z][a-z\-]*", tok):  # a day list item, e.g. the "sat" of "sat,sun"
                pending.extend(_parse_days(tok))
                continue
            raise ValueError(f"bad window item {raw.strip()!r}")
        if pending and not m["days"]:
            raise ValueError("day list without a time range")
        days = pending + (_parse_days(m["days"]) if m["days"] else [])
        pending = []
        a, _, b = m["t"].partition("-")
        start = _parse_time(a, allow_24=False)
        end = _parse_time(b, allow_24=True)
        if start == end and not (b == "24:00" and start == _MIDNIGHT):
            raise ValueError(f"window {m['t']!r}: start and end must differ")
        out.append(WindowRange(start=start, end=end, days=sorted(set(days)) or None))
    if pending:
        raise ValueError("day list without a time range")
    return out


def parse_caps(text: str) -> dict[str, int]:
    """``"H100=4,A100=2"`` -> ``{"H100": 4, "A100": 2}`` (keys upper-cased, counts >= 0)."""
    caps: dict[str, int] = {}
    for raw in text.split(","):
        item = raw.strip()
        if not item:
            continue
        key, eq, val = item.partition("=")
        key = cap_key(key)
        if not eq or not key:
            raise ValueError(f"bad GPU cap {item!r}; expected NAME=COUNT")
        try:
            n = int(val.strip())
        except ValueError:
            raise ValueError(f"bad GPU cap count in {item!r}") from None
        if n < 0:
            raise ValueError(f"GPU cap for {key} must be >= 0")
        caps[key] = n
    return caps


# ---------------------------------------------------------------- expansion


def _local_to_utc(naive: datetime, tz: ZoneInfo) -> datetime:
    """Wall time -> UTC. Ambiguous (fall-back) takes the first; a gap moves to its end."""
    dt = naive.replace(tzinfo=tz, fold=0)
    utc = dt.astimezone(UTC)
    if utc.astimezone(tz).replace(tzinfo=None) == naive:
        return utc
    # In a gap: fold=0 uses the pre-transition offset, fold=1 the post one. The first valid
    # instant is the transition between the two; bisect on whole seconds.
    lo = naive.replace(tzinfo=tz, fold=1).astimezone(UTC)  # before the transition
    hi = utc  # after it
    after = hi.astimezone(tz).utcoffset()
    while (hi - lo).total_seconds() > 1:
        mid = lo + (hi - lo) / 2
        mid = mid.replace(microsecond=0)
        if mid <= lo:
            break
        if mid.astimezone(tz).utcoffset() == after:
            hi = mid
        else:
            lo = mid
    return hi


def _expand(s: Schedule, now: datetime) -> list[Interval]:
    tz = ZoneInfo(s.tz)
    today: date = now.astimezone(tz).date()
    edge = _local_to_utc(datetime.combine(today + timedelta(days=HORIZON_DAYS + 1), _MIDNIGHT), tz)
    ivs: list[Interval] = []
    for off in range(-_LOOKBACK_DAYS, HORIZON_DAYS + 1):
        d = today + timedelta(days=off)
        for r in s.ranges:
            if r.days is not None and d.weekday() not in r.days:
                continue
            end_day = d + timedelta(days=1) if r.end <= r.start else d
            ivs.append(
                Interval(
                    _local_to_utc(datetime.combine(d, r.start), tz),
                    min(_local_to_utc(datetime.combine(end_day, r.end), tz), edge),
                )
            )
    return ivs


def _merged(s: Schedule, now: datetime) -> list[Interval]:
    ivs = sorted(i for i in _expand(s, now) if i.close_at > i.open_at)
    merged: list[Interval] = []
    for iv in ivs:
        if merged and iv.open_at <= merged[-1].close_at:
            if iv.close_at > merged[-1].close_at:
                merged[-1] = Interval(merged[-1].open_at, iv.close_at)
        else:
            merged.append(iv)
    return merged


def open_interval(s: Schedule, now: datetime) -> Interval | None:
    """The merged interval containing ``now`` (open_at <= now < close_at), else None.

    Ranges are expanded over 8 days back and ``HORIZON_DAYS`` ahead. ``close_at`` is always a
    finite datetime: for a continuously-open schedule it is the lookahead edge (~a year out),
    not a real closing time.
    """
    if now.tzinfo is None:
        raise ValueError("open_interval requires a tz-aware datetime")
    for iv in _merged(s, now):
        if iv.open_at <= now < iv.close_at:
            return iv
    return None


def next_open(s: Schedule, now: datetime) -> datetime | None:
    """The first opening strictly after ``now``.

    ``None`` means no opening within the horizon: no ranges at all, or continuously open.
    """
    if now.tzinfo is None:
        raise ValueError("next_open requires a tz-aware datetime")
    for iv in _merged(s, now):
        if iv.open_at > now:
            return iv.open_at
    return None


def _range_occurrences(s: Schedule, r: WindowRange, now: datetime, days: int) -> list[datetime]:
    """The UTC starts of ``r`` on the ``days`` local days from ``now``'s."""
    tz = ZoneInfo(s.tz)
    today = now.astimezone(tz).date()
    out: list[datetime] = []
    for off in range(days):
        d = today + timedelta(days=off)
        if r.days is None or d.weekday() in r.days:
            out.append(_local_to_utc(datetime.combine(d, r.start), tz))
    return out


def short_ranges(s: Schedule, now: datetime) -> list[str]:
    """The ranges (as ``window set`` reads them) in which no segment could ever start: every
    occurrence in the next week lies in a merged interval shorter than ``s.min_slice_s`` (the
    controller starts nothing with less left). A short range that merges with a neighbour into
    a long enough interval is fine (F8b)."""
    merged = _merged(s, now)
    out: list[str] = []
    for r in s.ranges:
        usable = False
        for start in _range_occurrences(s, r, now, 8):
            iv = next((i for i in merged if i.open_at <= start < i.close_at), None)
            if iv is not None and (iv.close_at - iv.open_at).total_seconds() >= s.min_slice_s:
                usable = True
                break
        if not usable:
            out.append(_format_range(r))
    return out


def usable_within(s: Schedule, now: datetime, horizon: timedelta) -> bool:
    """Whether some window from ``now`` to ``now + horizon`` lets a segment start: one open now
    with at least ``s.min_slice_s`` left, or one opening in the horizon at least that long."""
    end = now + horizon
    for iv in _merged(s, now):
        if iv.close_at <= now or iv.open_at >= end:
            continue
        left_from = max(iv.open_at, now)
        if (iv.close_at - left_from).total_seconds() >= s.min_slice_s:
            return True
    return False


# ---------------------------------------------------------------- configmap


def _format_range(r: WindowRange) -> str:
    end = "24:00" if r.start == r.end else r.end.strftime("%H:%M")
    body = f"{r.start.strftime('%H:%M')}-{end}"
    if r.days is None:
        return body
    return f"{','.join(_DAYS[d] for d in r.days)} {body}"


def schedule_to_configmap(s: Schedule) -> dict[str, str]:
    return {
        "tz": s.tz,
        "windows": ", ".join(_format_range(r) for r in s.ranges),
        "gpu_caps": ",".join(f"{k}={v}" for k, v in s.gpu_caps.items()),
        "grace_s": str(s.grace_s),
    }


def schedule_from_configmap(data: dict[str, str]) -> Schedule | None:
    """A missing or empty ConfigMap is ``None``, which means "never open"."""
    if not data or not data.get("tz", "").strip():
        return None
    return Schedule(
        tz=data["tz"].strip(),
        ranges=parse_ranges(data.get("windows", "")),
        gpu_caps=parse_caps(data.get("gpu_caps", "")),
        grace_s=int(data.get("grace_s") or 600),
    )
