"""The simulated cluster of ``tests/fakes/ocp_sim.py`` itself: its window oracle, its simulated pod
wrapper, and that each invariant checker can fail (a checker that never fires proves nothing)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fakes.ocp_sim import (
    Behavior,
    Faults,
    SimCluster,
    open_stretches,
    oracle_close,
    oracle_open,
    run_soak,
)
from fakes.ocp_world import sched_cm, seg_name

from lab.models import JobState
from lab.openshift.kube import KPod
from lab.openshift.schedule import next_open, open_interval, schedule_from_configmap

BERLIN = {"tz": "Europe/Berlin", "windows": "20:00-08:00", "gpu_caps": "H100=4", "grace_s": "600"}
#: A Monday, an hour before the 20:00-08:00 UTC window of ``sched_cm()`` opens.
START = datetime(2026, 12, 7, 19, 0, tzinfo=UTC)
WINDOW_S = 12 * 3600


def berlin(y: int, m: int, d: int, h: int, mi: int) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=ZoneInfo("Europe/Berlin"))


def kinds(sim: SimCluster) -> list[str]:
    return [v.invariant for v in sim.violations]


# ------------------------------------------------------------------------------ the oracle


def test_oracle_open_matches_hand_cases() -> None:
    assert oracle_open(BERLIN, berlin(2026, 10, 24, 21, 0))  # the night before fall-back
    assert not oracle_open(BERLIN, berlin(2026, 10, 25, 8, 30))  # after that night's close
    assert oracle_open(BERLIN, berlin(2026, 3, 29, 7, 59))  # the end of the spring-forward night


def controller_stretches(cm: dict[str, str], first: datetime,
                         last: datetime) -> list[tuple[datetime, datetime]]:
    """The controller's own merged open intervals from ``first`` to ``last``, walked with its
    public API (``open_interval``/``next_open``)."""
    s = schedule_from_configmap(cm)
    assert s is not None
    out, t = [], first
    while t < last:
        iv = open_interval(s, t)
        if iv is not None:
            out.append((iv.open_at, iv.close_at))
            t = iv.close_at
        else:
            nxt = next_open(s, t)
            if nxt is None:
                break
            t = nxt
    return out


def test_oracle_agrees_with_the_controllers_schedule_across_dst() -> None:
    """Across both 2026 DST weeks (endpoints outside the transition hours) the oracle has the
    controller's exact boundaries, and every 10 minutes the same answer on open and on the close."""
    for cm in (BERLIN, {**BERLIN, "windows": "mon-fri 20:00-08:00, sat,sun 00:00-24:00"},
               {**BERLIN, "windows": "01:00-04:00"}):
        for first in (datetime(2026, 3, 25, tzinfo=UTC), datetime(2026, 10, 21, tzinfo=UTC)):
            last = first + timedelta(days=7)
            want = controller_stretches(cm, first, last)
            assert open_stretches(cm, first, last) == want, cm["windows"]
            for i in range(7 * 24 * 6):
                t = first + timedelta(minutes=10 * i)
                close = next((c for o, c in want if o <= t < c), None)
                assert oracle_open(cm, t) == (close is not None), (cm["windows"], t)
                assert oracle_close(cm, t) == close, (cm["windows"], t)


# ------------------------------------------------------------------------------ the pod wrapper


def test_one_cooperative_job_pauses_and_resumes(tmp_path: Path) -> None:
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    jid = sim.submit(Behavior("cooperative", work_s=1.5 * WINDOW_S))
    sim.run_until(START + timedelta(days=2))  # past the second window's close
    assert sim.violations == [] and sim.final_violations() == []
    rec = sim.store.record(jid)
    assert rec.state == JobState.succeeded and rec.segments == 2
    assert [g.outcome for g in rec.gpu_release] == ["confirmed", "confirmed"]
    starts = sim.jobs[jid].starts
    assert len(starts) == 2 and starts[0] == 0.0 < starts[1]  # resumed from what it saved
    assert starts == sorted(starts)
    assert rec.ever_saved and rec.unsaved_pauses == 0


def test_uncooperative_job_is_killed_by_the_close_and_never_resumes(tmp_path: Path) -> None:
    """It never saves: killed near the close twice, then the runaway guard fails it."""
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    jid = sim.submit(Behavior("uncooperative", work_s=1.5 * WINDOW_S))
    sim.run_until(START + timedelta(days=2))
    assert sim.violations == [] and sim.final_violations() == []
    rec = sim.store.record(jid)
    assert rec.state == JobState.failed and "no checkpoint" in (rec.end_reason or "")
    assert rec.unsaved_pauses == 2 and sim.jobs[jid].starts == [0.0, 0.0]


def test_failing_oom_and_unschedulable_jobs_end_as_their_behavior_implies(tmp_path: Path) -> None:
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    fails = sim.submit(Behavior("fails", work_s=3600))
    oom = sim.submit(Behavior("oom", work_s=3600))
    stuck = sim.submit(Behavior("never_schedules", work_s=3600), expires=timedelta(hours=3))
    sim.run_until(START + timedelta(hours=6))
    assert sim.violations == [] and sim.final_violations() == []
    assert sim.store.record(fails).end_reason == "exit code 1"
    assert "out of memory" in (sim.store.record(oom).end_reason or "")
    rec = sim.store.record(stuck)
    assert rec.state == JobState.failed and "expired" in (rec.end_reason or "")


def test_cancel_ends_a_running_job_cancelled(tmp_path: Path) -> None:
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    jid = sim.submit(Behavior("cooperative", work_s=6 * 3600))
    sim.run_until(START + timedelta(hours=2))
    sim.cancel(jid)
    sim.run_until(START + timedelta(hours=3))
    assert sim.violations == [] and sim.final_violations() == []
    assert sim.store.record(jid).state == JobState.cancelled


def test_a_release_wait_advances_the_pods_it_waits_for(tmp_path: Path) -> None:
    """The controller runs with the product's release waits: at the stop tick its first release
    sleeps (the sim's clock and pods move on), the pod saves within its 3 s and goes, and the
    release is confirmed in that same tick. With the unit tests' zero wait it would not be."""
    stop = START.replace(hour=7, minute=50) + timedelta(days=1)
    for wait, confirmed_at_stop in ((None, True), (0.0, False)):
        kw = None if wait is None else {"release_wait_s": wait}
        sim = SimCluster(tmp_path / str(wait), sched_cm(), start=START, seed=0, controller_kw=kw)
        jid = sim.submit(Behavior("cooperative", work_s=1.5 * WINDOW_S, save_s=3.0))
        sim.run_until(stop - timedelta(seconds=5))
        assert sim.sleeps == 0 and sim.store.record(jid).gpu_release == []
        sim.run_until(stop)  # the stop tick
        rec = sim.store.record(jid)
        assert sim.violations == []
        if confirmed_at_stop:
            assert 0 < sim.slept_s <= 10 and sim.sleeps >= 1
            assert [(g.at, g.outcome) for g in rec.gpu_release] == [(stop, "confirmed")]
            assert rec.active_job is None and rec.state == JobState.paused
        else:
            assert sim.sleeps == 0 and rec.gpu_release == [] and rec.active_job is not None
        sim.run_until(stop + timedelta(minutes=5))
        assert [g.outcome for g in sim.store.record(jid).gpu_release] == ["confirmed"]


def test_faults_lost_reply_stale_records_refused_delete_restart_and_clock_step(
    tmp_path: Path,
) -> None:
    """Every fault kind at once on a short run: the machinery works and the controller copes."""
    close = START.replace(hour=8) + timedelta(days=1)
    stop = close - timedelta(seconds=600)
    faults = Faults(lost_create_reply_rate=1.0, stale_record_reads=2,
                    restart_at=(stop - timedelta(seconds=30), stop + timedelta(seconds=30)),
                    clock_steps=((START + timedelta(hours=3), -300.0),))
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0, faults=faults)
    short = sim.submit(Behavior("cooperative", work_s=1800))
    refused = sim.submit(Behavior("cooperative", work_s=1800))
    faults.delete_refusals = frozenset({refused})
    long = sim.submit(Behavior("cooperative", work_s=1.2 * WINDOW_S))
    sim.run_until(START + timedelta(days=1, hours=14))
    assert sim.violations == []
    assert sim.final_violations() == []
    assert sim.restarts == 2
    # Every create's reply was lost, yet each segment has exactly one Job: adopted, not re-made.
    assert len(sim.kube.created) == 4 and len({m["metadata"]["name"] for m in sim.kube.created}) == 4
    for jid in (short, refused, long):
        assert sim.store.record(jid).state == JobState.succeeded
    assert [g.outcome for g in sim.store.record(refused).gpu_release] == ["failed"]
    assert any(e[1] == "LabGpuReleaseUnconfirmed" for e in sim.kube.events)


# ------------------------------------------------------------------------------ the checkers


def test_invariant_cap_fires_when_broken(tmp_path: Path) -> None:
    sim = SimCluster(tmp_path, sched_cm(caps="H100=1"), start=START, seed=0)
    jid = sim.submit(Behavior("cooperative", work_s=3600))
    sim.run_until(START + timedelta(hours=1, minutes=1))  # running since 20:00
    assert sim.violations == []
    name = seg_name(jid, 1)
    sim.kube.pods[name].append(KPod(f"{name}-dup", "running"))  # a second pod: 2 GPUs > cap 1
    sim.run_until(START + timedelta(hours=1, minutes=2))
    assert kinds(sim) == ["cap"] and sim.violations[0].detail.startswith("H100")


def test_invariant_window_fires_when_the_controller_starts_outside_the_oracles_window(
    tmp_path: Path,
) -> None:
    sim = SimCluster(tmp_path, sched_cm(windows="20:00-08:00"), start=START, seed=0)
    sim.kube.configmaps["lab-schedule"] = sched_cm(windows="18:00-08:00")  # not what was promised
    sim.submit(Behavior("cooperative", work_s=600))
    sim.run_until(START + timedelta(minutes=1))
    assert "window" in kinds(sim)


def test_invariant_no_stray_fires_for_a_job_with_no_directory(tmp_path: Path) -> None:
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    sim.submit(Behavior("cooperative", work_s=3600))
    sim.run_until(START + timedelta(hours=1, minutes=1))
    manifest = sim.kube.created[0]
    stray = "20261207-190000-ffffff"
    copy = {**manifest, "metadata": {**manifest["metadata"], "name": seg_name(stray, 1),
                                     "labels": {**manifest["metadata"]["labels"],
                                                "lab-job-id": stray}}}
    sim.kube.create_job(copy)
    sim.run_until(START + timedelta(hours=1, minutes=2))
    assert [(v.invariant, v.job_id) for v in sim.violations] == [("no_stray", stray)]


def test_invariant_terminal_stable_and_one_release_fire_on_a_bad_write(tmp_path: Path) -> None:
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    jid = sim.submit(Behavior("cooperative", work_s=600))
    sim.run_until(START + timedelta(hours=2))
    rec = sim.store.record(jid)
    assert rec.state == JobState.succeeded and sim.violations == []
    sim.store.write_record(rec.model_copy(update={
        "state": JobState.failed, "gpu_release": rec.gpu_release * 2}))
    assert sorted(kinds(sim)) == ["one_release", "terminal_stable"]


def test_final_violations_report_lost_progress_and_unfinished_jobs(tmp_path: Path) -> None:
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    jid = sim.submit(Behavior("cooperative", work_s=1.5 * WINDOW_S))
    sim.run_until(START + timedelta(hours=14))  # paused after its first window, progress saved
    (sim.store.job_dir(jid) / "checkpoint" / "progress").unlink()  # lost between windows
    sim.run_until(START + timedelta(days=1, hours=2))  # resumed from nothing, still running
    found = {v.invariant for v in sim.final_violations()}
    assert {"progress", "outcome"} <= found


# ------------------------------------------------------------------------------ run_soak


def test_run_soak_is_clean_and_replays_the_same_for_a_seed() -> None:
    sched = sched_cm(windows="00:00-06:00, 12:00-18:00", caps="H100=4")
    assert run_soak(3, days=1.5, jobs=8, faults=Faults(), schedule=sched) == []
    faulty = Faults(api_error_rate=0.05, lost_create_reply_rate=0.1, stale_record_reads=2)
    first = run_soak(3, days=1, jobs=6, faults=faulty, schedule=sched)
    assert first == run_soak(3, days=1, jobs=6, faults=faulty, schedule=sched)
