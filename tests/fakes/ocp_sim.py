"""A simulated OpenShift cluster for stress soaks: the real :class:`~lab.openshift.controller.
Controller` and :class:`~lab.openshift.state.VolumeStore` against :class:`~fakes.fake_kube.FakeKube`,
with a simulated pod wrapper on a simulated clock, and invariants checked after every tick against
an independent window oracle (:func:`oracle_open`, which never imports ``lab.openshift.schedule``).

**Time.** The sim's clock is *true* time: the pods' and the API server's. Every ``step_s`` the pods
move on; every ``tick_s`` the controller ticks with ``now`` = true time + its clock offset
(:attr:`Faults.clock_steps`). Its monotonic clock advances with every step and with every ``sleep``
it asks for (a release wait), and the pods move on during such a sleep -- so no wait can spin over
a frozen clock. The controller runs with the product's own release waits (``release_wait_s``,
``release_poll_s``: :class:`Controller`'s defaults), not the unit tests' zeros, so a close's
first releases really wait and share their budget; ``controller_kw`` overrides them.

**Pods** (:class:`Behavior`) do what :mod:`lab.openshift.wrapper` would: a segment Job's pod runs
from the step after its create (unless it never schedules), reads ``checkpoint/progress``, and
ends on its own (its work is done, ``fails``/``oom`` midway) or by the stop, which begins at
``LAB_WINDOW_CLOSE_AT - grace`` or at the SIGTERM of a delete or of the Job's deadline. A
cooperative pod (also ``fails``/``oom`` before midway) saves within ``save_s`` and records
``paused``/75; an uncooperative one ignores it all and is SIGKILLed by the wrapper
(:func:`~lab.openshift.wrapper.stop_signal_times`) with an unsaved ``paused``/137. An OOM kill
writes no record (cgroup v2 takes the wrapper too). A deleted Job's pod goes once it has exited
(at once when it was pending); a Job past its deadline loses its pods the same way.

**Invariants** (:attr:`SimCluster.violations`): ``cap`` after every tick and at every create,
``no_stray`` after every tick, ``window`` at every create, ``terminal_stable`` and
``one_release`` at every record write.
:meth:`SimCluster.final_violations` adds ``outcome``, ``release``, ``alarm`` (no
``LabGpuReleaseUnconfirmed`` for a job whose deletes were never refused: a transient delete error
-- :attr:`Faults.delete_error_rate` -- is not one, R10) and ``progress``.
"""

from __future__ import annotations

import functools
import inspect
import math
import random
import re
import tempfile
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fakes.fake_kube import FakeKube
from fakes.ocp_world import PROJECT, World, make_world, record_segment

import lab.openshift.schedule as schedule_mod
from lab.models import JobState
from lab.openshift.controller import UNCONFIRMED_EVENT, Controller
from lab.openshift.gpus import FAMILY_PRODUCTS, GpuChoice, cap_key
from lab.openshift.kube import JobPhase, KJob, KPod, KubeError
from lab.openshift.objects import OcpJobSpec
from lab.openshift.state import JOB_ID_RE, TERMINAL, JobRecord, VolumeStore
from lab.openshift.wrapper import PAUSED_EXIT_CODE, RECORD_LOG_PREFIX, RECORDS_FILE, \
    stop_signal_times

Kind = Literal["cooperative", "uncooperative", "fails", "oom", "never_schedules"]
#: What the scheduler says about a pod no node can take now (not definitive: it waits).
INSUFFICIENT = "0/4 nodes are available: 4 Insufficient nvidia.com/gpu."
DEFAULT_EXPIRES = timedelta(days=7)  # the backend's --expires default
SIGKILLED = 137  # 128 + SIGKILL: the entrypoint's status after the wrapper's (or the kernel's) kill
_MERGED = schedule_mod._merged
#: The product's release waits (:class:`Controller`'s own defaults; ``make_world`` zeroes them).
PRODUCT_RELEASE_KW: dict[str, Any] = {
    name: inspect.signature(Controller.__init__).parameters[name].default
    for name in ("release_wait_s", "release_poll_s")
}


@dataclass(frozen=True)
class Behavior:
    kind: Kind
    work_s: float  # seconds of work to finish (``fails``/``oom`` end at half of it)
    save_s: float = 5.0  # how long a save takes once the stop begins


@dataclass
class Faults:
    api_error_rate: float = 0.0  # pods/list/configmap reads raise a retryable KubeError
    lost_create_reply_rate: float = 0.0  # a create is stored, then its reply is lost
    stale_record_reads: int = 0  # a new segments.jsonl line is invisible this many reads (EFS)
    delete_refusals: frozenset[str] = frozenset()  # job ids whose deletes get a definitive 403
    #: A delete answers a transient error: a 503 (nothing done) or no answer at all (done, the
    #: reply lost), half each. Transient by construction: never twice running on one Job, so it
    #: may never raise the alarm (the ``alarm`` invariant). Drawn from its own seeded stream, so
    #: the other faults' draws are unchanged.
    delete_error_rate: float = 0.0
    restart_at: tuple[datetime, ...] = ()  # a fresh Controller (in-memory state lost) from then on
    clock_steps: tuple[tuple[datetime, float], ...] = ()  # (t, s): from t, `now` is s off


@dataclass(frozen=True)
class Violation:
    at: datetime
    invariant: str
    job_id: str | None
    detail: str


def sim_job_id(start: datetime, n: int) -> str:
    """The id of the ``n``-th job (from 1) a :class:`SimCluster` started at ``start`` submits:
    known in advance, so a :class:`Faults` can name it."""
    return f"{start.astimezone(UTC):%Y%m%d-%H%M%S}-{n:06x}"


# ---------------------------------------------------------------------------- the window oracle

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_ITEM = re.compile(r"^(?:(?P<days>[a-z][a-z-]*)\s+)?(?P<h1>\d{1,2}):(?P<m1>\d{2})-"
                   r"(?P<h2>\d{1,2}):(?P<m2>\d{2})$")


def _day_set(spec: str) -> list[int]:
    first, _, last = spec.partition("-")
    a = _DAYS.index(first)
    b = _DAYS.index(last) if last else a
    return [(a + k) % 7 for k in range((b - a) % 7 + 1)]


@functools.lru_cache(maxsize=64)
def _ranges(windows: str) -> tuple[tuple[frozenset[int] | None, int, int], ...]:
    """``"mon-fri 20:00-08:00, sat,sun 00:00-24:00"`` -> ``(days or None, start min, end min)``;
    a bare day name (the ``sat`` of ``sat,sun``) carries on to the next item."""
    out: list[tuple[frozenset[int] | None, int, int]] = []
    carried: list[int] = []
    for raw in windows.lower().split(","):
        item = raw.strip()
        if not item:
            continue
        m = _ITEM.match(item)
        if m is None:
            carried += _day_set(item)
            continue
        days = carried + (_day_set(m["days"]) if m["days"] else [])
        carried = []
        start = int(m["h1"]) * 60 + int(m["m1"])
        end = int(m["h2"]) * 60 + int(m["m2"])  # 24:00 is 1440
        out.append((frozenset(days) if days else None, start, end))
    return tuple(out)


def _wall_to_utc(day: date, minutes: int, tz: ZoneInfo) -> datetime:
    """A local wall time as an instant, by the schedule's documented DST rule: an ambiguous
    (fall-back) wall time is its first occurrence; one in a spring-forward gap is the gap's end."""
    naive = datetime(day.year, day.month, day.day) + timedelta(minutes=minutes)
    first = naive.replace(tzinfo=tz, fold=0).astimezone(UTC)  # fold=0: the first occurrence
    if first.astimezone(tz).replace(tzinfo=None) == naive:
        return first
    # In a gap (no such wall time): fold=1 reads it with the offset from after the transition,
    # which lands before it; walk on to the transition itself, where the wall clock resumes.
    t = naive.replace(tzinfo=tz, fold=1).astimezone(UTC)
    after = first.astimezone(tz).utcoffset()
    while t.astimezone(tz).utcoffset() != after:
        t += timedelta(minutes=1)
    return t


def _intervals(schedule: dict[str, str], first: date, last: date) -> list[tuple[datetime, datetime]]:
    """Each range's ``[open, close)`` for the local start days ``first..last``: a range belongs
    to the day it starts and runs into the next when it ends at or before its start."""
    tz = ZoneInfo(schedule["tz"].strip())
    out = []
    day = first
    while day <= last:
        for days, start, end in _ranges(schedule.get("windows", "")):
            if days is not None and day.weekday() not in days:
                continue
            end_day = day if end > start else day + timedelta(days=1)
            opened, closed = _wall_to_utc(day, start, tz), _wall_to_utc(end_day, end, tz)
            if closed > opened:
                out.append((opened, closed))
        day += timedelta(days=1)
    return sorted(out)


def _local_day(schedule: dict[str, str], t: datetime) -> date:
    return t.astimezone(ZoneInfo(schedule["tz"].strip())).date()


def oracle_open(schedule: dict[str, str], t: datetime) -> bool:
    """Whether the ``lab-schedule`` data ``schedule`` is open at ``t``."""
    day = _local_day(schedule, t)
    return any(o <= t < c for o, c in _intervals(schedule, day - timedelta(days=1), day))


def open_stretches(schedule: dict[str, str], since: datetime,
                   until: datetime) -> list[tuple[datetime, datetime]]:
    """The schedule's open time between ``since`` and ``until`` as merged ``[open, close)``
    stretches (ranges that overlap or touch are one stretch), unclipped -- unless one began more
    than 3 days before ``since`` (a weekend-long one does not)."""
    merged: list[tuple[datetime, datetime]] = []
    first = _local_day(schedule, since) - timedelta(days=3)
    for o, c in _intervals(schedule, first, _local_day(schedule, until) + timedelta(days=1)):
        if merged and o <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], c))
        else:
            merged.append((o, c))
    return [(o, c) for o, c in merged if c > since and o < until]


def oracle_close(schedule: dict[str, str], t: datetime) -> datetime | None:
    """When the window open at ``t`` closes; ``None`` when it is closed at ``t``, or open for
    longer than the oracle looks ahead (10 days)."""
    horizon = t + timedelta(days=10)
    for o, c in open_stretches(schedule, t, horizon):
        if o <= t < c:
            return c if c < horizon else None
    return None


def _caps(schedule: dict[str, str]) -> dict[str, int]:
    caps: dict[str, int] = {}
    for item in schedule.get("gpu_caps", "").split(","):
        key, _, value = item.partition("=")
        if key.strip():
            caps[key.strip().upper()] = int(value)
    return caps


# ---------------------------------------------------------------------------- the simulation


@dataclass
class SimJob:
    """What the sim knows of one submitted job (read only, for tests)."""

    job_id: str
    behavior: Behavior
    gpus: int
    model: str
    expires_at: datetime
    saved: float = 0.0  # the progress last written to checkpoint/progress
    starts: list[float] = field(default_factory=list)  # progress read at each segment's start
    regressions: list[tuple[int, float, float]] = field(default_factory=list)  # seg, read, saved
    natural: tuple[JobState, str] | None = None  # how its pods ended it (an end_reason regex)
    natural_at: datetime | None = None
    cancelled_at: datetime | None = None
    cancel_effective_at: datetime | None = None  # the end of the first tick that acted on it
    terminal: tuple[JobState, str | None] | None = None  # the first terminal record written
    segments: dict[int, str] = field(default_factory=dict)  # segment -> its Job's name
    created: dict[int, datetime] = field(default_factory=dict)  # segment -> its Job's create
    bad_release_reported: bool = False


@dataclass(frozen=True)
class _End:
    at: datetime
    outcome: Literal["finished", "paused", "oom"]
    rc: int | None  # the entrypoint's exit status; None: the stop came before it started
    saved: bool
    progress: float  # work done by ``at`` (what it saved, when ``saved``)


@dataclass
class _Pod:
    job: SimJob
    name: str  # its Job's
    pod: str
    segment: int
    close_at: datetime
    grace_s: float
    created_at: datetime
    deadline_at: datetime | None
    state: Literal["pending", "running", "exited", "gone"] = "pending"
    run_from: datetime = datetime.min.replace(tzinfo=UTC)
    progress0: float = 0.0
    term_at: datetime | None = None  # SIGTERM: its Job deleted, or past its deadline
    end: _End | None = None  # planned while it runs

    def plan(self) -> _End:
        b = self.job.behavior
        due = self.close_at - timedelta(seconds=self.grace_s)
        stop = due if self.term_at is None else min(due, self.term_at)
        if stop <= self.run_from:  # the stop began first: the wrapper never starts it
            return _End(self.run_from, "paused", None, False, self.progress0)
        goal = b.work_s if b.kind in ("cooperative", "uncooperative") else b.work_s / 2
        natural = self.run_from + timedelta(seconds=max(0.0, goal - self.progress0))

        def done(t: datetime) -> float:
            return self.progress0 + (t - self.run_from).total_seconds()

        if natural <= stop:
            if b.kind == "oom":
                return _End(natural, "oom", SIGKILLED, False, done(natural))
            return _End(natural, "finished", 1 if b.kind == "fails" else 0, False, done(natural))
        stop_end = (self.close_at if self.term_at is None
                    else min(self.close_at, self.term_at + timedelta(seconds=self.grace_s)))
        term, kill = (datetime.fromtimestamp(x, UTC)
                      for x in stop_signal_times(stop.timestamp(), stop_end.timestamp()))
        if b.kind == "uncooperative":
            if natural <= term:  # only the stop file had come: a finished run
                return _End(natural, "finished", 0, False, done(natural))
            if natural < kill:  # an rc 0 after the stop's SIGTERM is a pause (partial results)
                return _End(natural, "paused", 0, False, done(natural))
            return _End(kill, "paused", SIGKILLED, False, done(kill))
        saved_at = stop + timedelta(seconds=b.save_s)
        if saved_at < kill:
            return _End(saved_at, "paused", PAUSED_EXIT_CODE, True, done(stop))
        return _End(kill, "paused", SIGKILLED, False, done(stop))


class SimStore(VolumeStore):
    """The volume, observed: every record the controller writes is checked as it is written, and
    a new ``segments.jsonl`` line can stay invisible to the controller for a few reads (EFS)."""

    def __init__(self, root: Path, sim: SimCluster) -> None:
        super().__init__(root)
        self._sim = sim
        self._hidden: dict[str, list[int]] = {}  # job id -> reads left, one per newest line

    def hide_new_line(self, job_id: str, reads: int) -> None:
        if reads > 0:
            self._hidden.setdefault(job_id, []).append(reads)

    def segments(self, job_id: str) -> list[dict[str, Any]]:
        lines = super().segments(job_id)
        left = self._hidden.get(job_id)
        if not left:
            return lines
        self._hidden[job_id] = [n - 1 for n in left if n > 1]
        return lines[:max(0, len(lines) - len(left))]  # the newest lines are the hidden ones

    def write_record(self, rec: JobRecord) -> None:
        super().write_record(rec)
        self._sim._on_record(rec)


@dataclass
class SimKube(FakeKube):
    """:class:`FakeKube` with the sim's faults on the controller's calls, and hooks that let the
    simulated pods follow their Jobs' creates and deletes."""

    sim: SimCluster | None = field(default=None, repr=False, compare=False)
    failed_reads: set[str] = field(default_factory=set)  # ConfigMaps unreadable this tick
    api_errors: int = 0  # simulated API errors raised so far
    lost_replies: int = 0  # creates stored whose reply was then lost
    #: transient delete errors raised so far, by kind (``unavailable``: a 503; ``timeout``), and
    #: those on Jobs of jobs whose deletes are not refused (what the ``alarm`` invariant is about)
    delete_faults: dict[str, int] = field(default_factory=dict)
    delete_faults_unrefused: int = 0
    _delete_faulted: set[str] = field(default_factory=set)  # Jobs whose last delete faulted

    def _flaky(self, what: str) -> None:
        sim = self.sim
        if (sim is not None and sim._ticking and sim.faults.api_error_rate > 0
                and sim.rng.random() < sim.faults.api_error_rate):
            self.api_errors += 1
            raise KubeError(503, f"simulated API error ({what})")

    def list_lab_jobs(self) -> list[KJob]:
        self._flaky("list jobs")
        return super().list_lab_jobs()

    def pods_for(self, job_name: str) -> list[KPod]:
        self._flaky(f"pods of {job_name}")
        return super().pods_for(job_name)

    def read_configmap(self, name: str) -> dict[str, str] | None:
        try:
            self._flaky(f"configmap {name}")
        except KubeError:
            self.failed_reads.add(name)
            raise
        return super().read_configmap(name)

    def create_job(self, manifest: dict[str, Any]) -> None:
        sim = self.sim
        name = manifest["metadata"]["name"]
        jid = (manifest["metadata"].get("labels") or {}).get("lab-job-id", "")
        existed = name in self.jobs
        lost = (sim is not None and sim._ticking and sim.faults.lost_create_reply_rate > 0
                and sim.rng.random() < sim.faults.lost_create_reply_rate
                and jid not in self.create_then_raise)
        if lost:
            self.lost_replies += 1
            self.create_then_raise.add(jid)
        try:
            super().create_job(manifest)
        finally:
            if lost:
                self.create_then_raise.discard(jid)
            if sim is not None and not existed and name in self.jobs:
                sim._on_created(name, manifest)

    def _delete_fault(self, name: str) -> str | None:
        """This delete's transient error (:attr:`Faults.delete_error_rate`), if any."""
        sim = self.sim
        if sim is None or not sim._ticking or sim.faults.delete_error_rate <= 0:
            return None
        if name in self._delete_faulted:  # transient: the next delete of this Job goes through
            self._delete_faulted.discard(name)
            return None
        if sim.delete_rng.random() >= sim.faults.delete_error_rate:
            return None
        kind = "unavailable" if sim.delete_rng.random() < 0.5 else "timeout"
        self._delete_faulted.add(name)
        self.delete_faults[kind] = self.delete_faults.get(kind, 0) + 1
        job = self.jobs.get(name)
        if job is None or job.labels.get("lab-job-id") not in sim.faults.delete_refusals:
            self.delete_faults_unrefused += 1
        return kind

    def delete_job(self, name: str) -> None:
        fault = self._delete_fault(name)
        if fault == "unavailable":  # refused before anything was done
            self.deleted.append(name)
            self.history.append(("delete", name))
            raise KubeError(503, f"simulated transient error (delete {name}): service unavailable")
        if fault is None:
            self._delete(name)
            return
        try:
            self._delete(name)  # done (or answered 403/404) -- but the client never hears it
        except KubeError:
            pass
        raise KubeError(None, f"simulated timeout (delete {name}): no answer")

    def _delete(self, name: str) -> None:
        sim = self.sim
        job = self.jobs.get(name)
        p = None if sim is None else sim._live.get(name)
        if sim is not None and job is not None:
            if job.labels.get("lab-job-id") in sim.faults.delete_refusals:
                self.delete_errors.setdefault(
                    name, KubeError(403, f'jobs.batch "{name}" is forbidden (simulated)'))
            if p is not None and name not in self.delete_errors:
                sim._catch_up(p)
                if p.state == "running":  # it saves (or is killed) before its pod goes
                    self.linger(name)
                    if p.term_at is None:
                        p.term_at = sim._instant()
                        p.end = p.plan()
        super().delete_job(name)
        if sim is not None and p is not None and name not in self.jobs:
            p.state = "gone"
            sim._live.pop(name, None)


class SimCluster:
    def __init__(self, root: Path, schedule: dict[str, str], *, start: datetime, seed: int,
                 faults: Faults | None = None, controller_kw: dict[str, Any] | None = None,
                 fast_schedule: bool = True) -> None:
        self.root = root
        self.schedule = dict(schedule)
        self.start = self.now = start.astimezone(UTC)
        self.faults = faults if faults is not None else Faults()
        self.rng = random.Random(seed)
        self.delete_rng = random.Random(f"sim-delete-faults-{seed}")  # Faults.delete_error_rate
        self.caps = _caps(self.schedule)
        self.min_slice_s = int(self.schedule.get("grace_s") or 600) + 600
        # For every (re)created Controller, over the product's release waits.
        self.controller_kw = {**PRODUCT_RELEASE_KW, **(controller_kw or {})}
        self.slept_s = 0.0  # the controller's sleeps (release waits), summed
        self.sleeps = 0
        # The controller re-expands ~375 days of windows twice a tick: most of a simulated tick's
        # cost. That expansion depends on the schedule and the local date only, so during a tick
        # it is memoised exactly (a cost measurement passes False to see the real one).
        self.fast_schedule = fast_schedule
        self._merged_memo: dict[tuple[str, date], list[schedule_mod.Interval]] = {}
        self.violations: list[Violation] = []
        self.jobs: dict[str, SimJob] = {}
        self.restarts = 0
        self.clock_steps = 0  # Faults.clock_steps applied so far
        self.store = SimStore(root / "lab-data", self)
        self.kube = SimKube(configmaps={"lab-schedule": dict(schedule), "lab-cancel": {}})
        self.kube.sim = self
        self._live: dict[str, _Pod] = {}  # Job name -> its pod, until the pod is gone
        self._gpus: dict[str, tuple[str, int]] = {}  # Job name -> (model, GPUs per pod)
        self._mono = 1000.0
        self._ticking = False
        self._tick_true = self._tick_ctl = self.now
        self._tick_mono = self._mono
        self._pod_clock = self.now
        self._next_tick = self.now
        self._offset = 0.0
        self._restarts = sorted(t.astimezone(UTC) for t in self.faults.restart_at)
        self._steps = sorted((t.astimezone(UTC), s) for t, s in self.faults.clock_steps)
        self._over_cap: set[str] = set()
        self._reported: set[tuple[str, str]] = set()
        self.world = self._new_world()

    @property
    def controller(self) -> Controller:
        return self.world.c

    def _new_world(self) -> World:
        return make_world(self.root, self.kube, store=self.store, monotonic=lambda: self._mono,
                          sleep=self._sleep, **self.controller_kw)

    # ------------------------------------------------------------------ the researcher

    def submit(self, behavior: Behavior, *, gpus: int = 1, model: str = "H100",
               expires: timedelta | None = None) -> str:
        jid = sim_job_id(self.start, len(self.jobs) + 1)
        key = cap_key(model)
        expires_at = self.now + (expires if expires is not None else DEFAULT_EXPIRES)
        self.jobs[jid] = SimJob(jid, behavior, gpus, key, expires_at)
        spec = OcpJobSpec(
            job_id=jid, project=PROJECT, runs_dir_hash="abcd1234abcd1234",
            command="uv run python train.py",
            gpu=GpuChoice(key, FAMILY_PRODUCTS.get(key, (model,)), gpus),
            expires_at=expires_at, submitted_at=self.now, lab_version="0.14.0",
        )
        self.store.put_bundle(jid, b"code bundle")
        self.store.put_spec(spec)
        return jid

    def cancel(self, job_id: str) -> None:
        job = self.jobs[job_id]
        if job.terminal is None and job.cancelled_at is None:
            job.cancelled_at = self.now
        self.kube.mark_cancelled(job_id, self.now.isoformat())

    # ------------------------------------------------------------------ the clock

    def run_until(self, until: datetime, *, tick_s: float = 30.0, step_s: float = 5.0) -> None:
        until = until.astimezone(UTC)
        while True:
            if self.now >= self._next_tick:
                self._tick()
                while self._next_tick <= self.now:
                    self._next_tick += timedelta(seconds=tick_s)
            if self.now >= until:
                return
            self.now += timedelta(seconds=step_s)
            self._mono += step_s
            self._advance_pods(self.now)

    def _sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.slept_s += max(0.0, seconds)
        self._mono += max(0.0, seconds)
        if self._ticking:
            self._advance_pods(self._instant())

    def _instant(self) -> datetime:
        """True time now: mid-tick, the tick's start plus the monotonic time it has taken."""
        t = (self._tick_true + timedelta(seconds=self._mono - self._tick_mono)
             if self._ticking else self.now)
        return max(t, self._pod_clock)

    def _tick(self) -> None:
        while self._restarts and self._restarts[0] <= self.now:
            self._restarts.pop(0)
            self.world = self._new_world()  # in-memory state (sightings, settled set) is lost
            self.restarts += 1
        while self._steps and self._steps[0][0] <= self.now:
            self._offset += self._steps.pop(0)[1]
            self.clock_steps += 1
        self._tick_true, self._tick_mono = self.now, self._mono
        self._tick_ctl = self.now + timedelta(seconds=self._offset)
        self.kube.failed_reads = set()
        self._ticking = True
        if self.fast_schedule:
            schedule_mod._merged = self._merged  # type: ignore[assignment]
        try:
            self.controller.tick(self._tick_ctl)
        except Exception as exc:  # noqa: BLE001 — a tick must never raise: that is a finding
            self._violate("tick_raised", None, f"{type(exc).__name__}: {exc}")
        finally:
            schedule_mod._merged = _MERGED
            ended = self._instant()  # the tick's release waits moved the pods on to here
            self._ticking = False
        if not self.kube.failed_reads & {"lab-schedule", "lab-cancel"}:  # decisions were made
            # Such a tick finishes every cancelled job, whatever else failed (the Job list, its
            # pods). A pod may end on its own during the tick -- in another job's release wait --
            # before the controller reaches the cancel, and then its own end is right; so the
            # cancel takes effect at the tick's *end*, not its start.
            for job in self.jobs.values():
                if job.cancelled_at is not None and job.cancel_effective_at is None:
                    job.cancel_effective_at = ended
        self._check_cluster()

    def _merged(self, s: schedule_mod.Schedule, now: datetime) -> list[schedule_mod.Interval]:
        key = (s.model_dump_json(), now.astimezone(ZoneInfo(s.tz)).date())
        if key not in self._merged_memo:
            self._merged_memo[key] = _MERGED(s, now)
        return self._merged_memo[key]

    # ------------------------------------------------------------------ the pods

    def _advance_pods(self, now: datetime) -> None:
        self._pod_clock = max(self._pod_clock, now)
        for p in list(self._live.values()):
            self._advance(p, self._pod_clock)

    def _catch_up(self, p: _Pod) -> None:
        """Move ``p`` on to this instant (a call mid-tick sees the pod as it is now)."""
        self._pod_clock = self._instant()
        self._advance(p, self._pod_clock)

    def _advance(self, p: _Pod, now: datetime) -> None:
        kjob = self.kube.jobs.get(p.name)
        if kjob is None or p.name not in self.kube.pods:
            p.state = "gone"
        elif p.state == "pending":
            if p.deadline_at is not None and now >= p.deadline_at and not kjob.deleting:
                kjob.phase = "deadline_exceeded"  # the Job controller removes its pod
                self._remove_pod(p)
            elif not (kjob.deleting or kjob.suspended
                      or p.job.behavior.kind == "never_schedules"):
                self._run(p, max(now, p.created_at))
        if p.state == "running":
            assert p.end is not None
            if (p.term_at is None and p.deadline_at is not None and p.deadline_at < p.end.at
                    and p.deadline_at <= now):
                kjob = self.kube.jobs[p.name]
                kjob.phase = "deadline_exceeded"  # its pod is deleted: SIGTERM
                p.term_at = p.deadline_at
                p.end = p.plan()
            if p.end.at <= now:
                self._exit(p, p.end)
        if p.state == "gone":
            self._live.pop(p.name, None)

    def _run(self, p: _Pod, at: datetime) -> None:
        job = p.job
        try:
            read = float((self.store.job_dir(job.job_id) / "checkpoint" / "progress").read_text())
        except FileNotFoundError:
            read = 0.0
        if read < job.saved:
            job.regressions.append((p.segment, read, job.saved))
        job.starts.append(read)
        p.state, p.run_from, p.progress0 = "running", at, read
        p.end = p.plan()
        self._set_pod(p, "running")
        self.kube.jobs[p.name].phase = "running"

    def _exit(self, p: _Pod, e: _End) -> None:
        job, jdir = p.job, self.store.job_dir(p.job.job_id)
        if e.saved:
            (jdir / "checkpoint").mkdir(exist_ok=True)
            (jdir / "checkpoint" / "progress").write_text(repr(e.progress))
            job.saved = e.progress
        if e.outcome == "oom":  # cgroup v2: the kill takes the wrapper too, so no record
            job.natural = (JobState.failed, rf"out of memory: segment {p.segment} was OOM-killed .+")
            job.natural_at = e.at
            reason, code = "OOMKilled", SIGKILLED
        else:
            ckpt = jdir / "checkpoint" / "progress"
            record_segment(
                self.store, job.job_id, p.segment, e.outcome, started=p.run_from, ended=e.at,
                entry_started=None if e.rc is None else p.run_from, exit_code=e.rc,
                saved=e.saved, ckpt_bytes=ckpt.stat().st_size if ckpt.exists() else 0,
                extra={"oom_killed": False})
            self.store.hide_new_line(job.job_id, self.faults.stale_record_reads)
            line = (jdir / RECORDS_FILE).read_text().splitlines()[-1]
            self.kube.pod_logs[p.name] = (self.kube.pod_logs.get(p.name, "")
                                          + f"{RECORD_LOG_PREFIX}{line}\n")
            if e.outcome == "finished" and job.natural is None:
                job.natural = ((JobState.succeeded, "completed") if e.rc == 0
                               else (JobState.failed, f"exit code {e.rc}"))
                job.natural_at = e.at
            code = PAUSED_EXIT_CODE if e.outcome == "paused" else (e.rc or 0)
            reason = "Completed" if code == 0 else "Error"
        phase: JobPhase = "succeeded" if code == 0 else "failed"
        p.state = "exited"
        kjob = self.kube.jobs[p.name]
        if kjob.deleting:
            self.kube.drop_pods(p.name)  # the foreground delete completes
            p.state = "gone"
        elif kjob.phase == "deadline_exceeded":
            self._remove_pod(p)
        else:
            self._set_pod(p, phase, reason, code)
            kjob.phase = phase

    def _set_pod(self, p: _Pod, phase: JobPhase, reason: str | None = None,
                 exit_code: int | None = None) -> None:
        self.kube.pods[p.name] = [KPod(k.name, phase, reason, exit_code) if k.name == p.pod else k
                                  for k in self.kube.pods.get(p.name, [])]

    def _remove_pod(self, p: _Pod) -> None:
        self.kube.pods[p.name] = [k for k in self.kube.pods.get(p.name, []) if k.name != p.pod]
        p.state = "gone"

    def _on_created(self, name: str, manifest: dict[str, Any]) -> None:
        at = self._instant()
        kjob = self.kube.jobs[name]
        kjob.created_at = at  # creationTimestamp: the API server's (true) clock
        labels = manifest["metadata"].get("labels") or {}
        run = manifest["spec"]["template"]["spec"]["containers"][0]
        env = {e["name"]: e.get("value") for e in run.get("env") or []}
        close_at = datetime.fromisoformat(env["LAB_WINDOW_CLOSE_AT"])
        jid = labels.get("lab-job-id")
        if self._ticking:
            ctl = self._tick_ctl + timedelta(seconds=self._mono - self._tick_mono)
            self._check_window(name, jid, close_at, ctl)
        self._check_cap()  # now, not only after the tick: a release wait could hide an excess
        job = self.jobs.get(jid or "")
        if job is None:
            return  # not ours: nothing runs it (no_stray says so)
        segment = int(labels["lab-segment"])
        job.segments[segment], job.created[segment] = name, at
        deadline_s = manifest["spec"].get("activeDeadlineSeconds")
        self._live[name] = _Pod(
            job, name, self.kube.pods[name][0].name, segment, close_at,
            float(env.get("LAB_GRACE_S") or 600), at,
            None if deadline_s is None else at + timedelta(seconds=deadline_s))
        if job.behavior.kind == "never_schedules":
            self.kube.unschedulable(name, INSUFFICIENT)

    # ------------------------------------------------------------------ invariants

    def _violate(self, invariant: str, job_id: str | None, detail: str) -> None:
        at = self._instant() if self._ticking else self.now
        self.violations.append(Violation(at, invariant, job_id, detail))

    def _check_window(self, name: str, jid: str | None, close_env: datetime,
                      ctl: datetime) -> None:
        if not oracle_open(self.schedule, ctl):
            self._violate("window", jid, f"{name} created at {ctl.isoformat()}, window closed")
            return
        close = oracle_close(self.schedule, ctl)
        if close is None:
            return  # open past the oracle's horizon: no close to compare
        left = (close - ctl).total_seconds()
        if left < self.min_slice_s:
            self._violate("window", jid, f"{name} created with {left:.0f}s left "
                                         f"(min slice {self.min_slice_s}s)")
        if close_env != close:
            self._violate("window", jid, f"{name}: LAB_WINDOW_CLOSE_AT {close_env.isoformat()}, "
                                         f"the oracle's close is {close.isoformat()}")

    def _gpu_of(self, name: str) -> tuple[str, int]:
        """(model, GPUs) of a segment Job's pod, from its manifest: the request, and the family
        its node affinity's products are (else the first product, as a raw-label cap key)."""
        if name not in self._gpus:
            spec = self.kube.jobs[name].manifest["spec"]["template"]["spec"]
            requests = spec["containers"][0]["resources"]["requests"]
            terms = (spec.get("affinity", {}).get("nodeAffinity", {})
                     .get("requiredDuringSchedulingIgnoredDuringExecution", {})
                     .get("nodeSelectorTerms") or [{}])
            products = [v for e in terms[0].get("matchExpressions", []) for v in e["values"]]
            model = next((f for f, ps in FAMILY_PRODUCTS.items() if set(ps) == set(products)),
                         cap_key(products[0]) if products else "CPU")
            self._gpus[name] = (model, int(requests.get("nvidia.com/gpu", "0")))
        return self._gpus[name]

    def _check_cap(self) -> None:
        """The GPUs of every pending or running pod of a Job, per model, against its cap: after
        every tick and at every create. Reported once per over-cap episode."""
        used: dict[str, int] = {}
        for name, pods in self.kube.pods.items():
            alive = sum(1 for k in pods if k.phase in ("pending", "running"))
            if alive and name in self.kube.jobs:
                model, gpus = self._gpu_of(name)
                used[model] = used.get(model, 0) + alive * gpus
        over = {m for m, n in used.items() if n > self.caps.get(m, 0)}
        for model in sorted(over - self._over_cap):
            self._violate("cap", None, f"{model}: {used[model]} GPUs in pods, cap "
                                       f"{self.caps.get(model, 0)}")
        self._over_cap = over

    def _check_cluster(self) -> None:
        self._check_cap()
        for name, kjob in self.kube.jobs.items():
            labels = kjob.labels
            if labels.get("app.kubernetes.io/managed-by") != "laboratory":
                continue
            jid = labels.get("lab-job-id")
            if jid not in self.jobs and ("no_stray", name) not in self._reported:
                self._reported.add(("no_stray", name))
                self._violate("no_stray", jid, f"lab Job {name} has no job directory")

    def _on_record(self, rec: JobRecord) -> None:
        job = self.jobs.get(rec.job_id)
        if job is None:
            return
        now = (rec.state, rec.end_reason) if rec.state in TERMINAL else None
        if job.terminal is not None and now != job.terminal:
            self._violate("terminal_stable", rec.job_id,
                          f"{job.terminal[0].value} ({job.terminal[1]}) became "
                          f"{rec.state.value} ({rec.end_reason})")
        elif job.terminal is None and now is not None:
            job.terminal = now
        segments = [g.segment for g in rec.gpu_release]
        if len(segments) != len(set(segments)) and not job.bad_release_reported:
            job.bad_release_reported = True
            self._violate("one_release", rec.job_id, f"GpuRelease segments {segments}")

    def _expected(self, job: SimJob) -> list[tuple[JobState, str]]:
        """The terminal (state, end_reason) pairs ``job`` may end in; each end_reason is a regular
        expression the whole of the record's must match (``exit code 1`` is not ``exit code 137``)."""
        if job.cancelled_at is not None:
            ok = [(JobState.cancelled, "cancelled by user")]
            if job.natural is not None and job.natural_at is not None and (
                job.cancel_effective_at is None or job.natural_at <= job.cancel_effective_at
            ):
                ok.append(job.natural)  # its pod ended it before the cancel could act
            return ok
        if job.natural is not None:
            return [job.natural]
        ok = []
        if self.now >= job.expires_at:
            ok.append((JobState.failed, "expired before finishing"))
        if job.behavior.kind == "uncooperative":  # the runaway guard
            ok.append((JobState.failed, r"cannot resume: no checkpoint after \d+ windows"))
        return ok

    def final_violations(self) -> list[Violation]:
        """Every job terminal as its behavior implies, one GpuRelease per segment (``confirmed``
        unless its deletes were refused: then ``failed``), no alarm unless its deletes were
        refused, no resume below the saved progress."""
        out: list[Violation] = []

        def bad(invariant: str, jid: str, detail: str) -> None:
            out.append(Violation(self.now, invariant, jid, detail))

        for jid, job in self.jobs.items():
            rec = self.store.record(jid)
            refused = jid in self.faults.delete_refusals
            if rec.state not in TERMINAL:
                why = rec.paused_reason or rec.waiting_reason or ""
                bad("outcome", jid, f"not terminal: {rec.state.value} {why}".strip())
            else:
                ok = self._expected(job)
                if not any(rec.state == s and re.fullmatch(f, rec.end_reason or "")
                           for s, f in ok):
                    want = " or ".join(f"{s.value} ({f})" for s, f in ok) or "nothing"
                    bad("outcome", jid, f"{job.behavior.kind}: {rec.state.value} "
                                        f"({rec.end_reason}), expected {want}")
            want_release = "failed" if refused else "confirmed"
            got: dict[int, list[str]] = {}
            for g in rec.gpu_release:
                got.setdefault(g.segment, []).append(g.outcome)
            terminal = rec.state in TERMINAL
            for seg in sorted(set(job.segments) | set(got)):
                if seg not in job.segments:
                    bad("release", jid, f"a release for segment {seg}, which had no Job")
                elif seg not in got and job.segments[seg] == rec.active_job and not terminal:
                    continue  # still running (the outcome above says the job is not over)
                elif got.get(seg, []) != [want_release]:
                    bad("release", jid, f"segment {seg}: releases {got.get(seg, [])}, "
                                        f"expected ['{want_release}']")
            if rec.active_job is not None and terminal and not refused:
                bad("release", jid, f"terminal, yet still holds {rec.active_job}")
            names = set(job.segments.values())
            alarms = sorted({name for name, reason, _ in self.kube.events
                             if reason == UNCONFIRMED_EVENT and name in names})
            if alarms and not refused:
                bad("alarm", jid, f"{UNCONFIRMED_EVENT} on {', '.join(alarms)}, whose deletes "
                                  "were never refused")
            for seg, read, saved in job.regressions:
                bad("progress", jid, f"segment {seg} resumed at {read:g}s of work, below the "
                                     f"{saved:g}s saved")
        return out


# ---------------------------------------------------------------------------- a seeded soak

#: A Monday, 00:00 UTC.
SOAK_START = datetime(2026, 12, 7, tzinfo=UTC)
#: Four 3-hour windows a day, one model: many closes, so many stops, restarts and resumes.
COMPRESSED = {"tz": "UTC", "windows": "00:00-03:00, 06:00-09:00, 12:00-15:00, 18:00-21:00",
              "gpu_caps": "H100=4", "grace_s": "600"}
#: The fault rates of every faulty soak.
FAULT_RATES: dict[str, Any] = {"api_error_rate": 0.05, "lost_create_reply_rate": 0.1,
                               "stale_record_reads": 2, "delete_error_rate": 0.05}
#: Work of a job whose deletes are refused (:func:`soak`'s ``refused``): well inside any slice a
#: start leaves (>= 600 s before the stop, >= 300 s on a controller clock 300 s slow), so it ends
#: in its first segment. Its release never confirms (a delete that was not accepted never does),
#: but since S-1 its GPU leaves its model's cap once its Job is finished with no pod pending or
#: running -- its Completed pod holds none -- and the release, retried every tick, stays
#: ``failed`` with its one ``LabGpuReleaseUnconfirmed`` Event. It still goes to the model with the
#: largest cap, as when it held the cap for the rest of the soak: on a cap of 2, a 2-GPU job at
#: the head of that model's queue (strict oldest-first) blocked the whole queue.
#: **The sim does not model the Job TTL** (nothing here needs it): on a real cluster the TTL
#: controller deletes the finished Job (``ttlSecondsAfterFinished: 3600``), and the next retry --
#: even one still refused (an RBAC denial answers 403 for a missing Job too) -- finds it unlisted
#: with no pods and upgrades the release to ``confirmed`` in place.
REFUSED_WORK_S = 120.0
_MIX: list[tuple[Kind, float]] = [("cooperative", 0.5), ("uncooperative", 0.12), ("fails", 0.13),
                                  ("oom", 0.13), ("never_schedules", 0.12)]
#: A job's GPU-seconds of work are its model's share of the open GPU time (open time x cap x
#: models / jobs), times a draw from this range (the mean is the load the soak puts on its
#: windows).
_LOAD = (0.2, 1.5)
#: Hours from submit a ``never_schedules`` job expires in: it holds a cap slot in every window
#: it is started in until then, yet must outlast some of the queue to be started at all.
_NEVER_EXPIRES_H = (4.0, 16.0)
#: The share of jobs cancelled at a seeded time (mostly still queued), and the share of extra
#: cancels aimed, inside an open window, at a job whose pod is running then (a stop under way).
_CANCEL_RATE = 0.1
_LIVE_CANCEL_RATE = 0.1


def soak_faults(seed: int, *, schedule: dict[str, str], days: float,
                start: datetime | None = None) -> Faults:
    """Every fault kind at once over a soak (``refused`` deletes are :func:`soak`'s): the
    :data:`FAULT_RATES`, a controller restart one tick (30 s) before and one after every
    ``close - grace``, and each sim day one clock step back of 300 s at a seeded tick, undone
    2 h later (so the controller's clock is never more than 300 s off)."""
    start = (start or SOAK_START).astimezone(UTC)
    end = start + timedelta(days=days)
    grace = timedelta(seconds=int(schedule.get("grace_s") or 600))
    tick = timedelta(seconds=30)
    restarts = tuple(t for _, c in open_stretches(schedule, start, end)
                     for t in (c - grace - tick, c - grace + tick) if start < t < end)
    rng = random.Random(f"soak-clock-{seed}")
    steps: list[tuple[datetime, float]] = []
    for day in range(math.ceil(days)):
        at = start + timedelta(days=day) + tick * rng.randrange(0, 22 * 120)  # a tick, 00-22h
        steps += [(at, -300.0), (at + timedelta(hours=2), 300.0)]
    return Faults(**FAULT_RATES, restart_at=restarts,
                  clock_steps=tuple((t, s) for t, s in steps if t < end))


def soak(seed: int, root: Path, *, days: float, jobs: int, faults: Faults,
         schedule: dict[str, str], start: datetime | None = None, refused: int = 0) -> SimCluster:
    """``jobs`` seeded jobs (mixed behaviors, 1-2 GPUs, staggered submits, a few cancels: of a
    job then queued or running) over ``days`` of ``schedule``, on a :class:`SimCluster` at
    ``root``, returned for inspection. Replays exactly for a seed. Each job expires early enough
    to be over by the end (its last stretch closed), so an unfinished job is a violation, never
    the soak's length; job ids are :func:`sim_job_id`. ``refused`` more jobs (cooperative,
    1 GPU of the model with the largest cap, :data:`REFUSED_WORK_S`) are submitted first, at
    ``start``, with their deletes refused (added to ``faults``)."""
    start = (start or SOAK_START).astimezone(UTC)
    end = start + timedelta(days=days)
    mix = random.Random(f"soak-mix-{seed}")
    stretches = open_stretches(schedule, start, end)
    longest = max(((c - o).total_seconds() for o, c in stretches), default=0.0)
    last_end = end - timedelta(seconds=longest + 3600)  # every expiry is over by then
    caps = {k: v for k, v in _caps(schedule).items() if v > 0} or {"H100": 1}
    open_s = sum((min(c, last_end) - max(o, start)).total_seconds()
                 for o, c in stretches if o < last_end)
    events: list[tuple[datetime, int, str, Any]] = []
    for i in range(jobs):
        at = start + (last_end - start) * mix.uniform(0.0, 0.4)
        kind = mix.choices([k for k, _ in _MIX], [w for _, w in _MIX])[0]
        model = mix.choice(sorted(caps))
        gpus = mix.randint(1, min(2, caps[model]))
        # About 1/len(caps) of the jobs go to each model and share its cap's open time.
        work = max(60.0, open_s * caps[model] * len(caps) / max(1, jobs) * mix.uniform(*_LOAD)
                   / gpus)
        expires = last_end - at
        if kind == "never_schedules":
            expires = min(expires, timedelta(hours=mix.uniform(*_NEVER_EXPIRES_H)))
        behavior = Behavior(kind, work, save_s=mix.uniform(1.0, 60.0))
        events.append((at, i, "submit", (behavior, gpus, model, expires)))
        if mix.random() < _CANCEL_RATE:
            events.append((at + (last_end - at) * mix.uniform(0.0, 0.5), i, "cancel", None))
    live = random.Random(f"soak-live-cancel-{seed}")  # its own draws: the mix above is unchanged
    grace = timedelta(seconds=int(schedule.get("grace_s") or 600))
    busy = start + (last_end - start) * 0.8
    slots = [(max(o, start), c - grace) for o, c in stretches  # open, before its stop
             if o < busy and c - grace > max(o, start)]
    for k in range(round(jobs * _LIVE_CANCEL_RATE) if slots else 0):
        o, stop = live.choice(slots)
        events.append((o + (stop - o) * live.uniform(0.05, 0.95), -1 - k, "cancel_live",
                       live.random()))
    widest = max(sorted(caps), key=lambda m: caps[m])  # see REFUSED_WORK_S
    for k in range(refused):  # at `start`, so they are the first submitted: ids 1..refused
        events.append((start, jobs + k, "submit",
                       (Behavior("cooperative", REFUSED_WORK_S), 1, widest, last_end - start)))
    events.sort(key=lambda e: (e[0], e[1], e[2]))
    submits = [e[1] for e in events if e[2] == "submit"]
    refused_ids = {sim_job_id(start, n + 1) for n, i in enumerate(submits) if i >= jobs}
    faults = replace(faults, delete_refusals=faults.delete_refusals | refused_ids)
    sim = SimCluster(root, schedule, start=start, seed=seed, faults=faults)
    ids: dict[int, str] = {}
    for at, i, what, arg in events:
        sim.run_until(at)
        if what == "submit":
            behavior, gpus, model, expires = arg
            ids[i] = sim.submit(behavior, gpus=gpus, model=model, expires=expires)
        elif what == "cancel_live":  # a job whose pod runs now, chosen by the draw in `arg`
            running = sorted({p.job.job_id for p in sim._live.values() if p.state == "running"
                              and p.job.terminal is None and p.job.cancelled_at is None}
                             - faults.delete_refusals)
            if running:
                sim.cancel(running[int(arg * len(running))])
        elif i in ids:
            sim.cancel(ids[i])
    sim.run_until(end)
    return sim


def run_soak(seed: int, *, days: float, jobs: int, faults: Faults, schedule: dict[str, str],
             start: datetime | None = None, refused: int = 0) -> list[Violation]:
    """:func:`soak` on a temporary volume: every violation, the final ones included."""
    with tempfile.TemporaryDirectory(prefix="lab-soak-") as tmp:
        sim = soak(seed, Path(tmp), days=days, jobs=jobs, faults=faults, schedule=schedule,
                   start=start, refused=refused)
        return sim.violations + sim.final_violations()


def explain(seed: int, found: list[Violation], *, replay: str = "") -> str:
    """A failing soak's message: its seed, how to replay it, and its first 10 violations."""
    head = f"seed {seed}: {len(found)} violation(s)" + (f"; replay: {replay}" if replay else "")
    return "\n".join([head, *(f"  {v.at.isoformat()} {v.invariant} {v.job_id}: {v.detail}"
                              for v in found[:10])])


# ---------------------------------------------------------------- tick-cost model

#: Planning latencies for :func:`modeled_s`, recalibrated from the sandbox's measured tick.
FILE_OP_S = 0.003  # one small-file operation on an EFS-like volume
API_CALL_S = 0.03  # one call to a hosted control plane


class CountingStore(VolumeStore):
    """A :class:`VolumeStore` that counts the file operations the controller asks of it, a
    metadata round trip being one like a read: one per ``state.json``/``spec.json`` read or record
    write; two per ``segments`` call (the listing of the job directory, then the read); and for
    ``job_ids`` one listing plus one ``state.json`` stat per job-id-shaped entry."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.file_ops = 0

    def job_ids(self) -> list[str]:
        jobs = self.root / "jobs"
        stats = sum(1 for p in jobs.iterdir() if JOB_ID_RE.fullmatch(p.name)) if jobs.exists() else 0
        self.file_ops += 1 + stats
        return super().job_ids()

    def record(self, job_id: str) -> JobRecord:
        self.file_ops += 1
        return super().record(job_id)

    def spec(self, job_id: str) -> OcpJobSpec:
        self.file_ops += 1
        return super().spec(job_id)

    def segments(self, job_id: str) -> list[dict[str, Any]]:
        self.file_ops += 2
        return super().segments(job_id)

    def write_record(self, rec: JobRecord) -> None:
        self.file_ops += 1
        super().write_record(rec)


@dataclass
class CountingKube(FakeKube):
    """A :class:`FakeKube` that counts every :class:`~lab.openshift.kube.KubeOps` call, in total
    (``api_calls``) and by method (``by_call``)."""

    api_calls: int = 0
    by_call: dict[str, int] = field(default_factory=dict)

    def _count(self, what: str) -> None:
        self.api_calls += 1
        self.by_call[what] = self.by_call.get(what, 0) + 1

    def list_lab_jobs(self) -> list[KJob]:
        self._count("list_lab_jobs")
        return super().list_lab_jobs()

    def create_job(self, manifest: dict[str, Any]) -> None:
        self._count("create_job")
        super().create_job(manifest)

    def delete_job(self, name: str) -> None:
        self._count("delete_job")
        super().delete_job(name)

    def pods_for(self, job_name: str) -> list[KPod]:
        self._count("pods_for")
        return super().pods_for(job_name)

    def read_configmap(self, name: str) -> dict[str, str] | None:
        self._count("read_configmap")
        return super().read_configmap(name)

    def mark_cancelled(self, job_id: str, value: str) -> None:
        self._count("mark_cancelled")
        super().mark_cancelled(job_id, value)

    def emit_event(self, job_name: str, reason: str, message: str, *,
                   uid: str | None = None) -> None:
        self._count("emit_event")
        super().emit_event(job_name, reason, message, uid=uid)

    def pod_issue(self, job_name: str) -> Any:
        self._count("pod_issue")
        return super().pod_issue(job_name)

    def segment_record_from_log(self, job_name: str, segment: int) -> dict[str, Any] | None:
        self._count("segment_record_from_log")
        return super().segment_record_from_log(job_name, segment)


@dataclass(frozen=True)
class TickCost:
    """What one controller tick asked of the volume and the API, and what it cost here."""

    file_ops: int
    api_calls: int
    cpu_s: float
    peak_alloc_bytes: int


def modeled_s(cost: TickCost, *, file_op_s: float = FILE_OP_S,
              api_call_s: float = API_CALL_S) -> float:
    """One tick's modeled duration: its measured CPU plus every file op and API call at the given
    latencies (a tick's operations are sequential)."""
    return cost.cpu_s + cost.file_ops * file_op_s + cost.api_calls * api_call_s
