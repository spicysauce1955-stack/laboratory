"""The simulated cluster of ``tests/fakes/ocp_sim.py`` itself: its window oracle, its simulated pod
wrapper, and that each invariant checker can fail (a checker that never fires proves nothing)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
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
from lab.openshift.kube import KPod, KubeError
from lab.openshift.schedule import next_open, open_interval, schedule_from_configmap
from lab.openshift.state import VolumeStore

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


#: A boundary inside the DST change itself: 02:30 does not exist on spring-forward night (the gap,
#: 02:00-03:00 CET) and happens twice on fall-back night (the fold, 02:00-03:00).
GAP_FOLD = {**BERLIN, "windows": "02:30-05:00"}


def test_oracle_agrees_with_the_controllers_schedule_across_dst() -> None:
    """Across both 2026 DST weeks (endpoints outside the transition hours) the oracle has the
    controller's exact boundaries, and every 10 minutes the same answer on open and on the close
    -- a boundary inside the gap and the fold (``GAP_FOLD``) included."""
    for cm in (BERLIN, {**BERLIN, "windows": "mon-fri 20:00-08:00, sat,sun 00:00-24:00"},
               {**BERLIN, "windows": "01:00-04:00"}, GAP_FOLD):
        for first in (datetime(2026, 3, 25, tzinfo=UTC), datetime(2026, 10, 21, tzinfo=UTC)):
            last = first + timedelta(days=7)
            want = controller_stretches(cm, first, last)
            assert open_stretches(cm, first, last) == want, cm["windows"]
            for i in range(7 * 24 * 6):
                t = first + timedelta(minutes=10 * i)
                close = next((c for o, c in want if o <= t < c), None)
                assert oracle_open(cm, t) == (close is not None), (cm["windows"], t)
                assert oracle_close(cm, t) == close, (cm["windows"], t)


def test_gap_and_fold_boundaries_follow_the_documented_rule() -> None:
    """Both sides, against hand-derived instants (schedule.py: an ambiguous wall time is its first
    occurrence, one in a gap moves to the gap's end), so the agreement above is not two copies of
    one mistake: spring-forward night opens at the gap's end (03:00 CEST = 01:00 UTC) and is two
    hours long; fall-back night opens at the first 02:30 (CEST, 00:30 UTC) and is three and a half."""
    utc = UTC
    spring = (datetime(2026, 3, 29, 1, 0, tzinfo=utc), datetime(2026, 3, 29, 3, 0, tzinfo=utc))
    fall = (datetime(2026, 10, 25, 0, 30, tzinfo=utc), datetime(2026, 10, 25, 4, 0, tzinfo=utc))
    for first, night in ((datetime(2026, 3, 28, 12, tzinfo=utc), spring),
                         (datetime(2026, 10, 24, 12, tzinfo=utc), fall)):
        last = first + timedelta(days=1)
        assert controller_stretches(GAP_FOLD, first, last) == [night]
        assert open_stretches(GAP_FOLD, first, last) == [night]
        assert oracle_close(GAP_FOLD, night[0]) == night[1]
        assert not oracle_open(GAP_FOLD, night[0] - timedelta(seconds=1))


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


def test_a_delete_refused_every_tick_pins_no_ticks_memory(tmp_path: Path) -> None:
    """The controller retries a refused delete every tick, and FakeKube raises its stored 403 with
    a fresh traceback each time. Raising one instance again chained every tick's frames onto it,
    which kept each tick's records alive (6.5 GiB peak RSS over the long soak)."""
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    refused = sim.submit(Behavior("cooperative", work_s=600))
    sim.faults.delete_refusals = frozenset({refused})
    sim.run_until(START + timedelta(hours=6))
    name = seg_name(refused, 1)
    assert sim.kube.deleted.count(name) > 100  # retried every tick
    depth, tb = 0, sim.kube.delete_errors[name].__traceback__
    while tb is not None:
        depth, tb = depth + 1, tb.tb_next
    assert depth < 10


def test_a_refused_delete_frees_its_cap_slot_once_its_job_is_finished(tmp_path: Path) -> None:
    """S-1 end to end: on a cap of 1, a job whose deletes are refused no longer holds the
    model's queue once its segment has finished (its Completed pod holds no GPU). The job behind
    it runs in the same window; the refused job's release stays ``failed``, the one alarm."""
    sim = SimCluster(tmp_path, sched_cm(caps="H100=1"), start=START, seed=0)
    refused = sim.submit(Behavior("cooperative", work_s=600))
    behind = sim.submit(Behavior("cooperative", work_s=600))
    sim.faults.delete_refusals = frozenset({refused})
    sim.run_until(START + timedelta(hours=3))
    assert sim.violations == [] and sim.final_violations() == []
    for jid in (refused, behind):
        assert sim.store.record(jid).state == JobState.succeeded
    assert [g.outcome for g in sim.store.record(refused).gpu_release] == ["failed"]
    assert [g.outcome for g in sim.store.record(behind).gpu_release] == ["confirmed"]
    assert [e[1] for e in sim.kube.events] == ["LabGpuReleaseUnconfirmed"]
    assert seg_name(refused, 1) in sim.kube.jobs  # its Job lingers (no TTL in the sim)


def test_a_transient_delete_error_never_raises_the_alarm(tmp_path: Path) -> None:
    """Every delete answers a transient error -- a 503 or no answer -- unless the last one of
    that Job did (:attr:`Faults.delete_error_rate`). Segment ends (each deletes a finished Job)
    and stops at the close both retry it quietly: every release confirmed, no alarm (R10)."""
    sim = SimCluster(tmp_path, sched_cm(caps="H100=2"), start=START, seed=0,
                     faults=Faults(delete_error_rate=1.0))
    ids = [sim.submit(Behavior("cooperative", work_s=w)) for w in (600, 900, 1200, 1500)]
    ids.append(sim.submit(Behavior("cooperative", work_s=1.2 * WINDOW_S)))  # stopped at the close
    sim.run_until(START + timedelta(days=1, hours=14))
    assert sim.violations == [] and sim.final_violations() == []
    assert sim.kube.events == []
    assert set(sim.kube.delete_faults) == {"unavailable", "timeout"}
    assert sim.kube.delete_faults_unrefused == sum(sim.kube.delete_faults.values()) >= 6
    for jid in ids:
        rec = sim.store.record(jid)
        assert rec.state == JobState.succeeded
        assert {g.outcome for g in rec.gpu_release} == {"confirmed"}


def test_a_refused_delete_flapping_with_transient_errors_alarms_once(tmp_path: Path) -> None:
    """The refused job's delete is retried every tick; transient errors between its refusals say
    nothing new, so its release stays ``failed`` with one Event, and the job behind it runs."""
    sim = SimCluster(tmp_path, sched_cm(caps="H100=1"), start=START, seed=0,
                     faults=Faults(delete_error_rate=0.5))
    refused = sim.submit(Behavior("cooperative", work_s=600))
    behind = sim.submit(Behavior("cooperative", work_s=600))
    sim.faults.delete_refusals = frozenset({refused})
    sim.run_until(START + timedelta(hours=3))
    assert sim.violations == [] and sim.final_violations() == []
    assert sum(sim.kube.delete_faults.values()) > 20  # most of them on the refused job's retries
    assert [g.outcome for g in sim.store.record(refused).gpu_release] == ["failed"]
    assert sim.store.record(behind).state == JobState.succeeded
    assert [e[1] for e in sim.kube.events] == ["LabGpuReleaseUnconfirmed"]


# ------------------------------------------------------------------------------ the checkers


def test_invariant_alarm_fires_for_a_job_whose_deletes_were_never_refused(
    tmp_path: Path,
) -> None:
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    jid = sim.submit(Behavior("cooperative", work_s=600))
    sim.run_until(START + timedelta(hours=2))
    assert sim.final_violations() == []
    sim.kube.events.append((seg_name(jid, 1), "LabGpuReleaseUnconfirmed", "segment 1: unknown"))
    found = sim.final_violations()
    assert [(v.invariant, v.job_id) for v in found] == [("alarm", jid)]
    sim.faults.delete_refusals = frozenset({jid})  # a refused job's alarm is the point
    assert [v.invariant for v in sim.final_violations()] == ["release"]  # (confirmed, not failed)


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


def test_invariant_cap_is_checked_at_every_create(tmp_path: Path) -> None:
    """An over-cap create is seen even when the excess is gone by the tick's end (a release wait
    later in the same tick could otherwise hide it from the after-tick check)."""
    sim = SimCluster(tmp_path, sched_cm(caps="H100=1"), start=START, seed=0)
    sim.kube.configmaps["lab-schedule"] = sched_cm(caps="H100=2")  # the controller is told 2
    first = sim.submit(Behavior("cooperative", work_s=3600))
    second = sim.submit(Behavior("cooperative", work_s=3600))
    create = sim.kube.create_job

    def create_then_the_first_pod_goes(manifest: dict[str, Any]) -> None:
        create(manifest)
        if manifest["metadata"]["name"] == seg_name(second, 1):
            sim.kube.drop_pods(seg_name(first, 1))  # gone before the tick ends

    sim.kube.create_job = create_then_the_first_pod_goes  # type: ignore[method-assign]
    sim.run_until(START + timedelta(hours=1))  # the 20:00 tick creates both
    assert len(sim.kube.created) == 2
    assert kinds(sim) == ["cap"] and sim.violations[0].detail == "H100: 2 GPUs in pods, cap 1"


def test_invariant_window_fires_for_a_slice_too_short_by_the_oracle(tmp_path: Path) -> None:
    """The controller is told a 60 s grace (min slice 660 s): it starts at 20:45:30 with 870 s
    left, which the oracle's 600 s grace (min slice 1200 s) forbids. Same close: nothing else."""
    sim = SimCluster(tmp_path, sched_cm(windows="20:00-21:00"), start=START, seed=0)
    sim.kube.configmaps["lab-schedule"] = sched_cm(windows="20:00-21:00", grace=60)
    sim.run_until(START + timedelta(hours=1, minutes=45))
    jid = sim.submit(Behavior("cooperative", work_s=300))
    sim.run_until(START + timedelta(hours=1, minutes=46))
    assert [(v.invariant, v.job_id) for v in sim.violations] == [("window", jid)]
    assert sim.violations[0].detail.endswith("created with 870s left (min slice 1200s)")


def test_invariant_window_fires_for_a_wrong_window_close(tmp_path: Path) -> None:
    sim = SimCluster(tmp_path, sched_cm(windows="20:00-08:00"), start=START, seed=0)
    sim.kube.configmaps["lab-schedule"] = sched_cm(windows="20:00-09:00")  # closes an hour late
    jid = sim.submit(Behavior("cooperative", work_s=600))
    sim.run_until(START + timedelta(hours=1))
    assert [(v.invariant, v.job_id) for v in sim.violations] == [("window", jid)]
    assert "LAB_WINDOW_CLOSE_AT 2026-12-08T09:00:00+00:00, the oracle's close is " \
           "2026-12-08T08:00:00+00:00" in sim.violations[0].detail


def test_final_outcome_is_matched_exactly_not_by_substring(tmp_path: Path) -> None:
    """``exit code 1`` is not ``exit code 137`` or ``exit code 10``; a wrong state is wrong too.
    The bad records are written past the record hook, so only the final check can see them."""
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    fails = sim.submit(Behavior("fails", work_s=3600))
    ok = sim.submit(Behavior("cooperative", work_s=600))
    sim.run_until(START + timedelta(hours=3))
    assert sim.violations == [] and sim.final_violations() == []
    bad_fails = sim.store.record(fails)
    assert bad_fails.end_reason == "exit code 1"
    for wrong in ("exit code 137", "exit code 10", "an exit code 1"):
        VolumeStore.write_record(sim.store, bad_fails.model_copy(update={"end_reason": wrong}))
        found = sim.final_violations()
        assert [(v.invariant, v.job_id) for v in found] == [("outcome", fails)], wrong
        assert found[0].detail.startswith(f"fails: failed ({wrong}), expected failed (")
    VolumeStore.write_record(sim.store, bad_fails)
    good = sim.store.record(ok)
    VolumeStore.write_record(sim.store, good.model_copy(update={"state": JobState.failed}))
    assert [(v.invariant, v.job_id) for v in sim.final_violations()] == [("outcome", ok)]


def test_final_release_check_fires_for_each_bad_release(tmp_path: Path) -> None:
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    jid = sim.submit(Behavior("cooperative", work_s=600))
    sim.run_until(START + timedelta(hours=2))
    rec = sim.store.record(jid)
    assert rec.state == JobState.succeeded and sim.final_violations() == []
    released = rec.gpu_release[0]
    cases = {
        "segment 1: releases ['unknown'], expected ['confirmed']":
            {"gpu_release": [released.model_copy(update={"outcome": "unknown"})]},
        "segment 1: releases [], expected ['confirmed']": {"gpu_release": []},
        "segment 1: releases ['confirmed', 'confirmed'], expected ['confirmed']":
            {"gpu_release": [released, released]},
        "a release for segment 2, which had no Job":
            {"gpu_release": [released, released.model_copy(update={"segment": 2})]},
        f"terminal, yet still holds {seg_name(jid, 1)}": {"active_job": seg_name(jid, 1)},
    }
    for detail, update in cases.items():
        VolumeStore.write_record(sim.store, rec.model_copy(update=update))
        found = sim.final_violations()
        assert [(v.invariant, v.job_id, v.detail) for v in found] == [("release", jid, detail)]


def test_a_cancel_is_applied_at_the_first_tick_that_reads_it_even_with_listings_down(
    tmp_path: Path,
) -> None:
    """The controller finishes a cancelled job on the first tick that reads the schedule and the
    cancel list, whatever else fails then (the Job list, its pods): so that tick is when the
    cancel takes effect, and only a natural end by then may win over it."""
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    jid = sim.submit(Behavior("cooperative", work_s=6 * 3600))
    sim.run_until(START + timedelta(hours=2))  # running since 20:00
    sim.cancel(jid)
    sim.kube.list_error = KubeError(503, "simulated: lab jobs unlistable")
    sim.kube.pods_errors[seg_name(jid, 1)] = KubeError(503, "simulated: pods unlistable")
    sim.run_until(START + timedelta(hours=2, seconds=30))  # one tick
    assert sim.store.record(jid).state == JobState.cancelled
    assert sim.jobs[jid].cancel_effective_at is not None
    sim.kube.list_error = None
    sim.kube.pods_errors.clear()
    sim.run_until(START + timedelta(hours=3))
    assert sim.violations == [] and sim.final_violations() == []


def test_a_natural_end_inside_the_cancel_tick_before_the_cancel_is_applied_is_right(
    tmp_path: Path,
) -> None:
    """Two jobs cancelled together: the first one's release waits while its pod saves (8 s), and
    the second one's pod finishes on its own 3 s into that tick -- before the controller reaches
    its cancel. Succeeded is the right outcome for it, not a violation."""
    sim = SimCluster(tmp_path, sched_cm(), start=START, seed=0)
    slow = sim.submit(Behavior("cooperative", work_s=6 * 3600, save_s=8.0))
    # Its pod runs from 20:00:05, so it is done at 21:00:03: 3 s into the 21:00 tick.
    done = sim.submit(Behavior("cooperative", work_s=3600 - 2))
    sim.run_until(START + timedelta(hours=1, minutes=59, seconds=30))
    sim.cancel(slow)
    sim.cancel(done)
    sim.run_until(START + timedelta(hours=2))  # the 21:00 tick
    assert sim.store.record(slow).state == JobState.cancelled
    assert sim.store.record(done).state == JobState.succeeded
    assert sim.jobs[done].natural_at == START + timedelta(hours=2, seconds=3)
    sim.run_until(START + timedelta(hours=3))
    assert sim.violations == [] and sim.final_violations() == []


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
