"""Seeded soaks of the OpenShift controller on the simulated cluster (``tests/fakes/ocp_sim.py``):
the real controller over simulated days of windows, behaviors and faults, every invariant checked
as it runs and at the end. Short enough for CI (together <= 20 s); the long soak is
``tests/test_openshift_stress.py`` (``-m stress``).

Each soak also asserts that it exercised what it is about -- a soak whose faults never fired, or
whose jobs never paused, would pass for nothing."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes.ocp_sim import (
    COMPRESSED,
    FAULT_RATES,
    SOAK_START,
    Behavior,
    Faults,
    SimCluster,
    explain,
    open_stretches,
    sim_job_id,
    soak,
)
from fakes.ocp_world import sched_cm, seg_name

from lab.models import JobState
from lab.openshift.controller import RELEASE_SLACK_S, RELEASE_WAIT_BUDGET_S, UNCONFIRMED_EVENT

TICK = timedelta(seconds=30)


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def assert_clean(sim: SimCluster, seed: int, replay: str) -> None:
    found = sim.violations + sim.final_violations()
    assert found == [], explain(seed, found, replay=replay)


def alive_pods(sim: SimCluster) -> int:
    """Pods of lab Jobs that hold GPUs now (pending or running)."""
    return sum(1 for name, pods in sim.kube.pods.items() if name in sim.kube.jobs
               for k in pods if k.phase in ("pending", "running"))


def released_by_cancel(sim: SimCluster, jid: str) -> bool:
    job, rec = sim.jobs[jid], sim.store.record(jid)
    return (job.cancelled_at is not None and rec.state == JobState.cancelled
            and any(g.at >= job.cancelled_at for g in rec.gpu_release))


# ------------------------------------------------------------------------------ mixed behaviors


def test_soak_mixed_behaviors(tmp_path: Path) -> None:
    """Twelve jobs of every behavior on four 3-hour windows a day (H100=4, grace 600) for two
    days: paused and resumed, killed, failed, OOM-killed, never scheduled, cancelled."""
    sim = soak(0, tmp_path, days=2, jobs=12, faults=Faults(), schedule=COMPRESSED)
    assert_clean(sim, 0, "soak(0, root, days=2, jobs=12, faults=Faults(), schedule=COMPRESSED)")
    jobs = sim.jobs.values()
    assert {j.behavior.kind for j in jobs} == {
        "cooperative", "uncooperative", "fails", "oom", "never_schedules"}
    assert {j.gpus for j in jobs} == {1, 2}
    states = {sim.store.record(jid).state for jid in sim.jobs}
    assert {JobState.succeeded, JobState.failed, JobState.cancelled} <= states
    # Resumed from what it saved, across windows.
    assert any(len(j.segments) >= 2 and j.starts == sorted(j.starts) and j.starts[-1] > 0
               for j in jobs if j.behavior.kind == "cooperative")
    # The runaway guard ended an uncooperative job; a never-scheduled pod held its slot.
    assert any("no checkpoint" in (sim.store.record(jid).end_reason or "")
               for jid, j in sim.jobs.items() if j.behavior.kind == "uncooperative")
    assert any(j.segments for j in jobs if j.behavior.kind == "never_schedules")
    assert any(released_by_cancel(sim, jid) for jid in sim.jobs)  # a cancel stopped a pod


# ------------------------------------------------------------------------------ faults


def test_soak_with_faults(tmp_path: Path) -> None:
    """The fault rates (API errors 5 %, lost create replies 10 %, records 2 reads stale,
    transient delete errors 5 %: a 503 or no answer, never twice running on one Job), the
    controller restarted one tick before and one after a ``close - grace``, its clock stepped
    300 s back one tick after a later ``close - grace`` (to before it), and one job whose deletes
    are refused: its release is ``failed`` with a ``LabGpuReleaseUnconfirmed`` Event -- the only
    alarm, though transient errors hit its retries and other jobs' deletes too (R10) -- and
    nothing else is a violation."""
    stop = SOAK_START + timedelta(hours=8, minutes=50)  # the second window's close - grace
    step_at = SOAK_START + timedelta(hours=20, minutes=50) + TICK
    faults = Faults(**FAULT_RATES, restart_at=(stop - TICK, stop + TICK),
                    clock_steps=((step_at, -300.0),))
    sim = soak(1, tmp_path, days=2, jobs=12, faults=faults, schedule=COMPRESSED, refused=1)
    assert_clean(sim, 1, "soak(1, root, days=2, jobs=12, faults=<as in the test>, "
                         "schedule=COMPRESSED, refused=1)")
    refused = sim_job_id(SOAK_START, 1)
    assert sim.faults.delete_refusals == {refused}
    rec = sim.store.record(refused)
    assert rec.state == JobState.succeeded and rec.segments == 1
    assert [g.outcome for g in rec.gpu_release] == ["failed"]
    assert [(name, reason) for name, reason, _ in sim.kube.events] == [
        (seg_name(refused, 1), UNCONFIRMED_EVENT)]
    # Every fault fired, and every lost reply was adopted: one Job per segment, none made twice.
    assert sim.restarts == 2 and sim.kube.api_errors > 100 and sim.kube.lost_replies >= 1
    assert set(sim.kube.delete_faults) == {"unavailable", "timeout"}
    assert sim.kube.delete_faults_unrefused >= 1  # not only on the refused job's retries
    names = [m["metadata"]["name"] for m in sim.kube.created]
    assert len(names) == len(set(names))
    # The restarts straddled a stop that really stopped a running segment.
    assert any(stop <= g.at <= stop + timedelta(minutes=10)
               for jid in sim.jobs for g in sim.store.record(jid).gpu_release)


# ------------------------------------------------------------------------------ DST


BERLIN_NIGHTS = {"tz": "Europe/Berlin", "windows": "01:00-04:00", "gpu_caps": "H100=4",
                 "grace_s": "600"}
#: The three nights around each 2026/27 change, by hand (local 01:00-04:00 in UTC): the fall-back
#: night is 4 h long (01:00 CEST to 04:00 CET), the spring-forward night 2 h (01:00 CET to
#: 04:00 CEST).
DST_NIGHTS = {
    "fall-back 2026-10-25": [
        (utc(2026, 10, 23, 23), utc(2026, 10, 24, 2)),
        (utc(2026, 10, 24, 23), utc(2026, 10, 25, 3)),
        (utc(2026, 10, 26, 0), utc(2026, 10, 26, 3)),
    ],
    "spring-forward 2027-03-28": [
        (utc(2027, 3, 27, 0), utc(2027, 3, 27, 3)),
        (utc(2027, 3, 28, 0), utc(2027, 3, 28, 2)),
        (utc(2027, 3, 28, 23), utc(2027, 3, 29, 2)),
    ],
}


@pytest.mark.parametrize("change", sorted(DST_NIGHTS))
def test_soak_dst(tmp_path: Path, change: str) -> None:
    """Europe/Berlin ``01:00-04:00`` over the nights before, of and after each DST change, with
    cooperative jobs that need all three: every segment starts at its night's opening instant
    and carries its close, as derived by hand (and the oracle's ``window`` check at every
    create agrees); no pod holds a GPU at any close; each job resumes across the change."""
    nights = DST_NIGHTS[change]
    start, end = nights[0][0] - timedelta(hours=1), nights[-1][1] + timedelta(minutes=5)
    assert open_stretches(BERLIN_NIGHTS, start, end) == nights  # the oracle, pinned by hand
    usable = [(c - o).total_seconds() - 600 - 5 for o, c in nights]  # grace; pods start 5 s in
    work = usable[0] + usable[1] + 1800  # needs the third night
    sim = SimCluster(tmp_path, BERLIN_NIGHTS, start=start, seed=0)
    ids = [sim.submit(Behavior("cooperative", work, save_s=s), gpus=g)
           for s, g in ((5.0, 1), (30.0, 1), (55.0, 2))]
    for _, close in nights:
        sim.run_until(close)
        assert alive_pods(sim) == 0, f"pods hold GPUs at the {close.isoformat()} close"
    sim.run_until(end)
    assert_clean(sim, 0, f"test_soak_dst[{change}]")
    for jid in ids:
        job, rec = sim.jobs[jid], sim.store.record(jid)
        assert rec.state == JobState.succeeded and rec.segments == 3
        assert [job.created[n] for n in (1, 2, 3)] == [o for o, _ in nights]
        assert job.starts[0] == 0.0 < job.starts[1] < job.starts[2]  # resumed across the change
        assert [g.outcome for g in rec.gpu_release] == ["confirmed"] * 3
    closes = [m["spec"]["template"]["spec"]["containers"][0]["env"] for m in sim.kube.created]
    assert sorted({next(e["value"] for e in env if e["name"] == "LAB_WINDOW_CLOSE_AT")
                   for env in closes}) == [c.isoformat() for _, c in nights]


# ------------------------------------------------------------------------------ close storm


def test_soak_close_storm(tmp_path: Path) -> None:
    """Thirty one-GPU cooperative jobs (H100=30), all running into one close, saving for 5-50 s
    each: the stop tick deletes all thirty, its 20 s release-wait budget runs out with pods still
    saving, and those releases are retried -- never recorded ``unknown``, never an alarm. All
    are stopped and their releases confirmed by that tick plus 2."""
    schedule = sched_cm(windows="20:00-21:00", caps="H100=30")  # grace 600
    opened = SOAK_START + timedelta(hours=20)
    stop, close = opened + timedelta(minutes=50), opened + timedelta(hours=1)
    sim = SimCluster(tmp_path, schedule, start=opened - timedelta(minutes=1), seed=0)
    rng = random.Random("close-storm")
    ids = [sim.submit(Behavior("cooperative", 2 * 3600, save_s=rng.uniform(5.0, 50.0)),
                      expires=timedelta(hours=1)) for _ in range(30)]  # over once paused
    names = {seg_name(jid, 1) for jid in ids}
    sim.run_until(stop - TICK)
    assert alive_pods(sim) == 30 and sim.sleeps == 0
    allowance_end = min(stop + timedelta(seconds=600), close) + timedelta(seconds=RELEASE_SLACK_S)
    for k in range(3):  # the stop tick and the two after it
        now = stop + k * TICK
        sim.run_until(now)
        pending = []
        for jid in ids:
            rec = sim.store.record(jid)
            outcomes = [g.outcome for g in rec.gpu_release]
            assert outcomes in ([], ["confirmed"]), (now, jid, outcomes)
            if not outcomes:  # in progress: its pod is still saving, inside its allowance
                assert rec.release_started_at == stop and now < allowance_end
                pending.append(jid)
        if k == 0:  # every delete went out at the stop, though the wait budget ran out
            assert names <= set(sim.kube.deleted)
            assert 0 < sim.slept_s <= RELEASE_WAIT_BUDGET_S and pending
    assert pending == [] and alive_pods(sim) == 0
    assert all(stop <= g.at <= stop + 2 * TICK for jid in ids
               for g in sim.store.record(jid).gpu_release)
    assert sim.kube.events == []
    sim.run_until(close + timedelta(minutes=5))
    assert_clean(sim, 0, "test_soak_close_storm")
    assert all(sim.store.record(jid).state == JobState.failed for jid in ids)  # expired
