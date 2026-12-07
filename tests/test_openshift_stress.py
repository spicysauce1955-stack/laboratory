"""Stress tests of the OpenShift controller, run with ``-m stress`` (excluded by default): the long
seeded soak on the simulated cluster (``tests/fakes/ocp_sim.py``). A failure prints its seed, its
first 10 violations and the one command that replays it.

Size: **20 seeds x 6 sim days x 200 jobs**, plus one job whose deletes are refused, with every
fault kind at once (:func:`~fakes.ocp_sim.soak_faults`): API errors 5 %, lost create replies 10 %,
records 2 reads stale, transient delete errors 5 % (a 503 or no answer, never twice running on one
Job), a controller restart one tick before and one after every ``close - grace``, and a 300 s
clock step back each sim day. No job but the refused one may raise ``LabGpuReleaseUnconfirmed``
(the ``alarm`` invariant, R10).

The target was 7 sim days. At 7, the draft harness measured 116-127 s a seed at load ~3, about
40 min for all 20. So the days were cut to 6, keeping the seeds and both DST crossings.

Measured at this size, with the floors below in place (2026-12-03, one core, the machine
otherwise idle): 57-112 s per seed (compressed 83-100 s, berlin-week 57-67 s, new-york 88-112 s),
27 min 26 s for all 20, peak RSS 85 MiB. 5 days took 23 min 20 s.

No violation is not enough. A soak in which nothing starts has none either, because every job
just expires. So each seed must also clear floors on what it exercised (:func:`missed_floors`):
- every restart and clock step applied, and the API errors, lost replies and transient delete
  errors fired (the last on jobs whose deletes are not refused, not only on the refused job's
  retries);
- segments run for every model, and most cooperative jobs succeed;
- the refused delete is really tried;
- on the two DST schedules, segments start inside the open stretch the change falls in, and
  after it.

Seeds rotate over three schedules, so the soak also covers two models and both DST changes."""

from __future__ import annotations

import json
import os
import platform
import time
import tracemalloc
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes.ocp_sim import (
    COMPRESSED,
    SOAK_START,
    CountingKube,
    CountingStore,
    SimCluster,
    TickCost,
    explain,
    open_stretches,
    soak,
    modeled_s,
    soak_faults,
)
from fakes.ocp_world import OPEN, make_world, sched_cm, submit

from lab.models import JobState
from lab.openshift.controller import UNCONFIRMED_EVENT

pytestmark = pytest.mark.stress

LONG_DAYS = 6
LONG_JOBS = 200
LONG_SEEDS = range(20)
#: (name, schedule, start, its DST change or None): seed ``s`` soaks ``LONG_SCHEDULES[s % 3]``.
LONG_SCHEDULES: list[tuple[str, dict[str, str], datetime, datetime | None]] = [
    # Four 3-hour windows a day: 24 closes in 6 days, so 48 restarts.
    ("compressed", COMPRESSED, SOAK_START, None),
    # Weeknights and the whole weekend, two models. It starts on a Friday inside Thursday's
    # night, so a weeknight close comes first, then the weekend stretch (Fri 20:00 CEST to
    # Mon 00:00 CET, 53 h). The 2026-10-25 fall-back (01:00 UTC) lies inside that stretch, and
    # the jobs' last expiry (10-26 18:00 UTC) is after it.
    ("berlin-week", {"tz": "Europe/Berlin", "windows": "mon-fri 20:00-08:00, sat,sun 00:00-24:00",
                     "gpu_caps": "H100=4,A100=2", "grace_s": "600"},
     datetime(2026, 10, 23, tzinfo=UTC), datetime(2026, 10, 25, 1, tzinfo=UTC)),
    # Three short windows a day and a 300 s grace, across the 2027-03-14 US spring-forward
    # (07:00 UTC, inside the 01:00-05:00 window: 3 h that night). It starts on 03-11, so the
    # change comes 3 days in: from 03-10 the queue drained before it on 2 of the 6 seeds once
    # S-1 gave the refused job's GPU back -- a third of this cap, held for the whole soak before.
    ("new-york", {"tz": "America/New_York", "windows": "01:00-05:00, 09:00-12:00, 17:00-21:00",
                  "gpu_caps": "H100=3", "grace_s": "300"},
     datetime(2027, 3, 11, tzinfo=UTC), datetime(2027, 3, 14, 7, tzinfo=UTC)),
]

#: What every seed must have exercised, besides having no violation. A soak that starts nothing,
#: starves a model, never fires a fault or never crosses its DST change has no violation either
#: (its jobs just expire, which is a correct outcome), so these floors are what catch it. Each is
#: cleared with margin by every seed; the lowest seen over all 20 seeds at 6 sim days since S-1
#: freed the refused job's GPU (2026-12-06) is in brackets, then the lowest at 5 and 6 days
#: before it (2026-12-03), when that GPU stayed out of its cap for the whole soak.
MIN_API_ERRORS = 1000  # simulated API errors raised (2580; 2099)
MIN_LOST_REPLIES = 3  # creates whose reply was lost, so the Job had to be adopted (11; 9)
#: Transient delete errors on jobs whose deletes are not refused (added 2026-12-06 with the fault;
#: lowest over the 20 seeds in brackets).
MIN_DELETE_FAULTS_UNREFUSED = 3  # (7)
MIN_SEGMENTS_PER_MODEL = 20  # segment Jobs created, for each model in the caps (77; 76)
MIN_COOPERATIVE_SUCCEEDED = 0.5  # share of the cooperative jobs nobody cancelled (1.0; 0.703)
MIN_DST_STRETCH_SEGMENTS = 3  # created in the open stretch the change falls in (8; 6)
MIN_DST_AFTER_SEGMENTS = 5  # created after the change (23; 11)


def missed_floors(sim: SimCluster, change: datetime | None) -> list[str]:
    """The floors a soak fell under: besides the ``MIN_*`` above, every scheduled restart and
    clock step applied, and each refused-delete job finished with a ``failed`` release and an
    alarm (so its deletes were really tried)."""
    out: list[str] = []

    def need(ok: bool, what: str) -> None:
        if not ok:
            out.append(what)

    faults = sim.faults
    need(sim.restarts == len(faults.restart_at) > 0,
         f"{sim.restarts} of {len(faults.restart_at)} controller restarts")
    need(sim.clock_steps == len(faults.clock_steps) > 0,
         f"{sim.clock_steps} of {len(faults.clock_steps)} clock steps")
    need(sim.kube.api_errors >= MIN_API_ERRORS,
         f"{sim.kube.api_errors} API errors (< {MIN_API_ERRORS})")
    need(sim.kube.lost_replies >= MIN_LOST_REPLIES,
         f"{sim.kube.lost_replies} lost create replies (< {MIN_LOST_REPLIES})")
    need(sim.kube.delete_faults_unrefused >= MIN_DELETE_FAULTS_UNREFUSED,
         f"{sim.kube.delete_faults_unrefused} transient delete errors on jobs whose deletes are "
         f"not refused (< {MIN_DELETE_FAULTS_UNREFUSED})")
    per_model = {model: 0 for model, cap in sim.caps.items() if cap > 0}
    for job in sim.jobs.values():
        per_model[job.model] = per_model.get(job.model, 0) + len(job.segments)
    for model, n in sorted(per_model.items()):
        need(n >= MIN_SEGMENTS_PER_MODEL, f"{n} {model} segments (< {MIN_SEGMENTS_PER_MODEL})")
    cooperative = [jid for jid, job in sim.jobs.items() if job.behavior.kind == "cooperative"
                   and job.cancelled_at is None and jid not in faults.delete_refusals]
    succeeded = sum(sim.store.record(jid).state == JobState.succeeded for jid in cooperative)
    need(bool(cooperative) and succeeded >= MIN_COOPERATIVE_SUCCEEDED * len(cooperative),
         f"{succeeded} of {len(cooperative)} uncancelled cooperative jobs succeeded "
         f"(< {MIN_COOPERATIVE_SUCCEEDED:.0%})")
    for jid in sorted(faults.delete_refusals):
        rec, names = sim.store.record(jid), set(sim.jobs[jid].segments.values())
        alarms = sum(1 for name, reason, _ in sim.kube.events
                     if name in names and reason == UNCONFIRMED_EVENT)
        releases = [g.outcome for g in rec.gpu_release]
        need(rec.state == JobState.succeeded and releases == ["failed"] and alarms > 0,
             f"refused-delete job {jid}: {rec.state.value}, releases {releases}, "
             f"{alarms} {UNCONFIRMED_EVENT}")
    if change is not None:
        created = [at for job in sim.jobs.values() for at in job.created.values()]
        stretch = next(((o, c) for o, c in open_stretches(sim.schedule, change, change)
                        if o <= change < c), None)
        inside = 0 if stretch is None else sum(stretch[0] <= at < stretch[1] for at in created)
        after = sum(at >= change for at in created)
        need(inside >= MIN_DST_STRETCH_SEGMENTS,
             f"{inside} segments created in the open stretch of the {change.isoformat()} DST "
             f"change (< {MIN_DST_STRETCH_SEGMENTS})")
        need(after >= MIN_DST_AFTER_SEGMENTS,
             f"{after} segments created after the {change.isoformat()} DST change "
             f"(< {MIN_DST_AFTER_SEGMENTS})")
    return out


@pytest.mark.parametrize("seed", LONG_SEEDS)
def test_long_soak(seed: int, tmp_path: Path) -> None:
    which = seed % len(LONG_SCHEDULES)
    name, schedule, start, change = LONG_SCHEDULES[which]
    faults = soak_faults(seed, schedule=schedule, days=LONG_DAYS, start=start)
    sim = soak(seed, tmp_path, days=LONG_DAYS, jobs=LONG_JOBS, faults=faults, schedule=schedule,
               start=start, refused=1)
    replay = (f"uv run pytest -m stress 'tests/test_openshift_stress.py::test_long_soak[{seed}]'"
              f" -- i.e. soak({seed}, root, days={LONG_DAYS}, jobs={LONG_JOBS}, faults=soak_faults("
              f"{seed}, schedule=S, days={LONG_DAYS}, start=T), schedule=S, start=T, refused=1)"
              f" with _, S, T, _ = LONG_SCHEDULES[{which}] ({name})")
    found = sim.violations + sim.final_violations()
    assert found == [], explain(seed, found, replay=replay)
    missed = missed_floors(sim, change)
    assert missed == [], "\n  ".join(
        [f"seed {seed} ({name}) exercised too little; replay: {replay}", *missed])


#: (queued, active) job counts of the tick-cost cases, and the bounds on one tick's modeled time
#: (cpu + file ops x ``file_op_s`` + API calls x ``api_call_s``) and peak allocation.
TICK_CASES = [(100, 8), (500, 30), (2000, 30)]
MODELED_MAX_S = {(500, 30): 10.0, (2000, 30): 30.0}
PEAK_MAX_BYTES = {(2000, 30): 64 << 20}
TICK_RUNS = 5


def measure_tick_cost(queued: int, active: int, root: Path, phase: str = "running") -> tuple[TickCost, dict[str, int]]:
    """Build ``queued`` waiting jobs and ``active`` ones whose pods are in ``phase`` (``running``,
    or ``pending``: a tick asks ``pod_issue`` about each of those, and about no running one;
    window open, the GPU cap equal to ``active``), tick :data:`TICK_RUNS` times and return the costliest tick on each axis.

    Operations are counted at the store and kube seams the controller calls. CPU is
    ``time.process_time`` over a tick with no tracing; the peak is a separate set of ticks under
    ``tracemalloc``, which slows everything. This is a plain :func:`make_world`, not a
    :class:`SimCluster`, so the product's own schedule computation is what is timed."""
    store = CountingStore(root / "lab-data")
    kube = CountingKube(configmaps={"lab-schedule": sched_cm(caps=f"H100={active}"),
                                    "lab-cancel": {}})
    world = make_world(root, kube=kube, store=store)
    total = queued + active
    for i in range(total):  # oldest first: the first ``active`` take the GPUs
        submit(store, f"20261202-{i // 3600:02d}{i // 60 % 60:02d}{i % 60:02d}-{i:06x}", minutes=0)
    ids = store.job_ids()
    assert len(ids) == total
    for _ in range(10):  # a tick starts as many as it may; ticks until the cap is full
        world.tick(OPEN)
        running = [j for j, k in kube.jobs.items() if k.phase == "pending"]
        if len(running) >= active:
            break
    assert len(kube.jobs) == active, f"{len(kube.jobs)} segment Jobs for {active} active"
    for name in list(kube.jobs):
        kube.set_phase(name, phase)
    now = OPEN + timedelta(seconds=30)
    ops: list[tuple[int, int, float]] = []
    for k in range(TICK_RUNS):
        store.file_ops, kube.api_calls, kube.by_call = 0, 0, {}
        t0 = time.process_time()
        world.tick(now + timedelta(seconds=30 * k))
        ops.append((store.file_ops, kube.api_calls, time.process_time() - t0))
    by_call = dict(kube.by_call)
    peak = 0
    tracemalloc.start()
    try:
        for k in range(TICK_RUNS):
            tracemalloc.reset_peak()
            base = tracemalloc.get_traced_memory()[0]
            world.tick(now + timedelta(seconds=30 * (TICK_RUNS + k)))
            peak = max(peak, tracemalloc.get_traced_memory()[1] - base)
    finally:
        tracemalloc.stop()
    cost = TickCost(file_ops=max(o[0] for o in ops), api_calls=max(o[1] for o in ops),
                    cpu_s=max(o[2] for o in ops), peak_alloc_bytes=peak)
    return cost, by_call


@pytest.mark.parametrize("phase", ["running", "pending"])
@pytest.mark.parametrize(("queued", "active"), TICK_CASES)
def test_tick_cost(queued: int, active: int, phase: str, tmp_path: Path) -> None:
    cost, by_call = measure_tick_cost(queued, active, tmp_path, phase)
    modeled = modeled_s(cost)
    line = {
        "case": "tick_cost", "phase": phase, "queued": queued, "active": active, "file_ops": cost.file_ops,
        "api_calls": cost.api_calls, "by_call": by_call, "cpu_s": round(cost.cpu_s, 4),
        "peak_alloc_bytes": cost.peak_alloc_bytes, "modeled_s": round(modeled, 3),
        "python": platform.python_version(), "cpus": os.cpu_count(),
    }
    print("TICK_COST " + json.dumps(line, sort_keys=True))
    out = os.environ.get("LAB_STRESS_OUT")
    if out:
        with open(out, "a") as f:
            f.write(json.dumps(line, sort_keys=True) + "\n")
    # The counters must have counted: a seam the controller stopped using would read near 0 and
    # leave every upper bound green. Per job: job_ids' state.json stat, then record and spec reads.
    jobs = queued + active
    assert cost.file_ops >= 3 * jobs + 1, f"{cost.file_ops} file ops for {jobs} jobs"
    assert by_call.get("list_lab_jobs") == 1, by_call
    assert by_call.get("read_configmap") == 2, by_call
    assert by_call.get("pod_issue", 0) == (active if phase == "pending" else 0), by_call
    cap = MODELED_MAX_S.get((queued, active))
    assert cap is None or modeled <= cap, (
        f"modeled tick {modeled:.2f}s > {cap}s at ({queued} queued, {active} active): "
        f"{cost.file_ops} file ops, {cost.api_calls} API calls, cpu {cost.cpu_s:.3f}s")
    peak_cap = PEAK_MAX_BYTES.get((queued, active))
    assert peak_cap is None or cost.peak_alloc_bytes <= peak_cap, (
        f"peak {cost.peak_alloc_bytes >> 20} MiB > {peak_cap >> 20} MiB at ({queued}, {active})")
