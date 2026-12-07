"""The OpenShift controller's tick, against an in-memory cluster (``tests/fakes/fake_kube.py``).

The window in these tests is 20:00-08:00 UTC with a 600 s grace, so the controller stops segments
at 07:50 and every segment Job's deadline points there. GPU cap H100=4.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fakes.fake_kube import FakeKube
from fakes.ocp_world import (
    JID,
    OPEN,
    PROJECT,
    SETTINGS,
    World,
    make_spec,
    make_world,
    record_segment,
    sched_cm,
    seg_name,
    submit,
)
from pydantic import StrictStr, validate_call

from lab.models import JobState
from lab.openshift import kube as kube_mod
from lab.openshift.controller import (
    TICK_ERROR_MAX,
    Controller,
    TickSummary,
    release,
    run_forever,
    waiting_text,
)
from lab.openshift.kube import KPod, KubeError, PodIssue, job_phase, kjob_from
from lab.openshift.objects import (
    OcpJobSpec,
    OcpSettings,
    namespace_objects,
    segment_job,
)
from lab.openshift.state import BundleMissing, JobExists, JobRecord, VolumeStore

JID2 = "20261202-090500-d4e5f6"
JID3 = "20261202-091000-0a0b0c"
BEFORE = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)  # outside any window
CLOSE = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
STOP_AT = CLOSE - timedelta(seconds=600)
BETWEEN = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
NEXT_OPEN = datetime(2026, 12, 3, 21, 0, tzinfo=UTC)
NEXT_STOP_AT = datetime(2026, 12, 4, 7, 50, tzinfo=UTC)
#: The controller's wait for a finished segment's record (RECORD_GRACE_S).
GRACE = timedelta(seconds=120)


def env_of(manifest: dict[str, Any]) -> dict[str, str]:
    c = manifest["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e.get("value") for e in c["env"]}


def releases(store: VolumeStore, jid: str = JID) -> list[tuple[int, str]]:
    return [(g.segment, g.outcome) for g in store.record(jid).gpu_release]


@pytest.fixture
def w(tmp_path: Path) -> World:
    return make_world(tmp_path)


# ------------------------------------------------------------------------------ the brief's tests


def test_submit_outside_window_creates_no_job(w: World) -> None:
    submit(w.store)
    s = w.tick(BEFORE)
    assert w.kube.created == [] and s.started == [] and s.errors == []
    r = w.rec()
    assert r.state == JobState.queued and r.segments == 0 and r.active_job is None
    assert r.paused_reason == "waiting_for_window"


def test_window_open_creates_segment_job_with_deadline(w: World) -> None:
    submit(w.store)
    s = w.tick(OPEN)
    assert s.started == [JID] and s.errors == []
    [m] = w.kube.created
    name = seg_name(JID, 1)
    assert m["metadata"]["name"] == name
    assert m["spec"]["activeDeadlineSeconds"] == int((STOP_AT - OPEN).total_seconds()) == 39000
    env = env_of(m)
    assert env["LAB_WINDOW_CLOSE_AT"] == CLOSE.isoformat()  # the close itself; the pod subtracts
    assert env["LAB_SEGMENT"] == "1" and env["LAB_GRACE_S"] == "600"
    assert "LAB_TIMEOUT_REMAINING_S" not in env
    r = w.rec()
    assert r.state == JobState.running and r.segments == 1 and r.active_job == name
    assert r.active_started_at == OPEN and r.started_at == OPEN and r.paused_reason is None
    w.tick(OPEN + timedelta(minutes=1))
    assert len(w.kube.created) == 1  # one segment per window, not one per tick


def test_close_stops_and_confirms_release(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)  # the wrapper saves inside its grace before the pod goes
    s = w.tick(STOP_AT)
    assert s.stopped == [JID] and w.kube.deleted == [name]
    r = w.rec()
    assert r.active_job == name and r.state == JobState.running
    assert r.gpu_release == [] and w.kube.events == []  # in its grace: in progress, no alarm

    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT + timedelta(minutes=5),
                   saved=True, ckpt_bytes=1234)
    w.kube.drop_pods(name)
    s = w.tick(STOP_AT + timedelta(minutes=6))
    assert s.released == [name] and s.errors == [] and s.stopped == []
    r = w.rec()
    assert r.state == JobState.paused and r.paused_reason == "window_closed"
    assert r.active_job is None and r.ever_saved and r.last_checkpoint_bytes == 1234
    assert r.unsaved_pauses == 0
    assert releases(w.store) == [(1, "confirmed")]
    assert w.kube.events == []


def test_release_unknown_when_pods_linger_and_retried_next_tick(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)
    w.tick(STOP_AT)
    late = CLOSE + timedelta(minutes=2)  # past the close: the pod had all of its grace
    s = w.tick(late)
    assert releases(w.store) == [(1, "unknown")]
    assert w.rec().active_job == name  # never forgotten
    assert any(name in e and "unknown" in e for e in s.errors)
    deletes = w.kube.deleted.count(name)

    w.kube.drop_pods(name)
    s = w.tick(late + timedelta(seconds=30))
    assert w.kube.deleted.count(name) == deletes + 1  # retried
    assert s.released == [name]
    r = w.rec()
    assert releases(w.store) == [(1, "confirmed")]  # the same entry, upgraded: exactly one
    assert "unconfirmed" in (r.gpu_release[0].detail or "")
    assert r.active_job == name and r.state == JobState.running  # its record may yet show
    s = w.tick(late + timedelta(seconds=30) + GRACE)
    r = w.rec()
    assert r.active_job is None and r.state == JobState.paused  # our stop, no record: a pause
    assert releases(w.store) == [(1, "confirmed")] and s.released == []  # not re-reported


def test_release_failed_on_403(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.fail_delete(name, 403, 'jobs.batch "x" is forbidden')
    assert release(w.kube, name, wait_s=0, poll_s=0) == "failed"
    s = w.tick(STOP_AT)  # a definitive refusal is recorded at once, grace or not
    assert releases(w.store) == [(1, "failed")]
    assert w.rec().active_job == name
    assert any("failed" in e for e in s.errors)


def test_unconfirmed_release_emits_event(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.fail_delete(name, 403, "forbidden")
    w.tick(STOP_AT)
    [(job, reason, message)] = w.kube.events
    assert job == name and reason == "LabGpuReleaseUnconfirmed"
    assert w.kube.event_uids == [w.kube.jobs[name].uid]  # M5: the event names this Job object
    assert "segment 1" in message and "failed" in message
    w.tick(STOP_AT + timedelta(seconds=30))  # still refused: retried, but no second event
    assert w.kube.deleted.count(name) == 2
    assert len(w.kube.events) == 1


# ------------------------------------------------------------------------------ S-1: refused delete

#: What a let-go segment's release detail says (S-1).
GPUS_FREE = "no pod pending or running, so its GPUs are free"


def _queue_behind(w: World) -> str:
    """JID (4 GPUs: all of the H100 cap) running since OPEN, JID2 (4 GPUs) queued behind it."""
    submit(w.store, gpus=4)
    name = w.start_running()
    submit(w.store, JID2, gpus=4, minutes=5)
    w.tick(OPEN + timedelta(minutes=1))
    assert w.rec(JID2).paused_reason == "gpu_cap"
    return name


def test_a_refused_delete_of_a_finished_job_with_no_live_pod_frees_its_cap_slot(
    w: World,
) -> None:
    """S-1: a segment Job whose delete is refused never confirms its release, so it held its
    model's cap until the Job's TTL removed it -- an hour, for good if the TTL's delete is
    refused too -- and under strict oldest-first it held the model's whole queue. A finished Job
    makes no pod and its Completed pod holds no GPU: the segment is let go as after a confirmed
    release and the queue moves on that very tick, while the release stays ``failed`` (the Job
    object lingers, the delete permission is broken: that is what the alarm is for)."""
    name = _queue_behind(w)
    w.kube.fail_delete(name, 403, 'jobs.batch "x" is forbidden')
    at = OPEN + timedelta(hours=1)
    s = w.end_segment(JID, 1, "finished", at=at, started=OPEN, exit_code=0)
    assert [p.phase for p in w.kube.pods[name]] == ["succeeded"]  # kept, as on a cluster
    r = w.rec()
    assert r.state == JobState.succeeded and r.active_job is None
    assert s.started == [JID2] and w.rec(JID2).state == JobState.running  # the same tick
    assert name in w.kube.jobs  # the Job lingers: its delete was refused
    assert releases(w.store) == [(1, "failed")]
    detail = r.gpu_release[0].detail or ""
    assert "refused" in detail and f"finished (succeeded) with {GPUS_FREE}" in detail
    [(job, reason, message)] = w.kube.events
    assert (job, reason) == (name, "LabGpuReleaseUnconfirmed") and GPUS_FREE in message

    deletes = w.kube.deleted.count(name)
    s = w.tick(at + timedelta(seconds=30))  # still refused: retried every tick, no new alarm
    assert w.kube.deleted.count(name) == deletes + 1
    assert releases(w.store) == [(1, "failed")] and len(w.kube.events) == 1
    assert not any("stray" in e for e in s.errors)  # a retry of its own release, not a stray
    assert w.rec().active_job is None and w.rec(JID2).active_job == seg_name(JID2, 1)


def test_a_let_go_release_is_confirmed_in_place_by_the_retry_that_reads_a_404(w: World) -> None:
    """The release stays retried after the segment is let go: once the TTL controller has
    removed the Job (it is no longer listed) and the refusal is lifted, the retry reads a 404 with
    no pods and upgrades the entry to ``confirmed`` in place -- also for a job with nothing else
    left to do (finished, workspace removed), which would otherwise be read only hourly."""
    name = _queue_behind(w)
    w.kube.fail_delete(name, 403, "forbidden")
    at = OPEN + timedelta(hours=1)
    w.end_segment(JID, 1, "finished", at=at, started=OPEN, exit_code=0)
    w.tick(at + timedelta(seconds=30))
    assert w.rec().workspace_cleaned and releases(w.store) == [(1, "failed")]

    w.kube.drop_pods(name)  # the TTL controller's foreground delete: the pods, then the Job
    w.kube.remove_job(name)
    w.kube.delete_errors.clear()  # the policy that refused the delete was fixed
    s = w.tick(at + timedelta(minutes=1))
    assert s.released == [name]
    assert releases(w.store) == [(1, "confirmed")]  # the same entry, upgraded: exactly one
    detail = w.rec().gpu_release[0].detail or ""
    assert "already gone" in detail and "confirmed after an unconfirmed release (failed" in detail
    assert len(w.kube.events) == 1
    deletes = w.kube.deleted.count(name)
    s = w.tick(at + timedelta(minutes=1, seconds=30))
    assert w.kube.deleted.count(name) == deletes and s.released == []  # settled: no more retries


def test_a_release_refused_by_rbac_confirms_once_nothing_of_its_job_is_left(w: World) -> None:
    """RBAC answers 403 before it looks the object up, so a delete it refuses never reads the
    404 that would confirm the release -- the job would be read every tick, and gc refused,
    forever. Once the tick's listing succeeded without the Job (its TTL removed it) and it has no
    pods, nothing of it is left: the release confirms in place. Not while the listing failed
    (the Job may be there), nor while a pod of it remains."""
    name = _queue_behind(w)
    w.kube.fail_delete(name, 403, f'jobs.batch "{name}" is forbidden: User '
                       '"system:serviceaccount:ns1:lab-controller" cannot delete resource "jobs"')
    at = OPEN + timedelta(hours=1)
    w.end_segment(JID, 1, "finished", at=at, started=OPEN, exit_code=0)
    assert releases(w.store) == [(1, "failed")] and w.rec().active_job is None

    w.kube.remove_job(name)  # the Job is gone, a pod of it is not (yet)
    w.tick(at + timedelta(seconds=30))
    assert releases(w.store) == [(1, "failed")]
    w.kube.drop_pods(name)
    w.kube.list_error = KubeError(503, "the server is currently unable to handle the request")
    w.tick(at + timedelta(seconds=60))  # nothing listed: the Job may still be there
    assert releases(w.store) == [(1, "failed")]

    w.kube.list_error = None
    s = w.tick(at + timedelta(seconds=90))
    assert s.released == [name]
    assert releases(w.store) == [(1, "confirmed")]  # the same entry, upgraded: exactly one
    detail = w.rec().gpu_release[0].detail or ""
    assert "no longer listed and has no pods" in detail and "forbidden" in detail
    assert "confirmed after an unconfirmed release (failed" in detail
    assert len(w.kube.events) == 1
    deletes = w.kube.deleted.count(name)
    w.tick(at + timedelta(minutes=2))
    assert w.kube.deleted.count(name) == deletes  # settled: no more retries


def test_a_refused_delete_keeps_the_slot_while_the_job_has_not_finished(w: World) -> None:
    """A Job that has not finished can still make a pod -- here its pod's create is refused by
    the quota and retried -- so a refused delete keeps its slot exactly as before."""
    name = _queue_behind(w)
    w.kube.set_phase(name, "pending")
    w.kube.fail_pod_create(name, "exceeded quota: q, requested: pods=1, used: pods=4, "
                           "limited: pods=4", OPEN + timedelta(minutes=2))
    w.kube.fail_delete(name, 403, "forbidden")
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    w.tick(OPEN + timedelta(hours=1))
    r = w.rec()
    assert r.state == JobState.cancelled and r.active_job == name
    assert releases(w.store) == [(1, "failed")] and GPUS_FREE not in (r.gpu_release[0].detail or "")
    assert w.rec(JID2).paused_reason == "gpu_cap"
    w.tick(OPEN + timedelta(hours=1, seconds=30))
    assert w.rec().active_job == name and w.rec(JID2).paused_reason == "gpu_cap"


def test_a_refused_delete_keeps_the_slot_while_a_pod_of_the_finished_job_lives(w: World) -> None:
    """A finished Job whose pod is still pending or running (terminating, e.g. saving after its
    deadline) keeps the slot. Once that pod is gone the slot is freed; the entry recorded before
    keeps its outcome and gains the reason, with no second Event (the outcome did not change)."""
    name = _queue_behind(w)
    w.kube.fail_delete(name, 403, "forbidden")
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    now = OPEN + timedelta(hours=1)
    w.tick(now)  # the cancel's delete is refused: the Job still runs
    assert w.rec().active_job == name and releases(w.store) == [(1, "failed")]

    w.kube.jobs[name].phase = "deadline_exceeded"  # finished, but its pod is still terminating
    w.tick(now + timedelta(seconds=30))
    r = w.rec()
    assert r.active_job == name and w.rec(JID2).paused_reason == "gpu_cap"
    assert GPUS_FREE not in (r.gpu_release[0].detail or "")

    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=now + timedelta(seconds=40),
                   saved=True)
    w.kube.drop_pods(name)  # its pod is gone; the Job object stays (its delete was refused)
    s = w.tick(now + timedelta(minutes=1))
    r = w.rec()
    assert r.active_job is None and r.state == JobState.cancelled and s.started == [JID2]
    assert releases(w.store) == [(1, "failed")]
    assert f"finished (deadline_exceeded) with {GPUS_FREE}" in (r.gpu_release[0].detail or "")
    assert len(w.kube.events) == 1


def test_a_delete_that_did_not_complete_is_retried_quietly_inside_the_allowance(w: World) -> None:
    """A delete with no definitive answer (a 5xx) is usually a blip, and every segment end
    deletes a finished Job, so this path is hot: it raises no alarm and records nothing (R10).
    The slot is held for the allowance as before S-1, and the next tick's retry, accepted,
    confirms the release and frees the slot by the existing path."""
    name = _queue_behind(w)
    w.kube.fail_delete(name, 500, "etcdserver: request timed out")
    at = OPEN + timedelta(hours=1)
    s = w.end_segment(JID, 1, "finished", at=at, started=OPEN, exit_code=0)
    assert w.rec().state == JobState.succeeded and w.rec().active_job == name
    assert releases(w.store) == [] and w.kube.events == []  # no `unknown`, no Event
    assert not any("unconfirmed" in e for e in s.errors)
    assert s.started == [] and w.rec(JID2).paused_reason == "gpu_cap"
    w.kube.delete_errors.clear()
    s = w.tick(at + timedelta(seconds=30))
    assert name not in w.kube.jobs and s.released == [name]
    assert releases(w.store) == [(1, "confirmed")] and w.kube.events == []
    assert w.rec().active_job is None and s.started == [JID2]


def test_a_delete_that_keeps_failing_past_the_allowance_frees_a_finished_job(w: World) -> None:
    """A delete that still gets no answer once the allowance is over is reported as before
    (``unknown`` and the Event); and since its Job is finished with no live pod, the segment is
    let go then (S-1) -- the retry later confirms it in place."""
    name = _queue_behind(w)
    w.kube.fail_delete(name, 503, "the server is currently unable to handle the request")
    at = OPEN + timedelta(hours=1)
    w.end_segment(JID, 1, "finished", at=at, started=OPEN, exit_code=0)
    w.tick(at + timedelta(minutes=10))  # the allowance: grace 600 s + 60 s from the first delete
    assert w.rec().active_job == name and releases(w.store) == [] and w.kube.events == []
    s = w.tick(at + timedelta(minutes=11))
    assert w.rec().active_job is None and s.started == [JID2]
    assert releases(w.store) == [(1, "unknown")]
    detail = w.rec().gpu_release[0].detail or ""
    assert "did not complete" in detail and f"finished (succeeded) with {GPUS_FREE}" in detail
    [(job, reason, _)] = w.kube.events
    assert (job, reason) == (name, "LabGpuReleaseUnconfirmed")
    w.kube.delete_errors.clear()
    s = w.tick(at + timedelta(minutes=11, seconds=30))
    assert s.released == [name] and releases(w.store) == [(1, "confirmed")]
    assert len(w.kube.events) == 1


def test_an_unanswered_delete_at_the_allowance_edge_confirms_once_nothing_is_left(
    w: World,
) -> None:
    """A pod saving through its grace keeps the release in progress until the allowance's last
    tick; if that tick's delete gets no answer, the alarm used to fire on a healthy stop (R10).
    The Job is gone from this tick's listing and has no pods: nothing of it is left, so the
    release confirms (the same evidence a refused let-go segment's retry confirms on)."""
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)
    w.tick(STOP_AT)
    edge = CLOSE + timedelta(seconds=60)  # the allowance: min(stop + grace, close) + 60 s
    w.tick(edge - timedelta(seconds=30))
    assert w.rec().active_job == name and releases(w.store) == []
    w.kube.drop_pods(name)  # the pod is gone, and with it the Job (a foreground delete)
    w.kube.fail_delete(name, 503, "the server is currently unable to handle the request")
    s = w.tick(edge)
    assert releases(w.store) == [(1, "confirmed")] and w.kube.events == []
    assert "no longer listed and has no pods" in (w.rec().gpu_release[0].detail or "")
    assert s.released == [name]


def test_a_single_unanswered_delete_past_the_allowance_is_retried_before_the_alarm(
    w: World,
) -> None:
    """Past the allowance with its pod still there, one delete with no answer is retried before
    it is reported; a second in a row is (the pod is still there and the API still silent)."""
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)
    w.tick(STOP_AT)
    late = CLOSE + timedelta(minutes=2)  # past the allowance, its pod still saving
    w.kube.fail_delete(name, 503, "the server is currently unable to handle the request")
    w.tick(late)
    assert releases(w.store) == [] and w.kube.events == []
    w.tick(late + timedelta(seconds=30))
    assert releases(w.store) == [(1, "unknown")] and len(w.kube.events) == 1
    w.kube.delete_errors.clear()
    w.kube.drop_pods(name)
    s = w.tick(late + timedelta(seconds=60))
    assert releases(w.store) == [(1, "confirmed")] and s.released == [name]


def test_a_retry_never_downgrades_a_failed_release_or_drops_its_note(w: World) -> None:
    """A let-go segment's delete is retried every tick; a retry that gets no answer (a 5xx) says
    nothing new about a refusal, so the entry stays ``failed`` with its note, and the alarm is
    not raised again -- one per refusal, not one per flap."""
    name = _queue_behind(w)
    w.kube.fail_delete(name, 403, "forbidden")
    at = OPEN + timedelta(hours=1)
    w.end_segment(JID, 1, "finished", at=at, started=OPEN, exit_code=0)
    assert releases(w.store) == [(1, "failed")] and len(w.kube.events) == 1
    for k, status in enumerate((503, None, 403, 500), start=1):  # 5xx, no answer, refused, 5xx
        w.kube.fail_delete(name, status, "flaky")
        w.tick(at + k * timedelta(seconds=30))
        r = w.rec()
        assert releases(w.store) == [(1, "failed")], status
        detail = r.gpu_release[0].detail or ""
        assert "refused" in detail and GPUS_FREE in detail, (status, detail)
        assert len(w.kube.events) == 1, status


def test_a_release_found_refused_on_a_retry_keeps_its_note(w: World) -> None:
    """``unknown`` (no answer for the whole allowance) becoming ``failed`` (refused) is news --
    the alarm is raised for it -- and the entry keeps saying why the segment was let go."""
    name = _queue_behind(w)
    w.kube.fail_delete(name, 503, "unavailable")
    at = OPEN + timedelta(hours=1)
    w.end_segment(JID, 1, "finished", at=at, started=OPEN, exit_code=0)
    w.tick(at + timedelta(minutes=11))  # past the allowance: let go, `unknown` with the note
    assert releases(w.store) == [(1, "unknown")] and w.rec().active_job is None
    w.kube.fail_delete(name, 403, "forbidden")
    w.tick(at + timedelta(minutes=11, seconds=30))
    assert releases(w.store) == [(1, "failed")]
    detail = w.rec().gpu_release[0].detail or ""
    assert "refused" in detail and f"finished (succeeded) with {GPUS_FREE}" in detail
    assert [reason for _, reason, _ in w.kube.events] == ["LabGpuReleaseUnconfirmed"] * 2


def test_paused_segment_resumes_next_window_as_segment_2(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.set_phase(name, "deadline_exceeded")
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT + timedelta(minutes=4),
                   saved=True, ckpt_bytes=10)
    w.kube.drop_pods(name)
    w.tick(STOP_AT + timedelta(minutes=5))
    assert w.rec().state == JobState.paused and releases(w.store) == [(1, "confirmed")]

    w.tick(BETWEEN)
    assert len(w.kube.created) == 1 and w.rec().paused_reason == "window_closed"

    s = w.tick(NEXT_OPEN)
    assert s.started == [JID]
    m2 = w.kube.created[-1]
    assert m2["metadata"]["name"] == seg_name(JID, 2)
    assert env_of(m2)["LAB_SEGMENT"] == "2"
    assert m2["spec"]["activeDeadlineSeconds"] == int((NEXT_STOP_AT - NEXT_OPEN).total_seconds())
    r = w.rec()
    assert r.state == JobState.running and r.segments == 2 and r.active_job == seg_name(JID, 2)
    assert r.started_at == OPEN and r.active_started_at == NEXT_OPEN


def test_deadline_exceeded_without_record_is_paused(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.set_phase(name, "deadline_exceeded")
    w.kube.drop_pods(name)  # the wrapper died without a record
    w.tick(STOP_AT + timedelta(minutes=11))
    assert w.rec().state == JobState.running  # its record gets RECORD_GRACE_S to show
    s = w.tick(STOP_AT + timedelta(minutes=11) + GRACE)
    r = w.rec()
    assert r.state == JobState.paused and r.paused_reason == "window_closed"
    assert r.end_reason is None and r.unsaved_pauses == 0  # no evidence it could have saved
    assert releases(w.store) == [(1, "confirmed")] and s.finished == []


@pytest.mark.parametrize("how", ["failed", "missing"])
def test_pod_lost_is_failed(w: World, how: str) -> None:
    submit(w.store)
    name = w.start_running()
    if how == "failed":
        w.kube.set_phase(name, "failed")  # the pod stays, terminated: no record can still come
    else:
        w.kube.remove_job(name)
        w.kube.drop_pods(name)
    now = OPEN + timedelta(hours=1)
    s = w.tick(now)
    assert w.rec().state == JobState.running and s.finished == []  # its record may yet show
    s = w.tick(now + GRACE)
    r = w.rec()
    assert r.state == JobState.failed and r.end_reason == f"pod lost: {how}"
    assert r.terminal_at == now + GRACE and r.ended_at == now and s.finished == [JID]
    assert releases(w.store) == [(1, "confirmed")] and r.active_job is None


def test_finished_rc0_succeeds_and_sums_gpu_seconds(w: World) -> None:
    submit(w.store, gpus=2)
    w.start_running()
    s1_start, s1_end = OPEN + timedelta(seconds=30), STOP_AT + timedelta(minutes=3)
    w.kube.set_phase(seg_name(JID, 1), "deadline_exceeded")
    record_segment(w.store, JID, 1, "paused", started=s1_start, ended=s1_end,
                   entry_started=s1_start + timedelta(minutes=2), run_seconds=1000.0, saved=True)
    w.kube.drop_pods(seg_name(JID, 1))
    w.tick(STOP_AT + timedelta(minutes=5))

    w.start_running(at=NEXT_OPEN, segment=2)
    s2_start, s2_end = NEXT_OPEN + timedelta(seconds=20), NEXT_OPEN + timedelta(hours=2)
    record_segment(w.store, JID, 2, "finished", started=s2_start, ended=s2_end, exit_code=0,
                   run_seconds=500.0)
    w.kube.set_phase(seg_name(JID, 2), "succeeded")
    now = s2_end + timedelta(seconds=30)
    s = w.tick(now)
    assert s.finished == [JID]
    r = w.rec()
    assert r.state == JobState.succeeded and r.exit_code == 0 and r.end_reason == "completed"
    assert r.ended_at == s2_end and r.terminal_at == now
    assert r.run_seconds == pytest.approx(1500.0)  # entrypoint time: the run-time budget
    held = (s1_end - s1_start).total_seconds() + (s2_end - s2_start).total_seconds()
    assert r.gpu_seconds == pytest.approx(held * 2)  # GPUs are held during setup too (R17)
    assert releases(w.store) == [(1, "confirmed"), (2, "confirmed")]
    assert r.active_job is None


def test_cancel_configmap_finishes_job(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    submit(w.store, JID2, minutes=5)
    w.kube.configmaps["lab-cancel"] = {JID: "2026-12-02T22:00:00+00:00", JID2: ""}
    s = w.tick(OPEN + timedelta(hours=1))
    assert name in w.kube.deleted and s.stopped == [JID]
    assert sorted(s.finished) == sorted([JID, JID2])
    for jid in (JID, JID2):
        r = w.rec(jid)
        assert r.state == JobState.cancelled and r.end_reason == "cancelled by user"
        assert r.terminal_at == OPEN + timedelta(hours=1)
    assert releases(w.store) == [(1, "confirmed")] and releases(w.store, JID2) == []
    assert w.rec(JID2).active_job is None
    assert w.rec(JID).active_job == name  # released; its record (accounting) may yet show
    w.tick(NEXT_OPEN)
    assert len(w.kube.created) == 1  # a cancelled job never starts again
    assert w.rec(JID).active_job is None and releases(w.store) == [(1, "confirmed")]


def test_one_job_api_error_does_not_block_others(w: World) -> None:
    for i, jid in enumerate((JID, JID2, JID3)):
        submit(w.store, jid, minutes=i)
    w.kube.fail_create(JID, 500, "etcdserver: request timed out")
    (w.store.job_dir(JID3) / "spec.json").write_text("{not json")
    s = w.tick(OPEN)
    assert [m["metadata"]["labels"]["lab-job-id"] for m in w.kube.created] == [JID2]
    assert any(JID in e and "timed out" in e for e in s.errors)
    assert any(JID3 in e for e in s.errors)
    assert w.rec(JID).state == JobState.queued and w.rec(JID2).state == JobState.running

    # Ingest side: JID2's pods can't be listed, JID (started now) finishes cleanly regardless.
    w.kube.create_errors.clear()
    s = w.tick(OPEN + timedelta(minutes=1))
    assert JID in s.started
    w.kube.remove_job(seg_name(JID2, 1))
    w.kube.pods_errors[seg_name(JID2, 1)] = KubeError(503, "unavailable")
    record_segment(w.store, JID, 1, "finished", started=OPEN, ended=OPEN + timedelta(hours=1),
                   exit_code=0)
    w.kube.set_phase(seg_name(JID, 1), "succeeded")
    s = w.tick(OPEN + timedelta(hours=1, minutes=1))
    assert w.rec(JID).state == JobState.succeeded
    assert w.rec(JID2).state == JobState.running and w.rec(JID2).active_job == seg_name(JID2, 1)
    assert any(JID2 in e and "unavailable" in e for e in s.errors)


def test_state_write_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = VolumeStore(tmp_path)
    submit(store)
    before = store.record(JID)
    after = before.model_copy(update={"state": JobState.running, "segments": 1})

    def killed(src: Any, dst: Any) -> None:
        raise OSError("controller killed between the temp write and the rename")

    with monkeypatch.context() as m:
        m.setattr(os, "replace", killed)
        with pytest.raises(OSError):
            store.write_record(after)
    assert store.record(JID) == before
    store.write_record(after)
    assert store.record(JID) == after


def test_checkpoint_gc_after_ttl(w: World) -> None:
    for jid, age_days in ((JID, 8), (JID2, 6)):
        submit(w.store, jid)
        ckpt = w.store.job_dir(jid) / "checkpoint"
        (ckpt / "sub").mkdir(parents=True)
        (ckpt / "sub" / "state.pt").write_bytes(b"weights")
        ended = OPEN - timedelta(days=age_days)
        w.store.write_record(w.rec(jid).model_copy(
            update={"state": JobState.succeeded, "terminal_at": ended, "ended_at": ended}))
    w.tick(OPEN)
    assert not (w.store.job_dir(JID) / "checkpoint").exists()
    assert (w.store.job_dir(JID) / "spec.json").exists()  # only checkpoint/ goes
    assert (w.store.job_dir(JID2) / "checkpoint" / "sub" / "state.pt").exists()


# ------------------------------------------------------------------------------ S-3: close stops first


class OrderedStore(VolumeStore):
    """A volume that logs the reads S-3 is about -- the listing of the jobs (a ``state.json``
    stat per job), each ``state.json`` and ``spec.json`` -- into ``log``: given
    :attr:`FakeKube.history`, the same list as the Job deletes, in call order."""

    def __init__(self, root: Path, log: list[tuple[str, str]]) -> None:
        super().__init__(root)
        self.log = log

    def job_ids(self) -> list[str]:
        self.log.append(("job_ids", ""))
        return super().job_ids()

    def record(self, job_id: str) -> JobRecord:
        self.log.append(("state.json", job_id))
        return super().record(job_id)

    def spec(self, job_id: str) -> OcpJobSpec:
        self.log.append(("spec.json", job_id))
        return super().spec(job_id)


#: Queued jobs on either side of the live ones in job-id order (the order a tick reads them in).
QUEUED = [f"2026120{1 if i % 2 else 3}-12{i:04d}-{i:06x}" for i in range(40)]


def _ordered_world(tmp_path: Path) -> World:
    kube = FakeKube(configmaps={"lab-schedule": sched_cm(), "lab-cancel": {}})
    return make_world(tmp_path, kube, store=OrderedStore(tmp_path / "lab-data", kube.history))


def _submit_queue(w: World) -> None:
    """:data:`QUEUED`, 2 GPUs each, submitted after the live jobs: held at ``gpu_cap`` (strict
    oldest-first, no backfill) while those run."""
    for i, jid in enumerate(QUEUED):
        submit(w.store, jid, gpus=2, minutes=10 + i)


def _reads_of(log: list[tuple[str, str]], jids: list[str]) -> list[int]:
    """Where ``log`` lists the jobs (stats every ``state.json``) or reads a file of ``jids``."""
    return [i for i, (what, jid) in enumerate(log)
            if what == "job_ids" or (what in ("state.json", "spec.json") and jid in jids)]


def test_a_close_tick_deletes_the_live_segment_before_reading_the_queue(tmp_path: Path) -> None:
    """S-3: a tick read every unsettled job's ``state.json`` and ``spec.json`` before its first
    close delete -- modelled ~5 s at 500 jobs, ~19 s at 2000 -- which the documented bound (a
    tick late, plus 20 s of release waits) left out. At ``close - grace`` the controller now
    reads only the jobs the Job listing shows holding a live segment, stops them, and only then
    lists and reads the rest and runs the full decision as before."""
    w = _ordered_world(tmp_path)
    submit(w.store, gpus=3)
    _submit_queue(w)
    name = w.start_running()
    assert w.rec(QUEUED[0]).paused_reason == "gpu_cap"
    w.kube.linger(name)  # it saves inside its grace: the record keeps the stop under way
    w.kube.history.clear()
    s = w.tick(STOP_AT)
    log = list(w.kube.history)
    first_delete = log.index(("delete", name))
    reads = _reads_of(log, QUEUED)
    assert reads and first_delete < min(reads), log[:first_delete + 3]
    assert log[:first_delete] == [("state.json", JID), ("spec.json", JID)]
    assert s.stopped == [JID] and w.kube.deleted == [name]  # once
    # The full decision still ran, over every job, on the stopped job's record as the stop left it.
    assert all(w.rec(jid).paused_reason == "waiting_for_window" for jid in QUEUED)
    r = w.rec()
    assert r.active_job == name and r.release_started_at == STOP_AT and r.state == JobState.running
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT + timedelta(minutes=5),
                   saved=True)
    w.kube.drop_pods(name)
    s = w.tick(STOP_AT + timedelta(minutes=6))
    assert s.released == [name] and s.stopped == [] and w.kube.deleted == [name, name]
    r = w.rec()
    assert r.state == JobState.paused and r.active_job is None
    assert releases(w.store) == [(1, "confirmed")]


def test_a_close_tick_stops_every_live_segment_once_before_the_queue(tmp_path: Path) -> None:
    """The close-time pass decides its stops with decide()'s own rules -- the window's close,
    a cancel, an expiry of a segment that never ran (F15) -- and applies them with the finishes
    that go with them. The full decision after it sees those records as written: it stops no
    job twice and finishes none twice."""
    w = _ordered_world(tmp_path)
    expires = OPEN + timedelta(minutes=6)
    submit(w.store)  # running: cancelled before the close
    submit(w.store, JID2, minutes=1)  # running: stopped for the close, saving in its grace
    w.store.put_bundle(JID3, b"code bundle")  # its pod never leaves Pending, and it expires
    w.store.put_spec(make_spec(JID3, minutes=2).model_copy(update={"expires_at": expires}))
    _submit_queue(w)
    s = w.tick(OPEN)
    assert sorted(s.started) == sorted([JID, JID2, JID3])
    names = {jid: seg_name(jid, 1) for jid in (JID, JID2, JID3)}
    w.kube.set_phase(names[JID], "running")
    w.kube.set_phase(names[JID2], "running")
    w.kube.linger(names[JID2])
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    w.kube.history.clear()
    s = w.tick(STOP_AT)
    log = list(w.kube.history)
    deletes = [i for i, (what, _) in enumerate(log) if what == "delete"]
    assert sorted(log[i][1] for i in deletes) == sorted(names.values())  # each once
    assert max(deletes) < min(_reads_of(log, QUEUED)), log
    assert sorted(s.stopped) == sorted(names) and len(s.stopped) == 3
    assert sorted(s.finished) == sorted([JID, JID3]) and len(s.finished) == 2
    assert w.rec().state == JobState.cancelled and w.rec().end_reason == "cancelled by user"
    r3 = w.rec(JID3)
    assert r3.state == JobState.failed and r3.end_reason == "expired before finishing"
    r2 = w.rec(JID2)
    assert r2.state == JobState.running and r2.release_started_at == STOP_AT
    assert all(w.rec(jid).paused_reason == "waiting_for_window" for jid in QUEUED)
    assert w.tick(STOP_AT + timedelta(seconds=30)).stopped == []  # retries only, not stops


def test_an_open_window_tick_reads_every_job_before_any_stop(tmp_path: Path) -> None:
    """In an open window nothing changes: the jobs are listed and every one read, in job-id
    order, before a stop (here a cancel's) is decided and sent."""
    w = _ordered_world(tmp_path)
    submit(w.store, gpus=3)
    _submit_queue(w)
    name = w.start_running()
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    w.kube.history.clear()
    s = w.tick(OPEN + timedelta(hours=1))
    log = list(w.kube.history)
    first_delete = log.index(("delete", name))
    every = sorted([JID, *QUEUED])
    assert log[:first_delete] == [("job_ids", ""), *(
        (f, jid) for jid in every for f in ("state.json", "spec.json"))]
    assert s.stopped == [JID] and w.kube.deleted == [name] and s.finished == [JID]


def test_the_tick_carries_on_with_the_record_the_close_pass_wrote(w: World) -> None:
    """No lost update: what follows the close-time pass works on the record that pass wrote. A
    segment waiting for a GPU at the close is stopped there (``release_started_at``, saved before
    the delete); the waiting reason it had is then cleared by the tick's later step on *that*
    record -- on a copy read before the stop, the same step would ask the pod again, set a
    reason, and write the stop away."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.unschedulable(name, "0/12 nodes are available: 12 Insufficient nvidia.com/gpu.")
    w.tick(OPEN + timedelta(minutes=1))
    assert w.rec().waiting_reason is not None
    w.kube.linger(name)
    s = w.tick(STOP_AT)
    r = w.rec()
    assert s.stopped == [JID] and w.kube.deleted == [name]
    assert r.release_started_at == STOP_AT and r.active_job == name and r.waiting_reason is None


def test_a_close_tick_observes_a_live_segment_before_it_stops_it(w: World) -> None:
    """The close-time pass observes before it decides, as the full decision does: a segment
    whose Job ended at its deadline with no record readable yet is awaiting that record, and its
    Job (the pod log is the record's fallback) is not deleted under it."""
    submit(w.store)
    name = w.start_running()
    w.kube.set_phase(name, "deadline_exceeded")  # its pod ended; the record is not visible yet
    w.tick(STOP_AT)
    assert w.kube.deleted == [] and w.rec().active_job == name
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT, saved=True)
    w.tick(STOP_AT + timedelta(seconds=30))
    r = w.rec()
    assert r.state == JobState.paused and r.ever_saved and w.kube.deleted == [name]


def test_a_live_job_unreadable_at_the_close_is_reported_once(tmp_path: Path) -> None:
    """A job the close-time pass cannot read is left to the full read, which reports it as
    before -- once -- and holds the starts its live segment's GPUs make uncountable."""
    w = _ordered_world(tmp_path)
    submit(w.store)
    w.start_running()
    (w.store.job_dir(JID) / "spec.json").write_text("{not json")
    s = w.tick(STOP_AT)
    assert sum(f"{JID}: unreadable state, skipped" in e for e in s.errors) == 1, s.errors
    assert any(e.startswith("starts held: ") for e in s.errors)
    assert w.kube.deleted == []  # as before: a job that can't be read is not acted on


def test_a_close_tick_with_the_jobs_unlistable_still_stops_after_the_reads(w: World) -> None:
    """Without the Job listing the live jobs are unknown: the tick reads every job and the full
    decision stops them, as before."""
    submit(w.store)
    name = w.start_running()
    w.kube.list_error = KubeError(500, "etcdserver: request timed out")
    s = w.tick(STOP_AT)
    assert s.stopped == [JID] and w.kube.deleted == [name]


# ------------------------------------------------------------------------------ F7: workspaces

#: What a finished job keeps on the volume: its results, logs, records, spec, bundle and
#: checkpoint (removed by the TTL, as before). Only ``venv/`` and ``code/`` go.
KEPT = ("run/results.csv", "checkpoint/state.pt", "logs.txt", "segments.jsonl", "spec.json",
        "state.json", "code.tar.gz")


def make_workspace(store: VolumeStore, jid: str = JID) -> Path:
    """What a segment pod leaves in its job directory: ``code/`` (the extracted bundle), ``venv/``
    (its packages, a link among them), results, a checkpoint and the log."""
    d = store.job_dir(jid)
    pkg = d / "venv" / "lib" / "python3.12" / "site-packages" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("x = 1\n")
    (d / "venv" / "bin").mkdir()
    os.symlink("/usr/bin/python3", d / "venv" / "bin" / "python")
    (d / "code" / "src").mkdir(parents=True)
    (d / "code" / "src" / "train.py").write_text("print(1)\n")
    (d / "run").mkdir(exist_ok=True)
    (d / "run" / "results.csv").write_text("a\n1\n")
    (d / "checkpoint").mkdir(exist_ok=True)
    (d / "checkpoint" / "state.pt").write_bytes(b"weights")
    (d / "logs.txt").write_text("hello\n")
    (d / "segments.jsonl").touch()
    return d


def test_terminal_job_workspace_is_cleaned_once(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """F7 (live): a finished job kept its ``venv/`` (a full copy of its packages) and ``code/``
    until ``lab openshift gc``. Once it is terminal and its pods are confirmed gone, the
    controller removes both -- and only those -- and records it, so neither a later tick nor a
    restarted controller walks it again."""
    submit(w.store)
    submit(w.store, JID2, minutes=5)
    w.store.write_record(w.rec(JID2).model_copy(update={  # cancelled before it ever ran
        "state": JobState.cancelled, "terminal_at": BEFORE, "ended_at": BEFORE}))
    w.start_running()
    d = make_workspace(w.store)
    s = w.end_segment(JID, 1, "finished", at=OPEN + timedelta(hours=1), started=OPEN, exit_code=0)
    r = w.rec()
    assert r.state == JobState.succeeded and r.active_job is None and s.errors == []
    assert not (d / "venv").exists() and not (d / "code").exists()
    for rel in KEPT:
        assert (d / rel).exists(), rel
    assert r.workspace_cleaned is True
    assert w.rec(JID2).workspace_cleaned is True  # nothing to remove: a vanished dir is fine

    def twice(*a: Any, **k: Any) -> bool:
        raise AssertionError("a cleaned workspace was walked again")

    monkeypatch.setattr(w.store, "remove_workspace", twice)
    assert w.tick(OPEN + timedelta(hours=2)).errors == []
    restarted = Controller(w.store, w.kube, SETTINGS, release_wait_s=0.0, release_poll_s=0.0)
    assert restarted.tick(OPEN + timedelta(hours=3)).errors == []


def test_paused_job_keeps_its_venv(w: World) -> None:
    """A paused job resumes into its venv and code at the next window: never removed."""
    submit(w.store)
    name = w.start_running()
    d = make_workspace(w.store)
    w.kube.set_phase(name, "deadline_exceeded")
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT + timedelta(minutes=4),
                   saved=True, ckpt_bytes=7)
    w.kube.drop_pods(name)
    w.tick(STOP_AT + timedelta(minutes=5))
    w.tick(BETWEEN)
    r = w.rec()
    assert r.state == JobState.paused and r.active_job is None
    assert (d / "venv" / "bin").is_dir() and (d / "code" / "src" / "train.py").is_file()
    assert r.workspace_cleaned is False
    w.start_running(at=NEXT_OPEN, segment=2)
    assert (d / "venv" / "bin").is_dir() and (d / "code" / "src" / "train.py").is_file()


def test_a_finished_job_keeps_its_venv_until_its_pods_are_gone(w: World) -> None:
    """Terminal is not enough: a pod still holding the segment (its delete unconfirmed) may
    still be running out of ``venv/``. The workspace goes once the release is confirmed."""
    submit(w.store)
    name = w.start_running()
    d = make_workspace(w.store)
    w.kube.linger(name)
    now = OPEN + timedelta(hours=1)
    w.end_segment(JID, 1, "finished", at=now, started=OPEN, exit_code=0)
    r = w.rec()
    assert r.state == JobState.succeeded and r.active_job == name  # release in progress
    assert (d / "venv").is_dir() and (d / "code").is_dir() and not r.workspace_cleaned
    w.kube.drop_pods(name)
    w.tick(now + timedelta(seconds=30))
    r = w.rec()
    assert r.active_job is None and r.workspace_cleaned
    assert not (d / "venv").exists() and not (d / "code").exists()


def test_workspace_cleanup_errors_do_not_break_a_tick(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A removal that fails is said in the tick's errors and retried next tick; it never stops
    another job's start, nor another finished job's cleanup."""
    for jid, minutes in ((JID, 0), (JID2, 5), (JID3, 10)):
        submit(w.store, jid, minutes=minutes)
    for jid in (JID, JID3):
        make_workspace(w.store, jid)
        w.store.write_record(w.rec(jid).model_copy(update={
            "state": JobState.failed, "terminal_at": BEFORE, "ended_at": BEFORE}))
    real = w.store.remove_workspace

    def broken(job_id: str, **kw: Any) -> bool:
        if job_id == JID:
            raise PermissionError(13, "Permission denied", "venv/lib")
        return real(job_id, **kw)

    monkeypatch.setattr(w.store, "remove_workspace", broken)
    s = w.tick(OPEN)
    assert s.started == [JID2]
    [err] = s.errors
    assert err.startswith(f"{JID}: ") and "venv/" in err and "Permission denied" in err
    assert not w.rec(JID).workspace_cleaned and (w.store.job_dir(JID) / "venv").is_dir()
    assert w.rec(JID).state == JobState.failed
    assert w.rec(JID3).workspace_cleaned and not (w.store.job_dir(JID3) / "venv").exists()

    monkeypatch.setattr(w.store, "remove_workspace", real)
    s = w.tick(OPEN + timedelta(seconds=30))
    assert s.errors == [] and w.rec(JID).workspace_cleaned
    assert not (w.store.job_dir(JID) / "venv").exists()


def test_workspace_cleanup_is_bounded_per_tick(tmp_path: Path) -> None:
    """On EFS each entry removed is a round trip and a CUDA venv has thousands: a tick spends at
    most ``workspace_budget_s`` on it, so it never holds up the next tick's stops at a window's
    close; what is left is removed on later ticks."""
    w = make_world(tmp_path, workspace_budget_s=0.0)
    submit(w.store)
    d = make_workspace(w.store)
    w.store.write_record(w.rec().model_copy(update={
        "state": JobState.failed, "terminal_at": BEFORE, "ended_at": BEFORE}))
    assert w.tick(BEFORE).errors == []
    assert (d / "venv").is_dir() and not w.rec().workspace_cleaned
    w.c.workspace_budget_s = 10.0
    w.tick(BEFORE + timedelta(seconds=30))
    assert not (d / "venv").exists() and w.rec().workspace_cleaned


def test_remove_workspace_resumes_after_its_deadline_and_never_follows_links(
    tmp_path: Path
) -> None:
    store = VolumeStore(tmp_path / "lab-data")
    submit(store)
    d = make_workspace(store)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "keep.txt").write_text("not the job's")
    os.symlink(outside, d / "venv" / "lib" / "linked-dir")
    for i in range(5):
        (d / "venv" / "lib" / f"m{i}.py").write_text("")
    calls = iter(range(10_000))
    assert store.remove_workspace(JID, until=3, clock=lambda: next(calls)) is False
    assert (d / "venv" / "lib").is_dir()  # stopped part-way; the rest is still there
    assert store.remove_workspace(JID) is True
    assert not (d / "venv").exists() and not (d / "code").exists()
    assert (outside / "keep.txt").read_text() == "not the job's"
    assert (d / "run" / "results.csv").is_file()
    assert store.remove_workspace(JID) is True  # nothing left: done, no error

    os.symlink(outside, d / "code")  # a link where code/ was: the link goes, never its target
    assert store.remove_workspace(JID) is True
    assert not os.path.lexists(d / "code") and (outside / "keep.txt").is_file()


# ------------------------------------------------------------------------------ rulings


def test_checkpoint_ttl_comes_from_the_setting_setup_rendered(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``LAB_OCP_CHECKPOINT_TTL_DAYS`` reaches the controller as setup renders it: in its
    Deployment's env, read back by ``OcpSettings.from_env``. (The controller used to read it from
    its process env, which setup never set: a value on the laptop did nothing.)"""
    monkeypatch.delenv("LAB_OCP_CHECKPOINT_TTL_DAYS", raising=False)
    given = SETTINGS.model_copy(update={"checkpoint_ttl_days": "1"})
    dep = next(o for o in namespace_objects(given, token="t", wrapper_source="")
               if o["kind"] == "Deployment")
    [c] = dep["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e["value"] for e in c["env"] if "value" in e}
    assert env["LAB_OCP_CHECKPOINT_TTL_DAYS"] == "1"
    w = make_world(tmp_path, settings=OcpSettings.from_env("ns1", environ=env))
    submit(w.store)
    (w.store.job_dir(JID) / "checkpoint").mkdir()
    ended = OPEN - timedelta(days=2)
    w.store.write_record(w.rec().model_copy(
        update={"state": JobState.failed, "terminal_at": ended, "ended_at": ended}))
    w.tick(OPEN)
    assert not (w.store.job_dir(JID) / "checkpoint").exists()


_BAD_TTLS = ("abc", "-1", "nan")
#: Over the cap ("keep forever"): clamped to the cap, never cut to the default (Task 28 m1).
_OVER_CAP_TTLS = ("inf", "3651", "1e9", "9999999999")


@pytest.mark.parametrize(("raw", "days"), [(None, 7.0), ("", 7.0), ("2.5", 2.5), ("0", 0.0),
                                           ("3650", 3650.0),
                                           *((bad, 7.0) for bad in _BAD_TTLS),
                                           *((big, 3650.0) for big in _OVER_CAP_TTLS)])
def test_a_checkpoint_ttl_setup_would_refuse_falls_back_or_is_clamped(
        raw: str | None, days: float, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Setup refuses a bad TTL; one in a hand-edited Deployment is logged, and the controller
    starts (one that will not start over it would stop every job; ``1e9`` and up used to raise
    ``OverflowError`` in ``timedelta`` at start: a crash loop for the whole namespace). A value
    over the cap is clamped to 3650 days -- deleting checkpoints sooner than the operator asked
    is the unsafe direction -- and anything else that is not a number gets the default."""
    c = Controller(VolumeStore(tmp_path), FakeKube(),
                   SETTINGS.model_copy(update={"checkpoint_ttl_days": raw}))
    assert c.checkpoint_ttl == timedelta(days=days)
    logged = capsys.readouterr().out
    warned = f"LAB_OCP_CHECKPOINT_TTL_DAYS={raw!r} is " in logged
    assert warned is (raw in _BAD_TTLS + _OVER_CAP_TTLS)
    if warned:
        assert f"; using {days:g}" in logged


@pytest.mark.parametrize("days", [1e9, 1e12, float("nan")])
def test_a_ttl_timedelta_cannot_hold_never_stops_the_controller(
        days: float, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Whatever reaches the controller as days, it starts: the default, said in its log."""
    c = Controller(VolumeStore(tmp_path), FakeKube(), SETTINGS, checkpoint_ttl_days=days)
    assert c.checkpoint_ttl == timedelta(days=7)
    assert "is unusable" in capsys.readouterr().out


def test_pause_before_entrypoint_started_is_not_unsaved(w: World) -> None:  # R16
    submit(w.store)
    name = w.start_running()
    w.kube.set_phase(name, "deadline_exceeded")
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT + timedelta(minutes=1),
                   entry_started=None)
    w.kube.drop_pods(name)
    w.tick(STOP_AT + timedelta(minutes=2))
    r = w.rec()
    assert r.state == JobState.paused and r.unsaved_pauses == 0 and not r.ever_saved


def _window(day: int) -> tuple[datetime, datetime]:
    """(open + 1h, stop time) of the window opening on 2026-12-<day> 20:00 UTC."""
    opened = datetime(2026, 12, day, 21, 0, tzinfo=UTC)
    return opened, datetime(2026, 12, day + 1, 7, 50, tzinfo=UTC)


def test_unsaved_pauses_count_and_trip_the_runaway_guard(w: World) -> None:
    submit(w.store, expires_days=30)
    expected = [1, 1, 2]
    for n, (disk_full, want) in enumerate(zip([False, True, False], expected, strict=True), 1):
        opened, stop = _window(1 + n)
        w.start_running(at=opened, segment=n)
        w.kube.set_phase(seg_name(JID, n), "deadline_exceeded")
        record_segment(w.store, JID, n, "paused", started=opened, ended=stop, disk_full=disk_full)
        w.kube.drop_pods(seg_name(JID, n))
        s = w.tick(stop + timedelta(minutes=5))
        assert w.rec().unsaved_pauses == want, n  # a disk-full pause doesn't count
    r = w.rec()
    assert r.state == JobState.failed and "no checkpoint after 2 windows" in (r.end_reason or "")
    assert s.finished == [JID]
    w.tick(_window(5)[0])
    assert len(w.kube.created) == 3


def test_no_record_failed_job_on_full_disk_is_storage_full_pause(w: World) -> None:  # R18
    submit(w.store)
    name = w.start_running()
    w.store.free_bytes = lambda: 100 << 20  # type: ignore[method-assign]
    w.kube.set_phase(name, "failed")  # the record itself was lost to ENOSPC
    w.tick(OPEN + timedelta(hours=1))
    s = w.tick(OPEN + timedelta(hours=1) + GRACE)
    r = w.rec()
    assert r.state == JobState.paused and r.paused_reason == "storage_full"
    assert r.unsaved_pauses == 0 and s.finished == []
    assert releases(w.store) == [(1, "confirmed")]


def test_segments_reader_skips_torn_lines(tmp_path: Path) -> None:
    store = VolumeStore(tmp_path)
    submit(store)
    assert store.segments(JID) == []
    good1 = {"segment": 1, "outcome": "paused"}
    good2 = {"segment": 2, "outcome": "finished"}
    torn = '{"segment": 2, "started_at": "2026-12-'
    (store.job_dir(JID) / "segments.jsonl").write_text(
        json.dumps(good1) + "\n" + torn + "\n" + json.dumps(good2) + "\n[1, 2]\n\n\xff\n"
    )
    assert store.segments(JID) == [good1, good2]


def test_torn_record_then_real_record_is_ingested(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    (w.store.job_dir(JID) / "segments.jsonl").write_text('{"segment": 1, "outco')
    with (w.store.job_dir(JID) / "segments.jsonl").open("a") as f:
        f.write("\n")  # the wrapper starts its record on a fresh line after a torn one
    record_segment(w.store, JID, 1, "finished", started=OPEN, ended=OPEN + timedelta(hours=1),
                   exit_code=0)
    w.kube.set_phase(name, "succeeded")
    w.tick(OPEN + timedelta(hours=1, minutes=1))
    assert w.rec().state == JobState.succeeded


def test_timeout_budget_is_passed_to_each_segment_and_spent(w: World) -> None:  # R10
    submit(w.store, timeout_s=3600)
    w.start_running()
    assert env_of(w.kube.created[0])["LAB_TIMEOUT_REMAINING_S"] == "3600"
    w.kube.set_phase(seg_name(JID, 1), "deadline_exceeded")
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT, run_seconds=1000.5,
                   saved=True)
    w.kube.drop_pods(seg_name(JID, 1))
    w.tick(STOP_AT + timedelta(minutes=5))

    w.start_running(at=NEXT_OPEN, segment=2)
    assert env_of(w.kube.created[1])["LAB_TIMEOUT_REMAINING_S"] == "2599"
    w.kube.set_phase(seg_name(JID, 2), "deadline_exceeded")
    record_segment(w.store, JID, 2, "paused", started=NEXT_OPEN, ended=NEXT_STOP_AT,
                   run_seconds=2700.0, saved=True)
    w.kube.drop_pods(seg_name(JID, 2))
    s = w.tick(NEXT_STOP_AT + timedelta(minutes=5))
    r = w.rec()
    assert r.state == JobState.timed_out and r.end_reason == "timed out after 3600s run-time cap"
    assert s.finished == [JID]


@pytest.mark.parametrize(
    ("outcome", "rc", "state", "reason", "exit_code"),
    [
        ("finished", 3, JobState.failed, "exit code 3", 3),
        ("timed_out", 143, JobState.timed_out, "timed out after 3600s run-time cap", 124),
        ("setup_failed", 2, JobState.failed, "setup failed (see the job's logs)", 2),
        ("exploded", None, JobState.failed, "unrecognised segment outcome 'exploded'", None),
    ],
)
def test_segment_outcomes_map_to_states(w: World, outcome: str, rc: int | None, state: JobState,
                                        reason: str, exit_code: int | None) -> None:
    submit(w.store, timeout_s=3600)
    w.start_running()
    s = w.end_segment(JID, 1, outcome, at=OPEN + timedelta(hours=1), started=OPEN, exit_code=rc)
    r = w.rec()
    assert (r.state, r.end_reason, r.exit_code) == (state, reason, exit_code)
    assert s.finished == [JID] and releases(w.store) == [(1, "confirmed")]


def test_segment_job_uses_the_schedules_grace(tmp_path: Path) -> None:
    kube = FakeKube(configmaps={"lab-schedule": sched_cm(grace=300), "lab-cancel": {}})
    w = make_world(tmp_path, kube)
    submit(w.store)
    w.tick(OPEN)
    [m] = w.kube.created
    assert env_of(m)["LAB_GRACE_S"] == "300"
    assert m["spec"]["template"]["spec"]["terminationGracePeriodSeconds"] == 300
    assert m["spec"]["activeDeadlineSeconds"] == int((CLOSE - timedelta(seconds=300) - OPEN)
                                                     .total_seconds())


def test_stop_of_a_pending_pod_without_record_is_paused(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)  # no node frees up all window: the pod stays Pending
    s = w.tick(STOP_AT)
    assert s.stopped == [JID] and s.finished == [] and releases(w.store) == [(1, "confirmed")]
    s = w.tick(STOP_AT + GRACE)
    r = w.rec()
    assert s.finished == []
    assert r.state == JobState.paused and r.paused_reason == "window_closed"
    assert r.unsaved_pauses == 0 and releases(w.store) == [(1, "confirmed")]


def test_deadline_exceeded_waits_for_the_pod_then_reads_its_record(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.set_phase(name, "deadline_exceeded")
    w.kube.pods[name] = [KPod(f"{name}-x7k2p", "running")]  # terminating: still saving
    w.kube.linger(name)
    w.tick(STOP_AT + timedelta(seconds=30))
    r = w.rec()
    assert r.state == JobState.running and r.active_job == name and r.gpu_release == []
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT + timedelta(minutes=4),
                   run_seconds=100.0, saved=True)
    w.kube.drop_pods(name)
    w.tick(STOP_AT + timedelta(minutes=5))
    r = w.rec()
    assert r.state == JobState.paused and r.run_seconds == 100.0 and r.ever_saved


def test_cancelled_job_keeps_its_gpus_counted_until_release_confirms(w: World) -> None:
    submit(w.store, gpus=4)
    name = w.start_running()
    w.kube.linger(name)
    submit(w.store, JID2, gpus=4, minutes=5)
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    now = OPEN + timedelta(hours=1)
    w.tick(now)
    r = w.rec()
    assert r.state == JobState.cancelled and r.active_job == name  # pods still saving
    assert w.rec(JID2).paused_reason == "gpu_cap" and len(w.kube.created) == 1
    w.tick(now + timedelta(seconds=30))  # terminal now, pods not yet gone: still counted
    assert w.rec(JID2).paused_reason == "gpu_cap" and len(w.kube.created) == 1

    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=now + timedelta(minutes=1),
                   run_seconds=50.0)
    w.kube.drop_pods(name)
    s = w.tick(now + timedelta(minutes=2))
    r = w.rec()
    assert r.state == JobState.cancelled and r.active_job is None and r.run_seconds == 50.0
    assert releases(w.store) == [(1, "confirmed")]
    assert s.started == [JID2]


def test_terminal_job_with_a_live_segment_is_always_released(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    real_write = w.store.write_record

    def lose_the_stop(rec: Any) -> None:  # e.g. the volume is full at that moment
        if rec.release_started_at is not None and rec.state == JobState.running:
            raise OSError("No space left on device")
        real_write(rec)

    w.store.write_record = lose_the_stop  # type: ignore[method-assign]
    w.kube.fail_delete(name, 500, "etcd")
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    w.tick(OPEN + timedelta(hours=1))
    r = w.rec()
    assert r.state == JobState.cancelled and r.active_job == name and r.release_started_at is None
    w.store.write_record = real_write  # type: ignore[method-assign]
    w.kube.delete_errors.clear()
    w.tick(OPEN + timedelta(hours=1, seconds=30))  # in window: only the controller can end it
    assert name not in w.kube.jobs and releases(w.store) == [(1, "confirmed")]
    w.tick(OPEN + timedelta(hours=1, seconds=30) + GRACE)
    assert w.rec().active_job is None and w.rec().state == JobState.cancelled
    assert releases(w.store) == [(1, "confirmed")]


def test_lost_write_after_stopping_a_pending_pod_is_still_a_pause(w: World) -> None:  # R25 (a)
    submit(w.store)
    w.tick(OPEN)  # the pod stays Pending all window
    real_write = w.store.write_record

    def lose(rec: Any) -> None:  # every write of this tick's stop is lost
        if rec.release_started_at is not None or (rec.active_job is None and rec.segments == 1):
            raise OSError("controller killed after the delete")
        real_write(rec)

    w.store.write_record = lose  # type: ignore[method-assign]
    w.tick(STOP_AT)
    assert seg_name(JID, 1) not in w.kube.jobs  # the delete still happened
    w.store.write_record = real_write  # type: ignore[method-assign]
    w.tick(STOP_AT + timedelta(seconds=30))  # gone, no record, at/after its deadline
    w.tick(STOP_AT + timedelta(seconds=30) + GRACE)
    r = w.rec()
    assert (r.state, r.paused_reason, r.end_reason) == (JobState.paused, "window_closed", None)
    assert r.unsaved_pauses == 0 and releases(w.store) == [(1, "confirmed")]


def test_stop_is_recorded_before_the_delete(w: World) -> None:  # R25: mid-window, pre-deadline
    submit(w.store)
    name = w.start_running()
    del w.kube.configmaps["lab-schedule"]  # the window was removed: stopped mid-window
    real_write = w.store.write_record

    def crash_after_delete(rec: Any) -> None:
        if name not in w.kube.jobs:  # the delete went through: the controller dies now
            raise OSError("controller killed")
        real_write(rec)

    w.store.write_record = crash_after_delete  # type: ignore[method-assign]
    w.tick(OPEN + timedelta(hours=1))
    assert name not in w.kube.jobs
    assert w.rec().release_started_at == OPEN + timedelta(hours=1)  # saved before the delete
    w.store.write_record = real_write  # type: ignore[method-assign]
    w.kube.configmaps["lab-schedule"] = sched_cm()
    s = w.tick(OPEN + timedelta(hours=1, seconds=30))  # long before the deadline
    assert releases(w.store) == [(1, "confirmed")] and s.finished == []
    s = w.tick(OPEN + timedelta(hours=1, seconds=30) + GRACE)  # no record came
    r = w.rec()
    assert r.end_reason is None and r.unsaved_pauses == 0 and s.finished == []  # not "pod lost"
    assert releases(w.store) == [(1, "confirmed")]
    assert s.started == [JID] and r.segments == 2  # paused, then resumed: the window is open


def test_failed_step_is_reloaded_so_a_stale_copy_cannot_undo_the_saved_stop(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=OPEN + timedelta(minutes=59),
                   saved=True)
    w.kube.set_phase(name, "failed")
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    real_write, writes = w.store.write_record, [0]

    def second_write_fails(rec: Any) -> None:  # the stop is saved, the step's own write is not
        writes[0] += 1
        if writes[0] == 2:
            raise OSError("No space left on device")
        real_write(rec)

    w.store.write_record = second_write_fails  # type: ignore[method-assign]
    now = OPEN + timedelta(hours=1)
    w.tick(now)  # ...and the cancel's Finish later in the tick writes on top of it
    w.store.write_record = real_write  # type: ignore[method-assign]
    r = w.rec()
    assert r.state == JobState.cancelled and r.release_started_at == now
    assert r.ingested_segments == 1 and r.ever_saved and r.active_job == name


def test_controller_down_past_the_deadline_with_the_job_ttl_deleted_is_paused(
    w: World,
) -> None:  # R25 (b)
    submit(w.store)
    w.tick(OPEN)
    assert w.rec().active_deadline_at == STOP_AT
    name = seg_name(JID, 1)
    w.kube.set_phase(name, "deadline_exceeded")
    w.kube.remove_job(name)  # ttlSecondsAfterFinished removed it while we were down
    w.kube.drop_pods(name)
    w.tick(CLOSE + timedelta(hours=1, minutes=30))
    s = w.tick(CLOSE + timedelta(hours=1, minutes=30) + GRACE)
    r = w.rec()
    assert (r.state, r.paused_reason, r.end_reason) == (JobState.paused, "window_closed", None)
    assert s.finished == [] and releases(w.store) == [(1, "confirmed")]
    assert r.active_deadline_at is None and r.active_job is None


def test_unreadable_segments_file_defers_the_outcome_not_the_release(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:  # M2
    submit(w.store)
    name = w.start_running()
    record_segment(w.store, JID, 1, "finished", started=OPEN, ended=OPEN + timedelta(hours=1),
                   exit_code=0)
    w.kube.set_phase(name, "succeeded")
    real_segments = w.store.segments

    def eio(job_id: str) -> list[dict[str, Any]]:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(w.store, "segments", eio)
    s = w.tick(OPEN + timedelta(hours=1, minutes=1))
    assert any(JID in e and "Input/output error" in e for e in s.errors)
    assert name not in w.kube.jobs and releases(w.store) == [(1, "confirmed")]  # released
    r = w.rec()
    assert r.state == JobState.running and r.active_job == name  # outcome still to come
    assert r.ingested_segments == 0
    monkeypatch.setattr(w.store, "segments", real_segments)
    w.tick(OPEN + timedelta(hours=1, minutes=2))
    r = w.rec()
    assert r.state == JobState.succeeded and r.active_job is None
    assert releases(w.store) == [(1, "confirmed")]  # still exactly one entry


def test_pod_list_error_during_ingest_does_not_block_a_stops_retry(w: World) -> None:  # M2
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    w.tick(OPEN + timedelta(hours=1))  # cancelled; its pod is still saving
    w.kube.remove_job(name)  # the Job object went (background delete); the pod did not
    w.kube.pods_errors[name] = KubeError(503, "unavailable")
    before = w.kube.deleted.count(name)
    s = w.tick(OPEN + timedelta(hours=1, seconds=30))  # in window: decide won't stop it
    assert w.kube.deleted.count(name) == before + 1  # the release was still retried
    assert any("unavailable" in e for e in s.errors)


def test_unreadable_job_with_a_live_segment_holds_starts_not_stops(w: World) -> None:  # M3
    submit(w.store)
    w.start_running()
    submit(w.store, JID2, minutes=1)
    w.start_running(JID2, at=OPEN + timedelta(minutes=1))
    (w.store.job_dir(JID) / "state.json").write_text("{torn")  # its GPUs can't be counted
    submit(w.store, JID3, minutes=2)
    s = w.tick(OPEN + timedelta(hours=1))
    assert JID3 not in s.started and len(w.kube.created) == 2
    assert any("start" in e and JID in e for e in s.errors)
    s = w.tick(STOP_AT)  # stops still go ahead
    assert s.stopped == [JID2] and seg_name(JID2, 1) in w.kube.deleted


def test_lab_job_without_a_segment_label_is_never_a_stray(w: World) -> None:  # M6
    submit(w.store)
    w.store.write_record(w.rec().model_copy(update={
        "state": JobState.cancelled, "terminal_at": OPEN, "ended_at": OPEN}))
    w.kube.create_job({"metadata": {"name": "lab-myproj-other", "labels": {
        "app.kubernetes.io/managed-by": "laboratory", "lab-job-id": JID}}})
    w.tick(OPEN + timedelta(minutes=1))
    assert w.kube.deleted == [] and releases(w.store) == []


def test_late_record_does_not_override_a_cancel(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    cancel_at = OPEN + timedelta(hours=1)
    w.tick(cancel_at)
    w.kube.configmaps["lab-cancel"] = {}  # the key may go; the record must not resurrect it
    record_segment(w.store, JID, 1, "finished", started=OPEN, ended=cancel_at, exit_code=0,
                   run_seconds=70.0)  # it completed during the stop
    w.kube.drop_pods(name)
    s = w.tick(cancel_at + timedelta(minutes=1))
    r = w.rec()
    assert (r.state, r.end_reason, r.terminal_at) == (JobState.cancelled, "cancelled by user",
                                                      cancel_at)
    assert r.run_seconds == 70.0 and s.finished == [] and releases(w.store) == [(1, "confirmed")]


def test_segment_number_a_lost_run_recorded_is_never_reused(w: World) -> None:
    submit(w.store)
    # A segment 1 ran and recorded, but the controller never learned of it (its Job is gone).
    record_segment(w.store, JID, 1, "paused", started=BEFORE, ended=BEFORE + timedelta(hours=1))
    s = w.tick(OPEN)
    assert s.started == [JID] and w.kube.created[0]["metadata"]["name"] == seg_name(JID, 2)
    w.kube.set_phase(seg_name(JID, 2), "running")
    w.tick(OPEN + timedelta(minutes=1))  # the stale record must not read as the new segment's
    r = w.rec()
    assert r.state == JobState.running and r.active_job == seg_name(JID, 2) and r.segments == 2
    assert seg_name(JID, 2) not in w.kube.deleted


def test_spec_without_project_is_named_from_its_id_not_the_controllers_cwd(
    w: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # R24
    import lab.backends.skypilot as sp

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sp, "current_project", lambda: "controller-cwd")
    submit(w.store, project=None)
    s = w.tick(OPEN)
    [m] = w.kube.created
    name = m["metadata"]["name"]
    assert name == f"lab-{JID}-s1" and name.startswith(f"lab-{JID}-s")
    assert "lab-project" not in m["metadata"]["labels"]
    assert s.started == [JID] and w.rec().active_job == name
    w.kube.set_phase(name, "deadline_exceeded")
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT, saved=True)
    w.kube.drop_pods(name)
    w.tick(STOP_AT + timedelta(minutes=5))
    assert releases(w.store) == [(1, "confirmed")] and w.rec().active_job is None
    w.tick(NEXT_OPEN)
    assert w.kube.created[-1]["metadata"]["name"] == f"lab-{JID}-s2"


def test_controller_restart_mid_segment_resumes_from_state(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)
    w.tick(STOP_AT)
    c2 = Controller(w.store, w.kube, SETTINGS, release_wait_s=0, release_poll_s=0)
    assert c2.last_tick_at is None
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=STOP_AT + timedelta(minutes=4),
                   saved=True)
    w.kube.drop_pods(name)
    c2.tick(STOP_AT + timedelta(minutes=5))
    r = w.rec()
    assert r.state == JobState.paused and r.active_job is None and r.segments == 1
    assert releases(w.store) == [(1, "confirmed")]
    c2.tick(NEXT_OPEN)
    assert [m["metadata"]["name"] for m in w.kube.created] == [name, seg_name(JID, 2)]
    assert c2.last_tick_at == NEXT_OPEN


def test_adopts_a_job_created_just_before_a_crash(w: World) -> None:
    submit(w.store)
    real_write = w.store.write_record

    def killed_after_create(rec: Any) -> None:
        if rec.active_job:
            raise OSError("controller killed")
        real_write(rec)

    w.store.write_record = killed_after_create  # type: ignore[method-assign]
    s = w.tick(OPEN)
    assert len(w.kube.created) == 1 and any("controller killed" in e for e in s.errors)
    assert w.rec().active_job is None
    w.store.write_record = real_write  # type: ignore[method-assign]
    w.tick(OPEN + timedelta(seconds=30))
    assert len(w.kube.created) == 1  # adopted, not created twice
    r = w.rec()
    assert r.active_job == seg_name(JID, 1) and r.segments == 1 and r.state == JobState.running


def test_start_after_a_lost_create_reply_adopts_on_conflict(w: World) -> None:
    submit(w.store)
    w.kube.list_error = KubeError(500, "list failed")  # adoption can't see it this tick
    w.kube.create_job({"metadata": {"name": seg_name(JID, 1), "labels": {}}})  # it exists already
    s = w.tick(OPEN)
    assert s.started == [JID] and w.rec().active_job == seg_name(JID, 1)


def test_stray_segment_job_of_a_terminal_job_is_released(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    # A record that says terminal and not active, while its Job still runs (e.g. a crash).
    w.store.write_record(w.rec().model_copy(update={
        "state": JobState.cancelled, "active_job": None, "segments": 0,
        "terminal_at": OPEN, "ended_at": OPEN}))
    s = w.tick(OPEN + timedelta(minutes=1))
    assert name in w.kube.deleted and name not in w.kube.jobs
    assert releases(w.store) == [(1, "confirmed")]
    assert any("stray" in e for e in s.errors)


def test_schedule_read_error_neither_starts_nor_stops(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    submit(w.store, JID2, minutes=5)
    w.kube.configmap_errors["lab-schedule"] = KubeError(500, "etcd")
    s = w.tick(OPEN + timedelta(hours=1))
    assert len(w.kube.created) == 1 and any("schedule" in e for e in s.errors)
    s = w.tick(STOP_AT + timedelta(minutes=1))
    assert name not in w.kube.deleted  # layers 2 and 3 still end it by the close
    w.kube.configmap_errors.clear()
    w.kube.configmaps["lab-schedule"] = {"tz": "Mars/Olympus", "windows": "20:00-08:00"}
    s = w.tick(STOP_AT + timedelta(minutes=2))
    assert name not in w.kube.deleted and any("schedule" in e for e in s.errors)
    w.kube.configmaps["lab-schedule"] = sched_cm()
    w.kube.configmap_errors["lab-cancel"] = KubeError(None, "connection refused")
    s = w.tick(STOP_AT + timedelta(minutes=3))
    assert name not in w.kube.deleted and any("cancel" in e for e in s.errors)


def test_missing_schedule_means_never_open(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    del w.kube.configmaps["lab-schedule"]
    s = w.tick(OPEN + timedelta(hours=1))
    assert s.stopped == [JID] and name in w.kube.deleted


def test_failed_event_emission_is_an_error_not_a_crash(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.fail_delete(name, 403, "forbidden")
    w.kube.event_error = KubeError(403, "events is forbidden")
    s = w.tick(STOP_AT)
    assert releases(w.store) == [(1, "failed")]
    assert any("LabGpuReleaseUnconfirmed" in e for e in s.errors)


def test_lab_job_of_an_unknown_job_id_is_reported_not_touched(w: World) -> None:
    other = "20261130-000000-ffffff"
    w.kube.create_job({"metadata": {"name": "lab-x-" + other + "-s1", "labels": {
        "app.kubernetes.io/managed-by": "laboratory", "lab-job-id": other, "lab-segment": "1"}}})
    s = w.tick(OPEN)
    assert w.kube.deleted == [] and any(other in e for e in s.errors)


# ------------------------------------------------------------------------------ F16: failing ticks

#: The live F16 error: an egress proxy that refused the API server, on every tick.
PROXY_REFUSED = KubeError(None, "no answer: ('Unable to connect to proxy', "
                          "OSError('Tunnel connection failed: 403 Forbidden'))")


def test_ticks_that_complete_but_cannot_read_the_schedule_are_counted(w: World) -> None:
    """F16 (live): behind a proxy refusing the API server every tick failed to read its schedule
    and completed anyway -- last_tick_at fresh, /healthz 200, nothing started or stopped. The
    controller now counts such ticks and keeps the last one's error."""
    submit(w.store)
    assert w.c.tick_health == (0, None)
    w.kube.configmap_errors["lab-schedule"] = PROXY_REFUSED
    w.kube.configmap_errors["lab-cancel"] = PROXY_REFUSED
    for n in (1, 2, 3):
        s = w.tick(OPEN + timedelta(seconds=30 * n))
        assert w.kube.created == [] and w.c.last_tick_at == OPEN + timedelta(seconds=30 * n)
        assert w.c.tick_health.consecutive_failed_ticks == n
    # The tick's first tick-wide error is the one kept (the schedule, read first), whole.
    assert w.c.tick_health.last_tick_error == s.errors[0] == (
        "schedule unreadable: nothing started or stopped this tick: no answer: ('Unable to "
        "connect to proxy', OSError('Tunnel connection failed: 403 Forbidden'))")
    assert any(e.startswith("cancel list unreadable") for e in s.errors)

    w.kube.configmap_errors.clear()  # a clean tick ends the run
    s = w.tick(OPEN + timedelta(minutes=5))
    assert s.started == [JID] and w.c.tick_health == (0, None)


@pytest.mark.parametrize("broken", ["cancel", "listing", "bad schedule"])
def test_every_tick_wide_failure_counts(w: World, broken: str) -> None:
    if broken == "cancel":
        w.kube.configmap_errors["lab-cancel"] = KubeError(None, "connection refused")
        first = "cancel list unreadable: "
    elif broken == "listing":
        w.kube.list_error = KubeError(500, "etcdserver: request timed out")
        first = "lab jobs unlistable: "
    else:  # unreadable as a schedule: it starts and stops nothing either
        w.kube.configmaps["lab-schedule"] = {"tz": "Mars/Olympus", "windows": "20:00-08:00"}
        first = "schedule unreadable: nothing started or stopped this tick: "
    w.tick(OPEN)
    w.tick(OPEN + timedelta(seconds=30))
    assert w.c.tick_health.consecutive_failed_ticks == 2
    assert (w.c.tick_health.last_tick_error or "").startswith(first)


def test_one_jobs_errors_are_not_a_failed_tick(w: World) -> None:
    """Only the reads every start and stop depends on count: a job's own create retry, an
    unreadable record, a stray Job are reported in the tick's errors as before, not as a sick
    controller."""
    submit(w.store)
    submit(w.store, JID2)
    w.kube.create_errors[JID] = KubeError(500, "internal error")
    (w.store.job_dir(JID2) / "state.json").write_text("{not json")
    other = "20261130-000000-ffffff"
    w.kube.create_job({"metadata": {"name": "lab-x-" + other + "-s1", "labels": {
        "app.kubernetes.io/managed-by": "laboratory", "lab-job-id": other, "lab-segment": "1"}}})
    for n in range(4):
        s = w.tick(OPEN + timedelta(seconds=30 * n))
        assert any(JID in e for e in s.errors) and any(JID2 in e for e in s.errors)
        assert any(other in e for e in s.errors)
        assert w.c.tick_health == (0, None)


def test_a_failed_ticks_error_is_masked_and_cut(w: World) -> None:
    secret = "s3cr3t-proxy-pw"
    w.kube.configmap_errors["lab-schedule"] = KubeError(
        None, f"no answer: ProxyError('Unable to connect to proxy "
              f"http://alice:{secret}@proxy.corp:3128') " + "and then retried " * 60)
    s = w.tick(OPEN)
    assert secret in s.errors[0]  # the pod's own log keeps the whole text, as before
    err = w.c.tick_health.last_tick_error or ""
    assert err.startswith("schedule unreadable") and secret not in err
    assert len(err) == TICK_ERROR_MAX


# ------------------------------------------------------------------------------ release()


class _ScriptedKube:
    def __init__(self, *, delete_error: Exception | None = None, pods: list[list[KPod]] | None = None,
                 pods_error: Exception | None = None) -> None:
        self.delete_error = delete_error
        self.pods = pods or [[]]
        self.pods_error = pods_error
        self.polls = 0

    def delete_job(self, name: str) -> None:
        if self.delete_error is not None:
            raise self.delete_error

    def pods_for(self, job_name: str) -> list[KPod]:
        if self.pods_error is not None:
            raise self.pods_error
        self.polls += 1
        return self.pods[min(self.polls - 1, len(self.pods) - 1)]


POD = KPod("p-1", "running")


@pytest.mark.parametrize(
    ("kube", "want"),
    [
        (_ScriptedKube(), "confirmed"),
        (_ScriptedKube(delete_error=KubeError(404, "not found")), "confirmed"),
        (_ScriptedKube(delete_error=KubeError(404, "not found"), pods=[[POD]]), "unknown"),
        (_ScriptedKube(delete_error=KubeError(403, "forbidden")), "failed"),
        (_ScriptedKube(delete_error=KubeError(401, "unauthorized")), "failed"),
        (_ScriptedKube(delete_error=KubeError(422, "invalid")), "failed"),
        (_ScriptedKube(delete_error=KubeError(429, "slow down")), "unknown"),
        (_ScriptedKube(delete_error=KubeError(500, "etcd")), "unknown"),
        (_ScriptedKube(delete_error=KubeError(None, "connection reset")), "unknown"),
        (_ScriptedKube(delete_error=RuntimeError("anything")), "unknown"),
        (_ScriptedKube(pods_error=KubeError(500, "list failed")), "unknown"),
        (_ScriptedKube(pods=[[POD]]), "unknown"),
    ],
)
def test_release_outcomes(kube: _ScriptedKube, want: str) -> None:
    assert release(kube, "j", wait_s=0, poll_s=0) == want  # type: ignore[arg-type]


def test_release_polls_until_pods_are_gone() -> None:
    t = [0.0]

    def sleep(s: float) -> None:
        t[0] += s

    kube = _ScriptedKube(pods=[[POD], [POD], []])
    assert release(kube, "j", wait_s=60, poll_s=2, clock=lambda: t[0], sleep=sleep) == "confirmed"  # type: ignore[arg-type]
    assert t[0] == 4.0 and kube.polls == 3
    t[0] = 0.0
    stuck = _ScriptedKube(pods=[[POD]])
    assert release(stuck, "j", wait_s=60, poll_s=2, clock=lambda: t[0], sleep=sleep) == "unknown"  # type: ignore[arg-type]
    assert t[0] >= 60.0


# ------------------------------------------------------------------------------ store


def test_put_spec_refuses_without_bundle_or_twice(tmp_path: Path) -> None:
    store = VolumeStore(tmp_path)
    with pytest.raises(BundleMissing):
        store.put_spec(make_spec())
    store.put_bundle(JID, b"x")
    store.put_spec(make_spec())
    r = store.record(JID)
    assert r.state == JobState.queued and r.segments == 0 and r.gpu_release == []
    assert store.spec(JID) == make_spec()
    with pytest.raises(JobExists):
        store.put_spec(make_spec())
    with pytest.raises(JobExists):
        store.put_bundle(JID, b"other code")  # a submitted job's code never changes
    assert (store.job_dir(JID) / "code.tar.gz").read_bytes() == b"x"
    for bad in ("../etc", "/abs", "20261202-090000-A1B2C3", JID + "\n"):
        with pytest.raises(ValueError):
            store.job_dir(bad)
    (tmp_path / "jobs" / "not-a-job").mkdir()
    store.put_bundle(JID2, b"y")  # uploaded, no spec yet: not a job the controller manages
    assert store.job_ids() == [JID]
    assert store.free_bytes() > 0


# ------------------------------------------------------------------------------ kube.py (pure parts)


def _cond(type_: str, reason: str | None = None, status: str = "True") -> SimpleNamespace:
    return SimpleNamespace(type=type_, reason=reason, status=status)


@pytest.mark.parametrize(
    ("status", "phase"),
    [
        (None, "pending"),
        (SimpleNamespace(conditions=None, active=1, ready=0), "pending"),
        (SimpleNamespace(conditions=None, active=1, ready=1), "running"),
        (SimpleNamespace(conditions=[_cond("Complete")], active=0, ready=0), "succeeded"),
        (SimpleNamespace(conditions=[_cond("Failed", "BackoffLimitExceeded")]), "failed"),
        (SimpleNamespace(conditions=[_cond("Failed", "DeadlineExceeded")]), "deadline_exceeded"),
        (SimpleNamespace(conditions=[_cond("FailureTarget", "DeadlineExceeded")]),
         "deadline_exceeded"),
        (SimpleNamespace(conditions=[_cond("Failed", "DeadlineExceeded", "False")], ready=1),
         "running"),
    ],
)
def test_job_phase_from_conditions(status: Any, phase: str) -> None:
    assert job_phase(status) == phase


def test_kjob_carries_labels_and_skips_non_segment_jobs() -> None:  # R4
    labels = {"app.kubernetes.io/managed-by": "laboratory", "lab-job-id": JID,
              "lab-runs-dir": "abcd1234abcd1234", "lab-project": PROJECT, "lab-segment": "3"}
    obj = SimpleNamespace(metadata=SimpleNamespace(name="lab-myproj-x-s3", labels=labels),
                          status=SimpleNamespace(conditions=None, active=1, ready=1))
    k = kjob_from(obj)
    assert k is not None and (k.name, k.job_id, k.segment, k.phase) == (
        "lab-myproj-x-s3", JID, 3, "running")
    assert k.labels == labels and k.uid is None
    obj.metadata.uid = "0b1c-uid"
    assert kjob_from(obj).uid == "0b1c-uid"  # type: ignore[union-attr]  # M5
    for bad in (None, "", "x", "0", "-2"):  # M6: not a segment Job, never a stray
        lab = {k: v for k, v in labels.items() if k != "lab-segment"}
        if bad is not None:
            lab["lab-segment"] = bad
        odd = SimpleNamespace(metadata=SimpleNamespace(name="n", labels=lab), status=None)
        assert kjob_from(odd) is None, bad
    other = SimpleNamespace(metadata=SimpleNamespace(name="lab-controller", labels={
        "app.kubernetes.io/managed-by": "laboratory"}), status=None)
    assert kjob_from(other) is None


def test_real_cluster_clients_are_refused_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LAB_OCP_CONTEXT", "LAB_OCP_NAMESPACE"):
        assert name not in os.environ
    # Pointed at nothing, never unset: unset falls back to the developer's ~/.kube/config.
    assert os.environ["KUBECONFIG"] and not os.path.exists(os.environ["KUBECONFIG"])
    with pytest.raises(AssertionError):
        kube_mod.real_kube_ops("ns1", in_cluster=False)
    with pytest.raises(AssertionError):
        kube_mod.api_client(in_cluster=True)
    monkeypatch.undo()  # what a careless test does: the session-wide refusal still holds
    assert os.environ["KUBECONFIG"] and not os.path.exists(os.environ["KUBECONFIG"])
    with pytest.raises(AssertionError):
        kube_mod.real_kube_ops("ns1", in_cluster=True)
    with pytest.raises(AssertionError):
        kube_mod.api_client()


# ------------------------------------------------------------------------------ waiting_reason (R31b)

QUOTA = ('pods "lab-myproj-x-s1-abcde" is forbidden: exceeded quota: compute-deploy, requested: '
         'limits.cpu=1, used: limits.cpu=3, limited: limits.cpu=3')
NO_GPU = "0/12 nodes are available: 12 Insufficient nvidia.com/gpu."
QUOTA_SUMMARY = "exceeded quota compute-deploy: limits.cpu requested 1, used 3/3"
NO_SECRET = 'secret "hf-tokn" not found'


def test_waiting_reason_from_failed_create_event(w: World) -> None:
    """Live finding L1: the Job could not create its pod (namespace quota). The lab used to show
    `running` with nothing saying why no pod exists; only `kubectl get events` did."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.fail_pod_create(name, "Error creating: an older reason", OPEN + timedelta(seconds=5))
    w.kube.fail_pod_create(name, "Error creating: " + QUOTA, OPEN + timedelta(seconds=40))
    w.kube.job_events[name].append((OPEN + timedelta(seconds=50), "SuccessfulDelete", "noise"))
    s = w.tick(OPEN + timedelta(minutes=1))
    r = w.rec()
    assert r.state == JobState.running and r.active_job == name
    assert r.waiting_reason == QUOTA_SUMMARY  # the newest FailedCreate, summarised (P1)
    assert s.errors == []  # a diagnosis, not an error


def test_waiting_reason_from_unschedulable_pod(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.unschedulable(name, NO_GPU + " " + "x" * 400)
    w.tick(OPEN + timedelta(minutes=1))
    reason = w.rec().waiting_reason
    assert reason is not None and reason.startswith(NO_GPU) and len(reason) == 300


def test_waiting_reason_cleared_when_running(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.unschedulable(name, NO_GPU)
    w.tick(OPEN + timedelta(minutes=1))
    assert w.rec().waiting_reason == NO_GPU

    writes: list[str | None] = []
    real_write = w.store.write_record
    monkeypatch.setattr(w.store, "write_record",
                        lambda rec: (writes.append(rec.waiting_reason), real_write(rec))[1])
    w.tick(OPEN + timedelta(minutes=2))  # unchanged: never rewritten
    assert writes == []

    w.kube.set_phase(name, "running")
    calls = len(w.kube.pod_issue_calls)
    w.tick(OPEN + timedelta(minutes=3))
    assert w.rec().waiting_reason is None and writes == [None]
    assert len(w.kube.pod_issue_calls) == calls  # a running segment is not asked about

    # it ends: a stopped (or finished) segment carries no waiting reason either
    w.kube.set_phase(name, "pending")
    w.tick(OPEN + timedelta(minutes=4))
    assert w.rec().waiting_reason == NO_GPU
    w.tick(STOP_AT)  # the window closes on a segment that never got a node
    assert w.rec().waiting_reason is None
    w.tick(STOP_AT + GRACE)
    r = w.rec()
    assert r.state == JobState.paused and r.active_job is None and r.waiting_reason is None


def test_waiting_reason_cleared_when_cancelled(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.fail_pod_create(name, QUOTA, OPEN)
    w.tick(OPEN + timedelta(minutes=1))
    assert w.rec().waiting_reason == QUOTA_SUMMARY
    w.kube.configmaps["lab-cancel"] = {JID: "now"}
    w.tick(OPEN + timedelta(minutes=2))
    r = w.rec()
    assert r.state == JobState.cancelled and r.waiting_reason is None


GPU_QUOTA = ('Error creating: pods "lab-myproj-20261202-090000-a1b2c3-s1-x7k2p" is forbidden: '
             'exceeded quota: gpu-quota, requested: requests.nvidia.com/gpu=2, used: '
             'requests.nvidia.com/gpu=3, limited: requests.nvidia.com/gpu=4')


@pytest.mark.parametrize("issue, text", [
    # quota: the name, and per exceeded resource what was asked, what is used, the limit
    (PodIssue("FailedCreate", GPU_QUOTA),
     "exceeded quota gpu-quota: requests.nvidia.com/gpu requested 2, used 3/4"),
    (PodIssue("FailedCreate", "Error creating: " + QUOTA), QUOTA_SUMMARY),
    (PodIssue("FailedCreate", 'Error creating: pods "p" is forbidden: exceeded quota: compute, '
              "requested: limits.cpu=2,limits.memory=4Gi, used: limits.cpu=7,limits.memory=16Gi, "
              "limited: limits.cpu=8,limits.memory=16Gi"),
     "exceeded quota compute: limits.cpu requested 2, used 7/8; limits.memory requested 4Gi, "
     "used 16Gi/16Gi"),
    (PodIssue("FailedCreate", 'Error creating: pods "p" is forbidden: exceeded quota: q, '
              "requested: pods=1, used: , limited: pods=0"),
     "can never start as specified -- a request is over a quota's hard limit (lower --cpus/"
     "--memory/--accelerators, or ask for more quota): exceeded quota q: pods requested 1, "
     "used 0/0"),
    # a quota message in a shape we don't know: the raw text, cut
    (PodIssue("FailedCreate", "Error creating: exceeded quota: odd wording " + "x" * 400),
     ("Error creating: exceeded quota: odd wording " + "x" * 400)[:300]),
    # scheduling: the scheduler's message without the pod-name prefix
    (PodIssue("Unschedulable", 'pods "lab-myproj-x-s1-abcde" ' + NO_GPU), NO_GPU),
    (PodIssue("Unschedulable", NO_GPU), NO_GPU),
    (PodIssue("FailedScheduling", 'pod "lab-x-s1-abcde" ' + NO_GPU), NO_GPU),
    # a container's wait: its reason, then its message
    (PodIssue("CreateContainerConfigError", NO_SECRET), f"CreateContainerConfigError: {NO_SECRET}"),
    (PodIssue("ImagePullBackOff", 'Back-off pulling image "x"'),
     'ImagePullBackOff: Back-off pulling image "x"'),
    # anything else is kept as the cluster said it
    (PodIssue("FailedCreate", "Error creating: pods is forbidden: unable to validate against any "
              "security context constraint"),
     "Error creating: pods is forbidden: unable to validate against any security context "
     "constraint"),
], ids=["gpu-quota", "cpu-quota", "two-resources", "nothing-used", "odd-quota", "pods-prefix",
        "plain-scheduler", "pod-prefix", "container-config", "image-pull", "other"])
def test_waiting_reason_is_summarised(issue: PodIssue, text: str) -> None:
    """P1 (live): the raw 300-char API message was stored, and its useful part -- which quota,
    which resource, how much is left -- was what the cut removed."""
    from lab.openshift.controller import WAITING_REASON_MAX, waiting_text

    out = waiting_text(issue)
    assert out == text and len(out) <= WAITING_REASON_MAX


def test_a_quota_waiting_reason_is_stored_summarised(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.fail_pod_create(name, GPU_QUOTA, OPEN + timedelta(seconds=5))
    w.tick(OPEN + timedelta(minutes=1))
    assert w.rec().waiting_reason == (
        "exceeded quota gpu-quota: requests.nvidia.com/gpu requested 2, used 3/4")


def test_pod_issue_errors_never_break_a_tick(w: World) -> None:
    submit(w.store)
    submit(w.store, JID2, minutes=1)
    w.tick(OPEN)
    w.kube.unschedulable(seg_name(JID, 1), NO_GPU)
    w.tick(OPEN + timedelta(minutes=1))
    assert w.rec().waiting_reason == NO_GPU
    w.kube.pod_issue_error = KubeError(None, "connection reset")
    s = w.tick(OPEN + timedelta(minutes=2))
    assert s.errors == []  # a diagnostic that cannot be made is not news
    assert w.rec().waiting_reason == NO_GPU  # kept: nothing new is known
    assert w.rec(JID2).state == JobState.running
    w.kube.pod_issue_error = None
    w.kube.set_phase(seg_name(JID, 1), "running")
    w.tick(OPEN + timedelta(minutes=3))
    assert w.rec().waiting_reason is None


def test_real_pod_issue_reads_the_pod_then_the_jobs_events(monkeypatch: pytest.MonkeyPatch
                                                           ) -> None:
    def pod(phase: str, *conds: tuple[str, str, str | None]) -> SimpleNamespace:
        return SimpleNamespace(
            metadata=SimpleNamespace(name="lab-p-x-s1-abcde"),
            status=SimpleNamespace(phase=phase, conditions=[
                SimpleNamespace(type=t, status=st, message=msg, reason="Unschedulable")
                for t, st, msg in conds]))

    def event(reason: str, message: str, *, last: datetime | None = None,
              event_time: datetime | None = None) -> SimpleNamespace:
        return SimpleNamespace(reason=reason, message=message, last_timestamp=last,
                               event_time=event_time, first_timestamp=None,
                               metadata=SimpleNamespace(creation_timestamp=None))

    replies: dict[str, Any] = {"list_namespaced_pod": SimpleNamespace(items=[
        pod("Pending", ("PodScheduled", "False", NO_GPU))])}
    calls = _stub_kubernetes(monkeypatch, replies)
    ops = kube_mod._RealKubeOps(object(), "ns1")
    assert ops.pod_issue("lab-p-x-s1") == PodIssue("Unschedulable", NO_GPU)
    assert calls == [("list_namespaced_pod", ("ns1",),
                      {"label_selector": "job-name=lab-p-x-s1",
                       "_request_timeout": kube_mod.API_TIMEOUT})]

    replies["list_namespaced_pod"] = SimpleNamespace(items=[
        pod("Pending", ("PodScheduled", "True", None))])  # placed; pulling its image
    assert ops.pod_issue("lab-p-x-s1") is None
    replies["list_namespaced_pod"] = SimpleNamespace(items=[pod("Running")])
    assert ops.pod_issue("lab-p-x-s1") is None

    calls.clear()
    replies["list_namespaced_pod"] = SimpleNamespace(items=[])
    replies["list_namespaced_event"] = SimpleNamespace(items=[
        event("FailedCreate", "older", last=OPEN),
        event("FailedCreate", "Error creating: " + QUOTA, event_time=OPEN + timedelta(minutes=2)),
        event("SuccessfulCreate", "newest but not a failure", last=OPEN + timedelta(minutes=5)),
        event("FailedCreate", "middle", last=OPEN + timedelta(minutes=1)),
    ])
    assert ops.pod_issue("lab-p-x-s1") == PodIssue("FailedCreate", "Error creating: " + QUOTA)
    assert calls[1] == ("list_namespaced_event", ("ns1",), {
        "field_selector": "involvedObject.kind=Job,involvedObject.name=lab-p-x-s1",
        "_request_timeout": kube_mod.API_TIMEOUT})

    replies["list_namespaced_event"] = SimpleNamespace(items=[])
    assert ops.pod_issue("lab-p-x-s1") is None
    replies["list_namespaced_event"] = _ApiError(403, "Forbidden")
    assert ops.pod_issue("lab-p-x-s1") is None  # errors -> None: a diagnostic never raises
    replies["list_namespaced_pod"] = RuntimeError("connection reset")
    assert ops.pod_issue("lab-p-x-s1") is None


# ------------------------------------------------------------------------------ stuck pods (C13-1)


def _container_pod(reason: str | None, message: str | None = None) -> SimpleNamespace:
    """A scheduled Pending pod whose one container waits for ``reason``."""
    waiting = None if reason is None else SimpleNamespace(reason=reason, message=message)
    return SimpleNamespace(
        metadata=SimpleNamespace(name="lab-p-x-s1-abcde"),
        status=SimpleNamespace(
            phase="Pending",
            conditions=[SimpleNamespace(type="PodScheduled", status="True", message=None,
                                        reason=None)],
            init_container_statuses=None,
            container_statuses=[SimpleNamespace(state=SimpleNamespace(waiting=waiting))]))


@pytest.mark.parametrize("reason, message, text", [
    ("CreateContainerConfigError", NO_SECRET, f"CreateContainerConfigError: {NO_SECRET}"),
    ("ImagePullBackOff", 'Back-off pulling image "ghcr.io/x/y:nope"',
     'ImagePullBackOff: Back-off pulling image "ghcr.io/x/y:nope"'),
    ("ErrImagePull", None, "ErrImagePull: ErrImagePull"),
    ("CreateContainerError", "context deadline exceeded",
     "CreateContainerError: context deadline exceeded"),
])
def test_real_pod_issue_reports_a_scheduled_pods_stuck_container(
    monkeypatch: pytest.MonkeyPatch, reason: str, message: str | None, text: str
) -> None:
    _stub_kubernetes(monkeypatch, {"list_namespaced_pod": SimpleNamespace(
        items=[_container_pod(reason, message)])})
    issue = kube_mod._RealKubeOps(object(), "ns1").pod_issue("lab-p-x-s1")
    assert issue is not None and issue.reason == reason and issue.text == text
    assert issue.definitive is (reason == "CreateContainerConfigError")


def test_real_pod_issue_ignores_an_ordinary_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_kubernetes(monkeypatch, {"list_namespaced_pod": SimpleNamespace(
        items=[_container_pod("ContainerCreating")])})
    assert kube_mod._RealKubeOps(object(), "ns1").pod_issue("lab-p-x-s1") is None


def test_missing_secret_on_four_ticks_fails_the_job_and_frees_its_gpus(w: World) -> None:
    """C13-1: a mistyped --secret-env Secret leaves the pod scheduled -- holding its GPUs -- in
    CreateContainerConfigError until the window closes. Seen on four consecutive ticks (~2 min:
    the kubelet's retry can lag a Secret created just after the submit), the lab stops it."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.stuck(name, "CreateContainerConfigError", NO_SECRET)
    for n in (1, 2, 3):
        s = w.tick(OPEN + timedelta(seconds=30 * n))
        r = w.rec()
        assert r.state == JobState.running and s.stopped == [] and w.kube.deleted == [], n
        assert r.waiting_reason == f"CreateContainerConfigError: {NO_SECRET}"
        assert r.definitive_sightings == n and r.definitive_seen_at == OPEN + timedelta(
            seconds=30 * n)

    s = w.tick(OPEN + timedelta(seconds=120))  # the fourth: definitive
    r = w.rec()
    assert r.state == JobState.failed and s.finished == [JID] and s.stopped == [JID]
    assert r.end_reason == f"CreateContainerConfigError: {NO_SECRET}"
    assert w.kube.deleted == [name] and name not in w.kube.jobs
    assert r.waiting_reason is None and r.definitive_sightings == 0
    assert releases(w.store) == [(1, "confirmed")]  # the GPUs go now
    assert r.unsaved_pauses == 0
    w.tick(OPEN + timedelta(seconds=120) + GRACE)  # its record (none will come) is waited for
    assert w.rec().active_job is None and w.rec().state == JobState.failed


def test_a_secret_created_in_time_is_not_a_failure(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.stuck(name, "CreateContainerConfigError", NO_SECRET)
    for n in (1, 2, 3):
        w.tick(OPEN + timedelta(seconds=30 * n))
    w.kube.waiting_containers.clear()  # the kubelet found the Secret on its retry
    w.kube.set_phase(name, "running")
    w.tick(OPEN + timedelta(seconds=120))
    r = w.rec()
    assert r.state == JobState.running and r.waiting_reason is None and w.kube.deleted == []
    assert r.definitive_sightings == 0 and r.definitive_seen_at is None
    w.kube.set_phase(name, "pending")
    w.kube.stuck(name, "CreateContainerConfigError", NO_SECRET)
    w.tick(OPEN + timedelta(seconds=150))  # once again, but not on consecutive ticks
    assert w.rec().state == JobState.running and w.kube.deleted == []
    assert w.rec().definitive_sightings == 1


def test_a_waiting_reason_from_before_a_restart_is_not_a_sighting(w: World) -> None:
    """The count lives in the record with the tick that saw it last: a controller that was down
    (or one that predates the count) has not been watching, so it starts again from one."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.stuck(name, "CreateContainerConfigError", NO_SECRET)
    stale = w.rec().model_copy(update={
        "waiting_reason": f"CreateContainerConfigError: {NO_SECRET}",
        "definitive_sightings": 3, "definitive_seen_at": OPEN - timedelta(minutes=10)})
    w.store.write_record(stale)
    c2 = Controller(w.store, w.kube, SETTINGS, release_wait_s=0, release_poll_s=0)
    c2.tick(OPEN + timedelta(minutes=1))
    r = w.rec()
    assert r.state == JobState.running and r.definitive_sightings == 1 and w.kube.deleted == []

    older = w.rec().model_copy(update={"definitive_sightings": 0, "definitive_seen_at": None})
    w.store.write_record(older)  # what a controller from before the count left behind
    c2.tick(OPEN + timedelta(minutes=1, seconds=30))
    assert w.rec().state == JobState.running and w.rec().definitive_sightings == 1


def test_definitive_sightings_reset_on_a_gap_or_another_reason(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.stuck(name, "CreateContainerConfigError", NO_SECRET)
    w.tick(OPEN + timedelta(seconds=30))
    w.tick(OPEN + timedelta(seconds=60))
    assert w.rec().definitive_sightings == 2
    w.kube.pod_issue_error = KubeError(None, "connection reset")  # no news for two ticks
    w.tick(OPEN + timedelta(seconds=90))
    w.tick(OPEN + timedelta(seconds=120))
    assert w.rec().definitive_sightings == 2  # unchanged: nothing was seen
    w.kube.pod_issue_error = None
    w.tick(OPEN + timedelta(seconds=150))  # 90 s after the last sighting: a gap > 2 ticks
    assert w.rec().definitive_sightings == 1 and w.rec().state == JobState.running

    w.tick(OPEN + timedelta(seconds=180))
    w.tick(OPEN + timedelta(seconds=210))
    assert w.rec().definitive_sightings == 3
    w.kube.stuck(name, "ImagePullBackOff", "registry timeout")  # another reason: not counted
    w.tick(OPEN + timedelta(seconds=240))
    assert w.rec().definitive_sightings == 0
    w.kube.stuck(name, "CreateContainerConfigError", NO_SECRET)
    w.tick(OPEN + timedelta(seconds=270))
    r = w.rec()
    assert r.definitive_sightings == 1 and r.state == JobState.running and w.kube.deleted == []


def test_definitive_sightings_count_controller_ticks_not_seconds(w: World) -> None:
    """Task 14 review: a sighting is consecutive when the last one was on the controller's
    previous tick -- not when it was under a fixed 60 s ago. A slow controller (ticks 90 s
    apart: one that waited out hung reads) has still watched every tick."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.stuck(name, "CreateContainerConfigError", NO_SECRET)
    for n in (1, 2, 3):
        w.tick(OPEN + timedelta(seconds=90 * n))
        assert w.rec().definitive_sightings == n and w.rec().state == JobState.running, n
    s = w.tick(OPEN + timedelta(seconds=360))
    assert w.rec().state == JobState.failed and s.stopped == [JID] and w.kube.deleted == [name]


def test_definitive_sightings_start_over_after_a_restart(w: World) -> None:
    """A restarted controller has not been watching, however soon it is back: its count starts
    over, even 30 s after the old one's third sighting."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.stuck(name, "CreateContainerConfigError", NO_SECRET)
    for n in (1, 2, 3):
        w.tick(OPEN + timedelta(seconds=30 * n))
    assert w.rec().definitive_sightings == 3
    c2 = Controller(w.store, w.kube, SETTINGS, release_wait_s=0, release_poll_s=0)
    c2.tick(OPEN + timedelta(seconds=120))
    r = w.rec()
    assert r.definitive_sightings == 1 and r.state == JobState.running and w.kube.deleted == []
    for n in (2, 3, 4):
        c2.tick(OPEN + timedelta(seconds=90 + 30 * n))
    assert w.rec().state == JobState.failed and w.kube.deleted == [name]


def test_a_tick_that_could_not_ask_breaks_the_run(w: World) -> None:
    """A tick that could not list the Jobs saw nothing: the next sighting starts over."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.stuck(name, "CreateContainerConfigError", NO_SECRET)
    w.tick(OPEN + timedelta(seconds=30))
    w.tick(OPEN + timedelta(seconds=60))
    w.kube.list_error = KubeError(None, "connection reset")
    w.tick(OPEN + timedelta(seconds=90))
    assert w.rec().definitive_sightings == 2  # unchanged: nothing was seen
    w.kube.list_error = None
    w.tick(OPEN + timedelta(seconds=120))
    assert w.rec().definitive_sightings == 1 and w.rec().state == JobState.running


@pytest.mark.parametrize("reason", ["ImagePullBackOff", "ErrImagePull", "CreateContainerError"])
def test_a_transient_container_wait_is_only_a_waiting_reason(w: World, reason: str) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.stuck(name, reason, "registry timeout")
    for i in range(1, 5):
        w.tick(OPEN + timedelta(seconds=30 * i))
    r = w.rec()
    assert r.state == JobState.running and w.kube.deleted == []
    assert r.waiting_reason == f"{reason}: registry timeout"


# ------------------------------------------------------------------------------ run_forever


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 — the stdlib's name
        self.send_response(204)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


def test_run_forever_logs_a_failing_tick_and_continues(capsys: pytest.CaptureFixture[str]) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never a proxy
    stop = threading.Event()
    seen: list[int] = []

    class Flaky:
        last_tick_at = None

        def tick(self, now: datetime) -> TickSummary:
            assert now.tzinfo is not None
            seen.append(direct.open(f"http://127.0.0.1:{port}/healthz").status)
            if len(seen) == 1:
                raise RuntimeError("api server unreachable")
            if len(seen) == 3:
                stop.set()
            return TickSummary(started=[JID] if len(seen) == 2 else [])

    run_forever(Flaky(), server, interval_s=0.01, stop=stop)  # type: ignore[arg-type]
    assert seen == [204, 204, 204]  # the API was served while the loop ran
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["event"] == "tick_failed" and "api server unreachable" in lines[0]["error"]
    assert lines[1]["event"] == "tick" and lines[1]["started"] == [JID]
    assert len(lines) == 2  # an idle tick logs nothing
    with pytest.raises((urllib.error.URLError, ConnectionError, OSError)):
        direct.open(f"http://127.0.0.1:{port}/healthz", timeout=1)


def test_run_forever_log_lines_carry_tick_durations(capsys: pytest.CaptureFixture[str]) -> None:
    """The pod log's tick lines, pinned: a failing tick logs how long it ran (the slowest tick is
    often the one that fails), a busy tick its summary, and a tick over half the interval
    ``slow_tick`` -- a failing one included, which used to log neither."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    stop = threading.Event()
    clock = [100.0]
    calls: list[int] = []

    class Ticks:
        last_tick_at = None

        def tick(self, now: datetime) -> TickSummary:
            calls.append(1)
            if len(calls) == 1:
                clock[0] += 2.5
                raise RuntimeError("api server unreachable")
            if len(calls) == 2:
                clock[0] += 21.0
                raise KubeError(504, "gateway timeout")
            clock[0] += 18.0
            stop.set()
            return TickSummary(started=[JID], duration_s=18.0)

    run_forever(Ticks(), server, interval_s=0.01, stop=stop,  # type: ignore[arg-type]
                monotonic=lambda: clock[0])
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(x["event"], x.get("duration_s")) for x in lines] == [
        ("tick_failed", 2.5), ("tick_failed", 21.0), ("slow_tick", 21.0),
        ("tick", 18.0), ("slow_tick", 18.0)]
    assert lines[0]["error"] == "RuntimeError: api server unreachable"
    assert lines[1]["error"].startswith("HTTP 504") and "traceback" in lines[1]


# ------------------------------------------------------------------------------ _RealKubeOps (M10)


class _ApiError(Exception):
    def __init__(self, status: int, reason: str = "", body: str | None = None) -> None:
        super().__init__(reason)
        self.status, self.reason, self.body = status, reason, body


class _Recorder:
    def __init__(self, calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]],
                 replies: dict[str, Any]) -> None:
        self._calls, self._replies = calls, replies

    def __getattr__(self, method: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            self._calls.append((method, args, kwargs))
            reply = self._replies.get(method)
            if isinstance(reply, Exception):
                raise reply
            return reply

        return call


def _stub_kubernetes(monkeypatch: pytest.MonkeyPatch, replies: dict[str, Any]) -> list[Any]:
    import sys
    import types

    calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
    pkg = types.ModuleType("kubernetes")
    client = types.ModuleType("kubernetes.client")
    config = types.ModuleType("kubernetes.config")
    client.BatchV1Api = lambda api: _Recorder(calls, replies)  # type: ignore[attr-defined]
    client.CoreV1Api = lambda api: _Recorder(calls, replies)  # type: ignore[attr-defined]
    pkg.client, pkg.config = client, config  # type: ignore[attr-defined]
    for name, mod in (("kubernetes", pkg), ("kubernetes.client", client),
                      ("kubernetes.config", config)):
        monkeypatch.setitem(sys.modules, name, mod)
    return calls


def test_real_kube_ops_call_shapes(monkeypatch: pytest.MonkeyPatch) -> None:
    job = SimpleNamespace(
        metadata=SimpleNamespace(name="lab-p-x-s1", uid="u-1", labels={
            "app.kubernetes.io/managed-by": "laboratory", "lab-job-id": JID, "lab-segment": "1"}),
        status=SimpleNamespace(conditions=None, active=1, ready=1),
    )
    pod = SimpleNamespace(metadata=SimpleNamespace(name="lab-p-x-s1-abcde"),
                          status=SimpleNamespace(phase="Running"))
    calls = _stub_kubernetes(monkeypatch, {
        "list_namespaced_job": SimpleNamespace(items=[job]),
        "list_namespaced_pod": SimpleNamespace(items=[pod]),
        "read_namespaced_config_map": SimpleNamespace(data={JID: "x"}),
    })
    ops = kube_mod._RealKubeOps(object(), "ns1")
    manifest = {"metadata": {"name": "lab-p-x-s1"}}
    ops.create_job(manifest)
    ops.delete_job("lab-p-x-s1")
    assert ops.pods_for("lab-p-x-s1") == [KPod("lab-p-x-s1-abcde", "running")]
    [k] = ops.list_lab_jobs()
    assert (k.name, k.uid, k.segment, k.phase) == ("lab-p-x-s1", "u-1", 1, "running")
    assert ops.read_configmap("lab-cancel") == {JID: "x"}
    ops.emit_event("lab-p-x-s1", "LabGpuReleaseUnconfirmed", "segment 1: unknown", uid="u-1")
    t = {"_request_timeout": kube_mod.API_TIMEOUT}
    assert [(m, a, kw) for m, a, kw in calls[:5]] == [
        ("create_namespaced_job", ("ns1",), {"body": manifest, **t}),
        ("delete_namespaced_job", ("lab-p-x-s1", "ns1"),
         {"propagation_policy": "Foreground", **t}),
        ("list_namespaced_pod", ("ns1",), {"label_selector": "job-name=lab-p-x-s1", **t}),
        ("list_namespaced_job", ("ns1",),
         {"label_selector": "app.kubernetes.io/managed-by=laboratory", **t}),
        ("read_namespaced_config_map", ("lab-cancel", "ns1"), t),
    ]
    method, args, kwargs = calls[5]
    assert method == "create_namespaced_event" and args[0] == "ns1" and kwargs == t
    body = args[1]
    assert body["involvedObject"] == {"apiVersion": "batch/v1", "kind": "Job",
                                      "name": "lab-p-x-s1", "namespace": "ns1", "uid": "u-1"}
    assert body["reason"] == "LabGpuReleaseUnconfirmed" and body["type"] == "Warning"
    assert body["firstTimestamp"].endswith("Z")


def test_real_kube_ops_maps_api_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_kubernetes(monkeypatch, {
        "read_namespaced_config_map": _ApiError(404, "Not Found"),
        "delete_namespaced_job": _ApiError(403, "Forbidden", '{"message": "jobs is forbidden"}'),
        "list_namespaced_job": RuntimeError("connection reset"),
    })
    ops = kube_mod._RealKubeOps(object(), "ns1")
    assert ops.read_configmap("lab-schedule") is None
    with pytest.raises(KubeError) as e403:
        ops.delete_job("j")
    assert e403.value.status == 403 and "jobs is forbidden" in str(e403.value)
    with pytest.raises(KubeError) as enone:
        ops.list_lab_jobs()
    assert enone.value.status is None
    assert release(ops, "j", wait_s=0, poll_s=0) == "failed"


# ------------------------------------------------------------------------------ record grace (F2)
#
# Live (EFS): the wrapper appended a correct record and the pod exited 0, but the controller's
# tick 4 s later could not see segments.jsonl (an NFS client caches "no such file" for up to a
# minute) and recorded `failed / pod lost: succeeded (no segment record)` -- forever, since the
# outcome is ingested exactly once. A finished segment now waits RECORD_GRACE_S for its record,
# then reads the Job's pod log, and only then decides from the Job's end.


def record_line(segment: int, outcome: str = "finished", *, exit_code: int | None = 0,
                started: datetime = OPEN, ended: datetime = OPEN + timedelta(hours=1),
                run_seconds: float = 3000.0, saved: bool = False) -> dict[str, Any]:
    """The record the wrapper writes (to segments.jsonl and, prefixed, to the pod log)."""
    return {"segment": segment, "started_at": started.isoformat(),
            "entry_started_at": (started + timedelta(seconds=60)).isoformat(),
            "ended_at": ended.isoformat(), "outcome": outcome, "exit_code": exit_code,
            "saved_checkpoint": saved, "checkpoint_bytes": 0, "run_seconds": run_seconds,
            "disk_full": False}


def pod_log(*records: dict[str, Any], before: str = "step 899\nstep 900\n") -> str:
    lines = [f"[lab-wrapper] record: {json.dumps(r)}" for r in records]
    return before + "[lab-wrapper] 2026-12-02T22:00:00+00:00 segment 1 finished (exit 0)\n" + \
        "".join(line + "\n" for line in lines)


def test_record_grace_is_two_minutes() -> None:
    from lab.openshift import controller as ctl

    assert ctl.RECORD_GRACE_S == 120.0


def test_record_appearing_after_job_finished_is_ingested(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    done = OPEN + timedelta(hours=1)
    w.kube.set_phase(name, "succeeded")  # the record is on the volume, but not visible here yet
    s = w.tick(done)
    r = w.rec()
    assert r.state == JobState.running and r.active_job == name and r.ingested_segments == 0
    assert r.record_wait_since == done and r.end_reason is None
    assert s.finished == [] and s.errors == [] and s.released == []
    assert name in w.kube.jobs and w.kube.deleted == []  # kept: its pod log is the fallback

    record_segment(w.store, JID, 1, "finished", started=OPEN, ended=done - timedelta(seconds=4),
                   exit_code=0, run_seconds=3000.0)  # the cached "no such file" has expired
    s = w.tick(done + timedelta(seconds=30))
    r = w.rec()
    assert (r.state, r.end_reason, r.exit_code) == (JobState.succeeded, "completed", 0)
    assert r.run_seconds == 3000.0 and r.ended_at == done - timedelta(seconds=4)
    assert r.record_wait_since is None and r.active_job is None and r.ingested_segments == 1
    assert s.finished == [JID] and s.released == [name] and s.errors == []
    assert releases(w.store) == [(1, "confirmed")] and name not in w.kube.jobs
    assert w.kube.log_reads == []  # the volume answered inside the grace: no log read


def test_no_record_after_grace_uses_pod_log(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    done = OPEN + timedelta(hours=1)
    w.kube.set_phase(name, "succeeded")
    w.kube.pod_logs[name] = pod_log(record_line(1, run_seconds=3333.0))
    for dt in (0, 30, 60, 90):
        s = w.tick(done + timedelta(seconds=dt))
        assert w.rec().state == JobState.running and s.finished == [], dt
    assert w.kube.log_reads == []  # the log is the last resort, read once the grace is over

    s = w.tick(done + GRACE)
    r = w.rec()
    assert (r.state, r.end_reason, r.exit_code) == (JobState.succeeded, "completed", 0)
    assert r.run_seconds == 3333.0 and r.ingested_segments == 1 and r.record_wait_since is None
    assert w.kube.log_reads == [(name, 1)]
    assert any(JID in e and "pod log" in e for e in s.errors)  # the volume failed us: said
    assert s.finished == [JID] and releases(w.store) == [(1, "confirmed")]
    assert r.active_job is None and name not in w.kube.jobs  # deleted only after the read


def test_no_record_anywhere_after_grace_is_pod_lost(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    done = OPEN + timedelta(hours=1)
    w.kube.set_phase(name, "succeeded")
    # The log holds nothing for this segment: another segment's record, a torn one, garbage.
    w.kube.pod_logs[name] = pod_log(record_line(2)) + "[lab-wrapper] record: {\"segment\": 1, \n"
    for dt in (0, 60, 119):
        s = w.tick(done + timedelta(seconds=dt))
        assert w.rec().state == JobState.running and s.finished == [], dt
    s = w.tick(done + GRACE)
    r = w.rec()
    assert (r.state, r.end_reason) == (JobState.failed, "pod lost: succeeded (no segment record)")
    assert r.ended_at == done and r.terminal_at == done + GRACE  # it ended when first seen over
    assert s.finished == [JID] and releases(w.store) == [(1, "confirmed")]
    assert r.active_job is None and r.record_wait_since is None and name not in w.kube.jobs
    assert w.kube.log_reads == [(name, 1)]

    # Exactly once: a record that turns up after the verdict changes nothing.
    record_segment(w.store, JID, 1, "finished", started=OPEN, ended=done, exit_code=0)
    s = w.tick(done + GRACE + timedelta(seconds=30))
    assert w.rec() == r and s.finished == []


def test_finished_job_not_deleted_before_ingest_or_grace(w: World) -> None:
    submit(w.store, gpus=4)
    name = w.start_running()
    submit(w.store, JID2, gpus=4, minutes=5)
    seen = STOP_AT - timedelta(seconds=20)
    w.kube.set_phase(name, "succeeded")  # done just before the window's stop time
    for when in (seen, STOP_AT, STOP_AT + timedelta(seconds=30)):  # ...and through it
        s = w.tick(when)
        # A Completed pod holds no GPU, and deleting its Job would take the pod log with it.
        assert name in w.kube.jobs and w.kube.deleted == [], when
        assert s.stopped == [] and s.released == [] and s.finished == [], when
        r = w.rec()
        assert r.active_job == name and r.record_wait_since == seen, when
        assert len(w.kube.created) == 1, when  # still counted toward the cap: JID2 waits
    assert w.rec(JID2).paused_reason is not None

    record_segment(w.store, JID, 1, "finished", started=OPEN, ended=seen - timedelta(seconds=5),
                   exit_code=0)
    s = w.tick(STOP_AT + timedelta(seconds=60))
    r = w.rec()
    assert r.state == JobState.succeeded and r.active_job is None
    assert w.kube.deleted == [name] and name not in w.kube.jobs and s.released == [name]
    assert releases(w.store) == [(1, "confirmed")]


def test_running_job_at_close_still_released_immediately(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)  # the wrapper saves inside its grace
    submit(w.store, JID2, minutes=1)
    name2 = w.start_running(JID2, at=OPEN + timedelta(minutes=1))
    # A Job read as Complete whose pod still runs (the condition is ahead of the pod) holds GPUs:
    # it is not a finished segment waiting for its record.
    w.kube.jobs[name2].phase = "succeeded"
    s = w.tick(STOP_AT)
    assert sorted(s.stopped) == sorted([JID, JID2])
    assert sorted(w.kube.deleted) == sorted([name, name2])  # at close - grace, as before
    assert w.rec().release_started_at == STOP_AT and w.rec(JID2).release_started_at == STOP_AT
    assert releases(w.store, JID2) == [(1, "confirmed")]  # its pod went with the delete

    # The stopped pod goes without a record the volume shows: the verdict waits for it too.
    w.kube.drop_pods(name)
    s = w.tick(STOP_AT + timedelta(minutes=1))
    assert releases(w.store) == [(1, "confirmed")] and s.released == [name]
    r = w.rec()
    assert r.state == JobState.running and r.active_job == name
    assert r.record_wait_since == STOP_AT + timedelta(minutes=1)
    s = w.tick(STOP_AT + timedelta(minutes=1) + GRACE)
    r = w.rec()
    assert (r.state, r.paused_reason, r.end_reason) == (JobState.paused, "window_closed", None)
    assert r.active_job is None and r.unsaved_pauses == 0
    assert s.released == [] and releases(w.store) == [(1, "confirmed")]  # not re-reported


def test_record_wait_survives_a_controller_restart(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    done = OPEN + timedelta(hours=1)
    w.kube.set_phase(name, "failed")
    w.tick(done)
    assert w.rec().record_wait_since == done
    c2 = Controller(w.store, w.kube, SETTINGS, release_wait_s=0, release_poll_s=0)
    c2.tick(done + timedelta(seconds=90))  # restarted: the grace runs from the first sight
    assert w.rec().state == JobState.running and w.rec().record_wait_since == done
    c2.tick(done + GRACE)
    r = w.rec()
    assert (r.state, r.end_reason) == (JobState.failed, "pod lost: failed")
    assert r.ingested_segments == 1 and r.ended_at == done


def test_record_wait_is_forgotten_when_the_segment_is_running_again(w: World) -> None:
    """Task 14 review: one anomalous tick (the Job read as over with no record, then running
    again) must not leave its timestamp behind -- a later end would otherwise be judged at once,
    as of that stale first sight, instead of getting its grace (here: "pod lost" at once)."""
    submit(w.store)
    name = w.start_running()
    blip = OPEN + timedelta(hours=1)
    w.kube.set_phase(name, "failed")
    w.tick(blip)
    assert w.rec().record_wait_since == blip
    w.kube.set_phase(name, "running")
    w.tick(blip + timedelta(seconds=30))
    r = w.rec()
    assert r.record_wait_since is None and r.state == JobState.running and r.active_job == name

    later = OPEN + timedelta(hours=3)
    w.kube.set_phase(name, "failed")
    s = w.tick(later)
    r = w.rec()
    assert r.state == JobState.running and r.record_wait_since == later and s.finished == []
    record_segment(w.store, JID, 1, "paused", started=OPEN, ended=later - timedelta(seconds=5),
                   saved=True)
    s = w.tick(later + timedelta(seconds=30))  # the record decides: paused, and (the window is
    r = w.rec()                                 # open) resumed at once as segment 2
    assert r.ingested_segments == 1 and r.end_reason is None and s.finished == []
    assert r.state == JobState.running and r.segments == 2 and s.started == [JID]


@pytest.mark.parametrize("pending", ["running", "pods-unlistable"])
def test_every_pending_ingest_clears_the_record_wait(w: World, pending: str) -> None:
    submit(w.store)
    name = w.start_running()
    blip = OPEN + timedelta(hours=1)
    w.kube.set_phase(name, "failed")
    w.tick(blip)
    assert w.rec().record_wait_since == blip
    if pending == "running":
        w.kube.pods[name] = [KPod(f"{name}-x7k2p", "running")]  # a pod is still at work
    else:
        w.kube.pods_errors[name] = KubeError(None, "connection reset")
    w.tick(blip + timedelta(seconds=30))
    assert w.rec().record_wait_since is None


def test_pod_log_errors_are_no_record(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    done = OPEN + timedelta(hours=1)
    w.kube.set_phase(name, "succeeded")
    w.kube.pod_logs[name] = pod_log(record_line(1))
    w.kube.pod_log_error = RuntimeError("connection reset")  # a breach of "never raises"
    w.tick(done)
    s = w.tick(done + GRACE)
    r = w.rec()
    assert r.state == JobState.failed and r.end_reason == "pod lost: succeeded (no segment record)"
    assert any("connection reset" in e for e in s.errors)


def test_record_from_log_takes_this_segments_last_whole_record() -> None:
    from lab.openshift.kube import record_from_log

    one, two = record_line(1, run_seconds=1.0), record_line(1, run_seconds=2.0)
    p = "[lab-wrapper] record: "
    text = "\n".join([
        f"{p}{json.dumps(one)}",
        f"{p}{json.dumps(record_line(2))}",  # another segment's
        f"{p}" + json.dumps({**one, "segment": True}),  # a bool is not a segment number
        f"{p}[1, 2]",  # not an object
        f"{p}{{\"segment\": 1, \"outco",  # torn
        f"partial output with no newline{p}{json.dumps(two)}",  # glued to the child's output
        "ordinary output",
    ])
    assert record_from_log(text, 1) == two
    assert record_from_log(text, 2) == record_line(2)
    assert record_from_log(text, 3) is None
    assert record_from_log("", 1) is None


def test_real_segment_record_from_log_call_shapes(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = record_line(1)

    def pod(name: str, created: datetime) -> SimpleNamespace:
        return SimpleNamespace(metadata=SimpleNamespace(name=name, creation_timestamp=created),
                               status=SimpleNamespace(phase="Succeeded"))

    raw = SimpleNamespace(data=pod_log(rec).encode(), release_conn=lambda: None)
    calls = _stub_kubernetes(monkeypatch, {
        "list_namespaced_pod": SimpleNamespace(items=[pod("lab-p-x-s1-abcde", OPEN)]),
        "read_namespaced_pod_log": raw,
    })
    ops = kube_mod._RealKubeOps(object(), "ns1")
    assert ops.segment_record_from_log("lab-p-x-s1", 1) == rec
    # A hung listing or log read never stalls the tick (and the close - grace deletes behind it).
    assert kube_mod.POD_LOG_TIMEOUT_S == 10
    assert calls[0] == ("list_namespaced_pod", ("ns1",), {"label_selector": "job-name=lab-p-x-s1",
                                                          "_request_timeout": 10})
    method, args, kwargs = calls[1]
    assert (method, args) == ("read_namespaced_pod_log", ("lab-p-x-s1-abcde", "ns1"))
    assert kwargs["tail_lines"] == 200 and kwargs["_preload_content"] is False
    assert kwargs["_request_timeout"] == 10
    assert ops.segment_record_from_log("lab-p-x-s1", 2) is None  # another segment's: no

    _stub_kubernetes(monkeypatch, {
        "list_namespaced_pod": SimpleNamespace(items=[pod("lab-p-x-s1-abcde", OPEN)]),
        "read_namespaced_pod_log": _ApiError(404, "Not Found"),
    })
    assert ops.segment_record_from_log("lab-p-x-s1", 1) is None  # any error: no record
    _stub_kubernetes(monkeypatch, {"list_namespaced_pod": RuntimeError("connection reset")})
    assert ops.segment_record_from_log("lab-p-x-s1", 1) is None


def test_segments_reader_lists_the_job_dir_before_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A READDIR before the open: what makes an NFS client drop a cached "no such file"."""
    import lab.openshift.state as state_mod

    store = VolumeStore(tmp_path)
    submit(store)
    seen: list[str] = []
    real = os.listdir

    def spy(path: Any = ".") -> list[str]:
        seen.append(str(path))
        return real(path)

    monkeypatch.setattr(state_mod.os, "listdir", spy)
    assert store.segments(JID) == []
    assert seen == [str(store.job_dir(JID))]


# ------------------------------------------------------------------------------ I2: no silent stall


def test_every_real_kube_call_carries_the_request_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """I2: with no ``_request_timeout`` a call to an API server that accepts and never answers
    hangs the tick -- and the ``close - grace`` deletes behind it -- forever. Every call of
    ``_RealKubeOps`` carries :data:`API_TIMEOUT` (connect, read); the pod-log fallback keeps its
    own, shorter bound."""
    job = SimpleNamespace(
        metadata=SimpleNamespace(name="lab-p-x-s1", uid="u-1", labels={
            "app.kubernetes.io/managed-by": "laboratory", "lab-job-id": JID, "lab-segment": "1"}),
        status=SimpleNamespace(conditions=None, active=1, ready=1))
    pending = SimpleNamespace(metadata=SimpleNamespace(name="p"), status=SimpleNamespace(
        phase="Pending", conditions=[], init_container_statuses=None, container_statuses=None))
    replies: dict[str, Any] = {
        "list_namespaced_job": SimpleNamespace(items=[job]),
        "list_namespaced_pod": SimpleNamespace(items=[]),
        "list_namespaced_event": SimpleNamespace(items=[]),
        "read_namespaced_config_map": SimpleNamespace(data={}),
    }
    calls = _stub_kubernetes(monkeypatch, replies)
    ops = kube_mod._RealKubeOps(object(), "ns1")
    ops.list_lab_jobs()
    ops.create_job({"metadata": {"name": "lab-p-x-s1"}})
    ops.delete_job("lab-p-x-s1")
    ops.pods_for("lab-p-x-s1")
    ops.read_configmap("lab-cancel")
    ops.emit_event("lab-p-x-s1", "R", "m")
    ops.mark_cancelled(JID, "v")
    ops.pod_issue("lab-p-x-s1")  # no pod: lists the pods, then the Job's events
    replies["list_namespaced_pod"] = SimpleNamespace(items=[pending])
    ops.pod_issue("lab-p-x-s1")
    assert kube_mod.API_TIMEOUT == (5, 30)
    seen = {m for m, _a, _kw in calls}
    assert seen == {"list_namespaced_job", "create_namespaced_job", "delete_namespaced_job",
                    "list_namespaced_pod", "read_namespaced_config_map",
                    "create_namespaced_event", "patch_namespaced_config_map",
                    "list_namespaced_event"}
    for method, _args, kwargs in calls:
        assert kwargs.get("_request_timeout") == kube_mod.API_TIMEOUT, method

    calls.clear()
    replies["read_namespaced_pod_log"] = SimpleNamespace(data=b"")
    ops.segment_record_from_log("lab-p-x-s1", 1)
    assert calls and all(kw.get("_request_timeout") == kube_mod.POD_LOG_TIMEOUT_S
                         for _m, _a, kw in calls)


def test_a_slow_tick_does_not_start_a_segment_past_its_slice(tmp_path: Path) -> None:
    """I2: decide() judged the slice at the tick's start; a tick slowed by an API or volume
    stall reaches the create later. The clock is read again right before it: a slice that is
    no longer there is left for the next tick, never started short."""
    elapsed = [0.0]
    w = make_world(tmp_path, monotonic=lambda: elapsed[0])
    submit(w.store)
    late = CLOSE - timedelta(seconds=600 + 600 + 60)  # min slice (grace + 600 s) + 60 s
    real_spec = w.store.spec

    def slow_spec(jid: str) -> Any:  # the tick reads every spec before deciding
        elapsed[0] = 120.0  # ...and then stalls for two minutes
        return real_spec(jid)

    w.store.spec = slow_spec  # type: ignore[method-assign]
    s = w.tick(late)
    assert s.started == [] and w.kube.created == []
    r = w.rec()
    assert r.state == JobState.queued and r.active_job is None


def test_the_segment_deadline_counts_from_the_fresh_clock(tmp_path: Path) -> None:
    """I2: ``activeDeadlineSeconds`` is the stop instant (close - grace) minus *now at the
    create*, not minus the tick's start: a 100 s stall would otherwise let the Job run 100 s
    past ``close - grace``."""
    elapsed = [0.0]
    w = make_world(tmp_path, monotonic=lambda: elapsed[0])
    submit(w.store)
    real_spec = w.store.spec

    def slow_spec(jid: str) -> Any:
        elapsed[0] = 100.0
        return real_spec(jid)

    w.store.spec = slow_spec  # type: ignore[method-assign]
    s = w.tick(OPEN)
    assert s.started == [JID]
    [m] = w.kube.created
    fresh = OPEN + timedelta(seconds=100)
    assert m["spec"]["activeDeadlineSeconds"] == int((STOP_AT - fresh).total_seconds())
    assert m["spec"]["template"]["spec"]["activeDeadlineSeconds"] == int(
        (STOP_AT - fresh).total_seconds())
    r = w.rec()
    assert r.active_started_at == fresh and r.active_deadline_at == STOP_AT


# ------------------------------------------------------------------------------ I5: create refused

ADMISSION = ('admission webhook "gpu-policy.example.com" denied the request: '
             'nvidia.com/gpu requests are not allowed in this namespace')


def test_a_definitive_create_refusal_is_shown_then_fails_the_job_on_the_fourth_tick(
    w: World,
) -> None:
    """I5: a non-409 4xx from the Job create (an admission webhook, RBAC, an invalid object) was
    raised into the tick's errors and retried every tick forever, the job reading `queued` with
    no reason. It is now the job's ``waiting_reason`` at once, and on the fourth consecutive tick
    (the CreateContainerConfigError rule) the job fails with it."""
    submit(w.store)
    w.kube.create_errors[JID] = KubeError(403, ADMISSION, reason="Forbidden")
    for n in range(3):
        s = w.tick(OPEN + timedelta(seconds=30 * n))
        r = w.rec()
        assert r.state == JobState.queued and s.started == [] and w.kube.created == [], n
        assert r.waiting_reason == f"cannot create the segment Job: 403 Forbidden: {ADMISSION}"
        assert r.definitive_sightings == n + 1
        assert any(JID in e and "cannot create" in e for e in s.errors)
    s = w.tick(OPEN + timedelta(seconds=90))
    r = w.rec()
    assert r.state == JobState.failed and s.finished == [JID]
    assert r.end_reason == f"cannot create the segment Job: 403 Forbidden: {ADMISSION}"
    assert r.waiting_reason is None and r.active_job is None and w.kube.created == []
    w.tick(OPEN + timedelta(seconds=120))
    assert w.rec().state == JobState.failed and w.kube.created == []


def test_a_create_refusal_is_counted_only_on_consecutive_ticks(w: World) -> None:
    submit(w.store)
    w.kube.create_errors[JID] = KubeError(422, "spec.template: Invalid value",
                                          reason="Unprocessable Entity")
    w.tick(OPEN)
    w.tick(OPEN + timedelta(seconds=30))
    assert w.rec().definitive_sightings == 2
    restarted = Controller(w.store, w.kube, SETTINGS, release_wait_s=0, release_poll_s=0,
                           monotonic=lambda: 0.0)
    restarted.tick(OPEN + timedelta(seconds=60))  # a restarted controller was not watching
    assert w.rec().definitive_sightings == 1 and w.rec().state == JobState.queued
    w.kube.create_errors.clear()
    restarted.tick(OPEN + timedelta(seconds=90))
    r = w.rec()
    assert r.state == JobState.running and r.waiting_reason is None
    assert r.definitive_sightings == 0


@pytest.mark.parametrize("status, message, shown", [
    (500, "etcdserver: request timed out",
     "cannot create the segment Job (retrying): 500 Internal Server Error: etcdserver: request "
     "timed out"),
    (None, "connection reset by peer",
     "cannot create the segment Job (retrying): no answer: connection reset by peer"),
    (429, "too many requests", "cannot create the segment Job (retrying): 429 Too Many "
     "Requests: too many requests"),
    (403, 'jobs.batch "x" is forbidden: exceeded quota: compute, requested: count/jobs.batch=1, '
          'used: count/jobs.batch=5, limited: count/jobs.batch=5',
     "cannot create the segment Job (retrying): exceeded quota compute: count/jobs.batch "
     "requested 1, used 5/5"),
])
def test_a_passing_create_refusal_keeps_retrying_with_a_reason(
    w: World, status: int | None, message: str, shown: str
) -> None:
    """5xx, no answer, throttling -- and a quota that is full *now* (the namespace's Job count:
    it frees as other Jobs end, so failing the job on it would record an outcome that is not
    true) -- are waited out: shown, never counted, never failing the job."""
    submit(w.store)
    reasons = {500: "Internal Server Error", 429: "Too Many Requests", 403: "Forbidden"}
    w.kube.create_errors[JID] = KubeError(status, message, reason=reasons.get(status or 0, ""))
    for n in range(6):
        w.tick(OPEN + timedelta(seconds=30 * n))
        r = w.rec()
        assert r.state == JobState.queued and r.waiting_reason == shown
        assert r.definitive_sightings == 0
    w.kube.create_errors.clear()
    w.tick(OPEN + timedelta(minutes=5))
    assert w.rec().state == JobState.running and w.rec().waiting_reason is None


# ------------------------------------------------------------------------------ F13: refused client-side


def _validation_error() -> Exception:
    """A call the client refuses before sending it, as kubernetes 37 does: a pydantic
    ``ValidationError`` (two problems, like the live one: limits and requests)."""
    from pydantic import BaseModel, ValidationError

    class Resources(BaseModel):
        limits: dict[str, StrictStr]
        requests: dict[str, StrictStr]

    try:
        Resources.model_validate({"limits": {"nvidia.com/gpu": 1},
                                  "requests": {"nvidia.com/gpu": 1}})
    except ValidationError as e:
        return e
    raise AssertionError("the model accepted an int quantity")


REFUSED = ("cannot create the segment Job: the request was invalid: "
           "limits.`nvidia.com/gpu`: Input should be a valid string (and 1 more)")


def test_kube_error_reads_a_client_side_refusal_as_invalid_not_no_answer() -> None:
    """F13: the client's own refusal had no HTTP status, so it read "no answer" -- a passing
    condition, retried forever with the job sitting ``queued``. It is a verdict on the request:
    ``invalid``, with its first problem in one line."""
    err = kube_mod.kube_error(_validation_error())
    assert err.status is None and err.invalid is True
    assert err.message == "limits.`nvidia.com/gpu`: Input should be a valid string (and 1 more)"
    assert str(err) == f"the request was invalid: {err.message}"
    for exc in (TypeError("create_namespaced_job() got an unexpected keyword argument 'x'\n.."),
                ValueError("Invalid value for `name`, must not be `None`")):
        e = kube_mod.kube_error(exc)
        assert e.invalid is True and e.status is None
        assert e.message == str(exc).splitlines()[0]
    assert kube_mod.kube_error(KeyError("x")).invalid is False  # a bug elsewhere: unchanged
    assert KubeError(422, "Invalid value").invalid is False


class _Status0(Exception):
    """kubernetes' answer-less ``ApiException(status=0)`` (a TLS or websocket failure)."""

    status = 0


def _raised_while_handling(cause: BaseException, exc: BaseException) -> BaseException:
    try:
        try:
            raise cause
        except BaseException:
            raise exc  # noqa: B904 — implicit context, as the client's own handlers raise
    except BaseException as e:  # noqa: BLE001
        return e


def test_kube_error_never_reads_the_network_as_invalid() -> None:
    """A network failure is "no answer", whatever its class: urllib3 has ValueError subclasses
    of its own, and a TypeError raised while handling a dropped connection (or the client's
    answer-less status-0 ApiException) is that failure, not the request's."""
    urllib3 = pytest.importorskip("urllib3")
    cases: list[BaseException] = [
        urllib3.exceptions.LocationValueError("No host specified."),  # a ValueError
        urllib3.exceptions.ProtocolError("Connection aborted."),
        urllib3.exceptions.MaxRetryError(None, "/apis/batch/v1", "timed out"),  # type: ignore[arg-type]
        ConnectionResetError(104, "Connection reset by peer"),
        TimeoutError("timed out"),
        json.JSONDecodeError("Expecting value", "<html>", 0),  # a reply, never the request
        _raised_while_handling(urllib3.exceptions.ProtocolError("aborted"),
                               TypeError("'NoneType' object is not subscriptable")),
        _raised_while_handling(ConnectionResetError(104, "reset"), ValueError("I/O on closed")),
        _raised_while_handling(_Status0("SSLError"), TypeError("decode")),
    ]
    for exc in cases:
        err = kube_mod.kube_error(exc)
        assert err.invalid is False and err.status is None, repr(exc)


def _raised_deserializing(exc: BaseException) -> BaseException:
    """``exc`` as raised inside the client's reply parsing: a ``deserialize`` frame of
    ``kubernetes.client.api_client`` on its traceback (where 36 and 37 both build a reply's
    models), without needing the client installed."""
    where: dict[str, Any] = {"__name__": "kubernetes.client.api_client"}
    exec("def deserialize(e):\n    raise e\n", where)  # noqa: S102 — a frame in that module
    try:
        where["deserialize"](exc)
    except BaseException as e:  # noqa: BLE001
        return e
    raise AssertionError("not raised")


def _reply_model_error() -> Exception:
    """kubernetes 37 failing to read a 2xx reply: a ``ValidationError`` titled by the model."""
    from pydantic import BaseModel, ValidationError

    class V1JobList(BaseModel):
        items: list[dict[str, Any]]

    try:
        V1JobList.model_validate({"kind": "JobList"})
    except ValidationError as e:
        return e
    raise AssertionError("the model accepted a list without items")


class BatchV1Api:
    """Stands in for the generated API class: kubernetes 37 validates each method's arguments
    with ``validate_call``, so a refusal is titled ``BatchV1Api.create_namespaced_job``."""

    @validate_call
    def create_namespaced_job(self, limits: dict[str, StrictStr]) -> None: ...


def _refused_argument_error() -> Exception:
    """kubernetes 37 refusing a call's arguments: a ``ValidationError`` titled by the method."""
    from pydantic import ValidationError

    try:
        BatchV1Api().create_namespaced_job(limits={"nvidia.com/gpu": 1})  # type: ignore[dict-item]
    except ValidationError as e:
        return e
    raise AssertionError("the method accepted an int quantity")


def test_kube_error_reads_a_reply_it_cannot_parse_as_no_answer_not_invalid() -> None:
    """M1: a 2xx reply the client cannot read (a ``JobList`` its models reject, an intermediary's
    ``200 text/html``) is not a verdict on the request: no answer, said as such -- never "the
    request was invalid", which would name the wrong cause (and count toward failing a job)."""
    reply = kube_mod.kube_error(_raised_deserializing(_reply_model_error()))
    assert reply.invalid is False and reply.status is None
    assert reply.message == f"{kube_mod.REPLY_UNREADABLE}: V1JobList: items: Field required"
    assert str(reply) == reply.message
    # kubernetes 36: a model's own check, raised while building the reply's models.
    old = kube_mod.kube_error(_raised_deserializing(
        ValueError("Invalid value for `items`, must not be `None`")))
    assert old.invalid is False
    assert old.message == (f"{kube_mod.REPLY_UNREADABLE}: "
                           "Invalid value for `items`, must not be `None`")
    # A refusal of the call's arguments stays one, even if it somehow surfaced while parsing;
    # and a model-titled error with no reply being read is not called a reply on a guess.
    for refused in (_raised_deserializing(_refused_argument_error()), _refused_argument_error(),
                    _reply_model_error(), ValueError("Invalid value for `name`")):
        err = kube_mod.kube_error(refused)
        assert err.invalid is True and not err.message.startswith(kube_mod.REPLY_UNREADABLE)
    assert kube_mod.kube_error(_refused_argument_error()).message == (
        "limits.`nvidia.com/gpu`: Input should be a valid string")


def test_a_cancel_mark_keeps_the_verdict_of_the_error_it_wraps() -> None:
    """M4: ``CancelMarkError`` copied the status and message of its cause but dropped
    ``invalid`` (and the reason), so a client-refused mark read as a status-less "no answer" in
    ``lab reconcile``'s report."""
    refused = kube_mod.CancelMarkError("patch", _validation_error())
    assert refused.invalid is True and refused.status is None and refused.verb == "patch"
    assert str(refused) == ("the request was invalid: patch of ConfigMap lab-cancel failed: "
                            "limits.`nvidia.com/gpu`: Input should be a valid string (and 1 more)")

    class Forbidden(Exception):
        status, reason, body = 403, "Forbidden", json.dumps({"message": "configmaps is forbidden"})

    denied = kube_mod.CancelMarkError("create", Forbidden())
    assert denied.invalid is False and denied.status == 403 and denied.reason == "Forbidden"
    assert str(denied) == "HTTP 403: create of ConfigMap lab-cancel failed: configmaps is forbidden"
    unread = kube_mod.CancelMarkError("patch", _raised_deserializing(_reply_model_error()))
    assert unread.invalid is False and kube_mod.REPLY_UNREADABLE in str(unread)


def test_a_request_the_client_refuses_fails_the_job_saying_why(w: World) -> None:
    """F13 (live): the controller's client refused every GPU segment Job (an int quantity) and
    the job waited forever, "cannot create the segment Job (retrying): no answer:
    ValidationError". A client-side refusal is definitive (I5's rule): shown at once, and the
    job fails on the fourth consecutive tick with the problem named."""
    submit(w.store)
    w.kube.create_errors[JID] = kube_mod.kube_error(_validation_error())
    for n in range(3):
        s = w.tick(OPEN + timedelta(seconds=30 * n))
        r = w.rec()
        assert r.state == JobState.queued and w.kube.created == [], n
        assert r.waiting_reason == REFUSED and r.definitive_sightings == n + 1
        assert any(JID in e and "the request was invalid" in e for e in s.errors)
    s = w.tick(OPEN + timedelta(seconds=90))
    r = w.rec()
    assert r.state == JobState.failed and s.finished == [JID] and r.end_reason == REFUSED
    assert r.waiting_reason is None and w.kube.created == []


# ------------------------------------------------------------------------------ M7: lost uploads


def _age(path: Path, at: datetime) -> None:
    for p in [path, *path.rglob("*")]:
        os.utime(p, (at.timestamp(), at.timestamp()), follow_symlinks=False)


def test_an_upload_whose_spec_never_came_is_removed_after_a_day(w: World) -> None:
    """M7: a submit that uploaded its bundle and died before the spec (or whose spec was
    refused) left ``code.tar.gz`` on the volume forever -- no record, so no job, so nothing
    ever removed it. After 24 h with nothing new in it, the controller does."""
    old_jid, fresh_jid = "20261130-080000-0b0c0d", "20261202-200000-0c0d0e"
    w.store.put_bundle(old_jid, b"x" * 1000)
    (w.store.job_dir(old_jid) / ".code.tar.gz.abc.tmp").write_bytes(b"y")  # a torn retry
    w.store.put_bundle(fresh_jid, b"x")
    submit(w.store)  # a real job, its spec in place: never touched
    _age(w.store.job_dir(old_jid), OPEN - timedelta(hours=25))
    _age(w.store.job_dir(fresh_jid), OPEN - timedelta(hours=23))
    _age(w.store.job_dir(JID), OPEN - timedelta(days=30))
    s = w.tick(OPEN)
    assert not w.store.job_dir(old_jid).exists()
    assert s.removed_uploads == [old_jid] and s.errors == []
    assert (w.store.job_dir(fresh_jid) / "code.tar.gz").exists()  # still within its day
    assert (w.store.job_dir(JID) / "code.tar.gz").exists() and w.store.job_ids() == [JID]


def test_an_abandoned_upload_with_a_spec_or_a_record_is_never_removed(w: World) -> None:
    jid = "20261130-080000-0b0c0d"
    w.store.put_bundle(jid, b"x")
    (w.store.job_dir(jid) / "spec.json").write_text("{}")  # a put_spec that died midway
    _age(w.store.job_dir(jid), OPEN - timedelta(days=3))
    s = w.tick(OPEN)
    assert (w.store.job_dir(jid) / "code.tar.gz").exists() and s.removed_uploads == []


# ------------------------------------------------------------------------------ M8: settled jobs


def test_a_settled_job_is_not_read_again_every_tick(w: World, monkeypatch: pytest.MonkeyPatch,
                                                    ) -> None:
    """M8: a finished job whose workspace is gone has nothing left to do but its checkpoint TTL,
    yet every tick re-read its record and spec -- two round trips each on an NFS-like volume,
    for every job the namespace ever ran. Once settled it is read again at most hourly."""
    submit(w.store)
    submit(w.store, JID2, minutes=5)
    w.store.write_record(w.rec().model_copy(update={
        "state": JobState.succeeded, "terminal_at": BEFORE, "ended_at": BEFORE,
        "workspace_cleaned": True}))
    reads: list[str] = []
    real_record, real_spec = w.store.record, w.store.spec

    def record(jid: str) -> Any:
        reads.append(jid)
        return real_record(jid)

    def spec(jid: str) -> Any:
        reads.append(jid)
        return real_spec(jid)

    monkeypatch.setattr(w.store, "record", record)
    monkeypatch.setattr(w.store, "spec", spec)
    w.tick(BEFORE)
    assert reads.count(JID) == 2  # read once, found settled
    reads.clear()
    w.tick(BEFORE + timedelta(seconds=30))
    w.tick(BEFORE + timedelta(minutes=59))
    assert JID not in reads and reads.count(JID2) >= 4  # the live job is read every tick
    reads.clear()
    w.tick(BEFORE + timedelta(minutes=61))  # the hourly re-scan (checkpoint TTL)
    assert reads.count(JID) == 2


def test_a_settled_job_with_a_live_segment_job_is_read_at_once(w: World) -> None:
    """Never blind: a settled job that has a lab Job listed again (a stray) is read and handled
    that very tick, cached or not."""
    submit(w.store)
    w.store.write_record(w.rec().model_copy(update={
        "state": JobState.succeeded, "terminal_at": BEFORE, "ended_at": BEFORE,
        "workspace_cleaned": True, "segments": 1}))
    w.tick(BEFORE)
    stray = segment_job(make_spec(JID), 2, 600, CLOSE, None, SETTINGS)
    w.kube.create_job(stray)
    w.kube.drop_pods(stray["metadata"]["name"])
    s = w.tick(BEFORE + timedelta(seconds=30))
    assert any("stray" in e for e in s.errors) and stray["metadata"]["name"] in w.kube.deleted


# ------------------------------------------------------------------------------ F12: OOM kills


def _terminated(w: World, name: str, reason: str, exit_code: int) -> None:
    """The Job failed and its pod's container terminated for ``reason``."""
    w.kube.set_phase(name, "failed")
    w.kube.terminate(name, reason, exit_code)


def test_an_oom_killed_pod_with_no_record_says_out_of_memory(w: World) -> None:
    """F12 (live): a cgroup v2 OOM kill takes the whole container (memory.oom.group), wrapper
    included: no record, and the job read "pod lost: failed" -- sending the researcher to the
    cluster instead of to --memory. The pod's own terminated reason now says what happened."""
    submit(w.store)  # an H100:1 job with no --memory: the 16Gi GPU default
    name = w.start_running()
    _terminated(w, name, "OOMKilled", 137)
    now = OPEN + timedelta(hours=1)
    w.tick(now)
    s = w.tick(now + GRACE)
    r = w.rec()
    assert r.state == JobState.failed and s.finished == [JID] and r.exit_code == 137
    assert r.end_reason == ("out of memory: segment 1 was OOM-killed at its 16Gi memory limit "
                            "-- raise --memory (the job asked for no --memory: 16Gi is the "
                            "default)")


def test_an_oom_kill_names_the_memory_the_job_asked_for(tmp_path: Path) -> None:
    w = make_world(tmp_path)
    w.store.put_bundle(JID, b"code bundle")
    w.store.put_spec(make_spec(JID).model_copy(update={"memory": "8GB"}))
    name = w.start_running()
    _terminated(w, name, "OOMKilled", 137)
    w.tick(OPEN + timedelta(hours=1))
    w.tick(OPEN + timedelta(hours=1) + GRACE)
    assert w.rec().end_reason == ("out of memory: segment 1 was OOM-killed at its 8Gi memory "
                                  "limit -- raise --memory (the job asked for 8GB)")


def test_another_terminated_reason_is_named_in_pod_lost(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    _terminated(w, name, "Error", 2)
    w.tick(OPEN + timedelta(hours=1))
    w.tick(OPEN + timedelta(hours=1) + GRACE)
    r = w.rec()
    assert (r.state, r.end_reason, r.exit_code) == (JobState.failed,
                                                    "pod lost: failed (Error, exit 2)", 2)


def test_an_oom_kill_under_the_jobs_deadline_still_pauses(w: World) -> None:
    """F12 item 4: a stop first. The Job's own deadline ended the segment (it reads
    ``deadline_exceeded``) and its pod, still listed, was OOMKilled on the way out: paused for
    the window, never failed "out of memory"."""
    submit(w.store)
    name = w.start_running()
    w.kube.set_phase(name, "deadline_exceeded")
    w.kube.terminate(name, "OOMKilled", 137)
    assert w.kube.pods[name], "the OOMKilled pod must still be listed or the test proves nothing"
    w.tick(STOP_AT + timedelta(minutes=1))
    w.tick(STOP_AT + timedelta(minutes=1) + GRACE)
    r = w.rec()
    assert r.state == JobState.paused and r.paused_reason == "window_closed", r.end_reason


def test_an_oom_kill_during_a_controller_stop_still_pauses(w: World) -> None:
    """The controller deleted the Job at close - grace (``release_started_at`` set); the pod,
    still listed, then reads OOMKilled: our stop, so paused, not out of memory."""
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)
    w.tick(STOP_AT)  # the stop: the delete is sent
    assert w.rec().release_started_at is not None
    w.kube.set_phase(name, "failed")
    w.kube.terminate(name, "OOMKilled", 137)
    assert w.kube.pods[name]
    w.tick(STOP_AT + timedelta(minutes=1))
    w.tick(STOP_AT + timedelta(minutes=1) + GRACE)
    r = w.rec()
    assert r.state == JobState.paused and r.paused_reason == "window_closed"


def test_an_oom_kill_of_a_cancelled_job_stays_cancelled(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    w.kube.linger(name)
    _terminated(w, name, "OOMKilled", 137)
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    now = OPEN + timedelta(hours=1)
    w.tick(now)
    w.tick(now + GRACE)
    r = w.rec()
    assert r.state == JobState.cancelled and r.end_reason == "cancelled by user"


def test_a_wrapper_record_of_an_oom_kill_says_out_of_memory(w: World) -> None:
    """F12 item 3: where only the entrypoint was killed (cgroup v1, or no memory.oom.group) the
    wrapper writes its record with ``oom_killed: true`` -- from the cgroup's own counter -- and
    the controller says "out of memory", not "exit code 137"."""
    submit(w.store)
    name = w.start_running()
    ended = OPEN + timedelta(minutes=30)
    record_segment(w.store, JID, 1, "finished", started=OPEN, ended=ended, exit_code=137,
                   extra={"oom_killed": True})
    w.kube.set_phase(name, "failed")
    s = w.tick(ended + timedelta(seconds=30))
    r = w.rec()
    assert r.state == JobState.failed and s.finished == [JID] and r.exit_code == 137
    assert r.end_reason is not None and r.end_reason.startswith(
        "out of memory: segment 1 was OOM-killed at its 16Gi memory limit")


def test_a_wrapper_record_without_the_oom_claim_keeps_its_exit_code(w: World) -> None:
    submit(w.store)
    name = w.start_running()
    ended = OPEN + timedelta(minutes=30)
    record_segment(w.store, JID, 1, "finished", started=OPEN, ended=ended, exit_code=137)
    w.kube.set_phase(name, "failed")
    w.tick(ended + timedelta(seconds=30))
    assert w.rec().end_reason == "exit code 137"


def test_real_pods_for_reads_the_run_containers_terminated_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    term = SimpleNamespace(reason="OOMKilled", exit_code=137)
    pods = [
        SimpleNamespace(metadata=SimpleNamespace(name="p-oom"), status=SimpleNamespace(
            phase="Failed", reason=None, container_statuses=[SimpleNamespace(
                name="run", state=SimpleNamespace(terminated=term, waiting=None, running=None),
                last_state=None)])),
        SimpleNamespace(metadata=SimpleNamespace(name="p-last"), status=SimpleNamespace(
            phase="Failed", reason=None, container_statuses=[SimpleNamespace(
                name="run", state=SimpleNamespace(terminated=None),
                last_state=SimpleNamespace(terminated=SimpleNamespace(reason="Error",
                                                                      exit_code=1)))])),
        SimpleNamespace(metadata=SimpleNamespace(name="p-deadline"), status=SimpleNamespace(
            phase="Failed", reason="DeadlineExceeded", container_statuses=None)),
        SimpleNamespace(metadata=SimpleNamespace(name="p-run"), status=SimpleNamespace(
            phase="Running", reason=None, container_statuses=[SimpleNamespace(
                name="run", state=SimpleNamespace(terminated=None), last_state=None)])),
    ]
    _stub_kubernetes(monkeypatch, {"list_namespaced_pod": SimpleNamespace(items=pods)})
    got = kube_mod._RealKubeOps(object(), "ns1").pods_for("lab-p-x-s1")
    assert got == [KPod("p-oom", "failed", "OOMKilled", 137), KPod("p-last", "failed", "Error", 1),
                   KPod("p-deadline", "failed", "DeadlineExceeded", None),
                   KPod("p-run", "running", None, None)]


def test_a_completed_pod_with_no_record_leaves_the_exit_code_unset(w: World) -> None:
    """A pod reading ``Completed`` (exit 0) with no segment record is a failed job; an exit
    code 0 on it would contradict that, so none is recorded."""
    submit(w.store)
    name = w.start_running()
    w.kube.set_phase(name, "succeeded")
    w.kube.terminate(name, "Completed", 0)
    w.kube.set_phase(name, "succeeded")
    w.tick(OPEN + timedelta(hours=1))
    w.tick(OPEN + timedelta(hours=1) + GRACE)
    r = w.rec()
    assert r.state == JobState.failed and r.exit_code is None
    assert r.end_reason is not None and "no segment record" in r.end_reason


# ------------------------------------------------------------------------------ F15: expiry of a segment that never ran


def submit_expiring(store: VolumeStore, expires_at: datetime, jid: str = JID) -> None:
    store.put_bundle(jid, b"code bundle")
    store.put_spec(make_spec(jid).model_copy(update={"expires_at": expires_at}))


@pytest.mark.parametrize("how", ["quota", "unschedulable", "image"])
def test_an_expired_job_whose_segment_never_ran_is_stopped_and_failed(w: World, how: str) -> None:
    """F15 (live): `--expires 6m`, the segment Job created, its pod refused by the quota for 12+
    minutes -- the job stayed `running` past its expiry (waiting_reason "exceeded quota ..."),
    holding its cap slot until the Job's deadline. Past the expiry a segment no pod of which
    ever ran (none, or all still Pending) is stopped and the job failed; and since no wrapper
    ever ran, no GPU time is booked for the wait."""
    expires = OPEN + timedelta(minutes=6)
    submit_expiring(w.store, expires)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    if how == "quota":
        w.kube.fail_pod_create(name, GPU_QUOTA, OPEN + timedelta(seconds=5))
    elif how == "unschedulable":
        w.kube.unschedulable(name, NO_GPU)
    else:  # scheduled, holding its GPUs, but its image will not pull
        w.kube.stuck(name, "ImagePullBackOff", 'Back-off pulling image "x"')
    w.tick(expires - timedelta(seconds=30))
    r = w.rec()
    assert r.state == JobState.running and r.waiting_reason is not None  # not expired yet
    assert w.kube.deleted == []
    s = w.tick(expires)
    r = w.rec()
    assert r.state == JobState.failed and r.end_reason == "expired before finishing"
    assert s.finished == [JID] and w.kube.deleted == [name] and r.waiting_reason is None
    assert r.gpu_seconds == 0.0 and r.run_seconds == 0.0
    # Released as any stop is: its record is waited for (none comes), then the GPUs confirmed.
    w.tick(expires + GRACE + timedelta(seconds=30))
    r = w.rec()
    assert r.active_job is None and releases(w.store) == [(1, "confirmed")]
    assert r.state == JobState.failed and r.end_reason == "expired before finishing"
    assert r.gpu_seconds == 0.0


def test_an_expired_job_whose_segment_ran_finishes_its_slice(w: World) -> None:
    """A segment that has run keeps today's rule past the expiry -- it may be saving, or
    finishing, the job's work: it ends with its slice and the expiry applies then. Also when its
    Job reads without a ready pod again (a node gone NotReady): a pod of it left Pending."""
    expires = OPEN + timedelta(minutes=6)
    submit_expiring(w.store, expires)
    name = w.start_running()
    w.tick(OPEN + timedelta(hours=1))
    assert w.rec().state == JobState.running and w.kube.deleted == []
    w.kube.jobs[name].phase = "pending"
    w.tick(OPEN + timedelta(hours=2))
    assert w.rec().state == JobState.running and w.kube.deleted == []
    w.end_segment(JID, 1, "paused", at=STOP_AT, started=OPEN, saved=True)
    r = w.rec()
    assert r.state == JobState.failed and r.end_reason == "expired before finishing"
    assert r.gpu_seconds > 0  # it did hold its GPU, from its wrapper's start


def test_a_cancelled_expired_job_is_not_asked_whether_its_segment_ran(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """decide() cancels a cancelled job whatever ``segment_started`` says, so the F15 check
    spends no pod listing on one: the only listings of the tick come after its stop (the
    release check's)."""
    expires = OPEN + timedelta(minutes=6)
    submit_expiring(w.store, expires)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.unschedulable(name, NO_GPU)  # its Job reads pending: an F15 candidate
    w.kube.configmaps["lab-cancel"] = {JID: ""}
    listed: list[bool] = []  # per listing: had the stop (the delete) happened yet?
    real = w.kube.pods_for

    def pods_for(job_name: str) -> list[KPod]:
        listed.append(name in w.kube.deleted)
        return real(job_name)

    monkeypatch.setattr(w.kube, "pods_for", pods_for)
    w.tick(expires + timedelta(minutes=1))
    r = w.rec()
    assert r.state == JobState.cancelled and w.kube.deleted == [name]
    assert all(listed), "a pod listing before the cancel's stop: the F15 check ran"


def test_an_unreadable_pod_list_keeps_todays_rule_past_the_expiry(w: World) -> None:
    """Whether a segment ever ran is only concluded from what the cluster says: a pod listing
    that fails is "may have run" (reported), and the next tick that can read it decides."""
    expires = OPEN + timedelta(minutes=6)
    submit_expiring(w.store, expires)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.pods_errors[name] = KubeError(None, "timed out")
    s = w.tick(expires + timedelta(minutes=1))
    assert w.rec().state == JobState.running and w.kube.deleted == []
    assert any(f"could not check whether {name} ever ran" in e for e in s.errors), s.errors
    del w.kube.pods_errors[name]
    w.tick(expires + timedelta(minutes=2))
    r = w.rec()
    assert r.state == JobState.failed and r.end_reason == "expired before finishing"
    assert w.kube.deleted == [name]


# ------------------------------------------------------------------------------ C8: never schedulable

AFFINITY = ("0/12 nodes are available: 4 node(s) didn't match Pod's node affinity/selector, 8 "
            "node(s) had untolerated taint {node-role.kubernetes.io/infra: }. preemption: 0/12 "
            "nodes are available: 12 Preemption is not helpful for scheduling.")
ONLY_AFFINITY = ("0/12 nodes are available: 12 node(s) didn't match Pod's node affinity/selector."
                 " preemption: 0/12 nodes are available: 12 Preemption is not helpful for "
                 "scheduling.")
GPU_TAINT = ("0/3 nodes are available: 3 node(s) had untolerated taint {dedicated: gpu}. "
             "preemption: 0/3 nodes are available: 3 Preemption is not helpful for scheduling.")
QUOTA_OVER_HARD = ('Error creating: pods "lab-myproj-x-s1-abcde" is forbidden: exceeded quota: '
                   'gpu-quota, requested: requests.nvidia.com/gpu=8, used: '
                   'requests.nvidia.com/gpu=0, limited: requests.nvidia.com/gpu=4')
LIMIT_RANGE = ('Error creating: pods "lab-myproj-x-s1-abcde" is forbidden: [maximum cpu usage '
               'per Container is 4, but limit is 8, maximum memory usage per Container is 16Gi, '
               'but limit is 32Gi]')
# The Priority / RuntimeClass admission plugins' words for a name that exists nowhere (m-2).
NO_PRIORITY_CLASS = ('Error creating: pods "lab-myproj-x-s1-abcde" is forbidden: no PriorityClass '
                     'with name research-lo was found')
NO_RUNTIME_CLASS = ('Error creating: pods "lab-myproj-x-s1-abcde" is forbidden: pod rejected: '
                    'RuntimeClass "nvidia-x" not found')


@pytest.mark.parametrize("message, kinds", [
    (ONLY_AFFINITY, ["selector"]),
    (AFFINITY, ["selector", "taint"]),
    (GPU_TAINT, ["taint"]),
    # the pre-1.25 wordings
    ("0/3 nodes are available: 3 node(s) didn't match node selector.", ["selector"]),
    ("0/3 nodes are available: 1 node(s) had taint {gpu: true}, that the pod didn't tolerate, 2 "
     "node(s) didn't match Pod's node affinity.", ["selector", "taint"]),
    # capacity -- the job waits (R36)
    (NO_GPU, None),
    ("0/5 nodes are available: 2 Insufficient cpu, 3 node(s) didn't match Pod's node "
     "affinity/selector.", None),
    ("0/5 nodes are available: 1 Too many pods, 4 node(s) didn't match Pod's node "
     "affinity/selector.", None),
    # a passing condition on a node that could take it: not ready, cordoned, draining
    ("0/5 nodes are available: 1 node(s) had untolerated taint {node.kubernetes.io/not-ready: }, "
     "4 node(s) didn't match Pod's node affinity/selector.", None),
    ("0/5 nodes are available: 1 node(s) had untolerated taint "
     "{node.kubernetes.io/unschedulable: }, 4 node(s) didn't match Pod's node affinity/selector.",
     None),
    ("0/5 nodes are available: 1 node(s) were unschedulable, 4 node(s) didn't match Pod's node "
     "affinity/selector.", None),
    ("0/5 nodes are available: 1 node(s) had untolerated taint {ToBeDeletedByClusterAutoscaler: "
     "1700000000}, 4 node(s) didn't match Pod's node affinity/selector.", None),
    # anything else, or no nodes at all (a pool scaled to zero): not ours to call
    ("0/5 nodes are available: 5 node(s) had volume node affinity conflict.", None),
    ("0/0 nodes are available: .", None),
    ("no nodes available to schedule pods", None),
    ("pod has unbound immediate PersistentVolumeClaims", None),
])
def test_a_scheduling_refusal_is_static_only_when_no_node_could_ever_take_the_pod(
    message: str, kinds: list[str] | None,
) -> None:
    """C8 (final2 I4): every node rejected only for its labels or an untolerated taint is a
    static fact; any node rejected for capacity, a passing condition, or a reason not known here
    keeps the job waiting."""
    from lab.openshift.kube import static_scheduling_refusal

    assert static_scheduling_refusal(message) == kinds
    assert static_scheduling_refusal('pods "lab-x-s1-abcde" ' + message) == kinds


@pytest.mark.parametrize("message, kind", [
    (QUOTA_OVER_HARD, "quota"),
    ('exceeded quota: q, requested: limits.memory=32Gi, used: limits.memory=0, limited: '
     'limits.memory=16Gi', "quota"),
    ('exceeded quota: q, requested: limits.cpu=500m, used: limits.cpu=7600m, limited: '
     'limits.cpu=8', None),  # only full now: it frees as other pods end (R36)
    (GPU_QUOTA, None),  # requested 2, used 3, limited 4: full now
    ('Error creating: pods "p" is forbidden: failed quota: storage: must specify '
     'limits.ephemeral-storage,requests.ephemeral-storage', "quota_must_specify"),
    (LIMIT_RANGE, "limitrange"),
    ('pods "p" is forbidden: minimum cpu usage per Container is 2, but request is 1', "limitrange"),
    ('pods "p" is forbidden: cpu max limit to request ratio per Container is 1, but provided '
     'ratio is 2.000000', "limitrange"),
    ('exceeded quota: q, requested: limits.cpu=lots, used: , limited: limits.cpu=8', None),
    (NO_PRIORITY_CLASS, "priority_class"),
    (NO_RUNTIME_CLASS, "runtime_class"),
    ("Error creating: pods is forbidden: unable to validate against any security context "
     "constraint", None),
])
def test_an_admission_refusal_is_static_only_when_policy_can_never_admit_the_pod(
    message: str, kind: str | None,
) -> None:
    from lab.openshift.kube import static_admission_refusal

    assert static_admission_refusal(message) == kind
    assert PodIssue("FailedCreate", message).definitive is (kind is not None)


def test_a_pod_no_scheduler_has_looked_at_names_its_scheduler() -> None:
    """m-2: a ``schedulerName`` nothing serves leaves the pod Pending with no ``PodScheduled``
    condition at all -- it had no ``waiting_reason``. It says so now, never definitive (whether
    that scheduler exists cannot be seen; one being restarted comes back)."""
    from lab.openshift.kube import pending_pod_issue

    def pod(scheduler: str | None, conditions: list[Any]) -> Any:
        return SimpleNamespace(spec=SimpleNamespace(scheduler_name=scheduler), status=SimpleNamespace(
            phase="Pending", conditions=conditions, container_statuses=None,
            init_container_statuses=None))

    issue = pending_pod_issue(pod("volcano", []))
    assert issue is not None and issue.reason == "NotPickedUp" and not issue.definitive
    assert waiting_text(issue) == ("no scheduler has picked the pod up yet: is schedulerName "
                                   "'volcano' served on this cluster? (LAB_OCP_POD_OVERRIDES)")
    assert pending_pod_issue(pod("default-scheduler", [])) is None
    assert pending_pod_issue(pod(None, [])) is None
    scheduled = SimpleNamespace(type="PodScheduled", status="True")
    assert pending_pod_issue(pod("volcano", [scheduled])) is None  # placed: ContainerCreating


def test_a_scale_up_under_way_or_unknown_is_never_definitive() -> None:
    assert PodIssue("Unschedulable", ONLY_AFFINITY).definitive
    assert not PodIssue("Unschedulable", ONLY_AFFINITY, scale_up=True).definitive
    assert not PodIssue("Unschedulable", ONLY_AFFINITY, scale_up=None).definitive
    assert waiting_text(PodIssue("Unschedulable", NO_GPU, scale_up=True)) == (
        NO_GPU + " (the cluster autoscaler is adding a node)")
    assert PodIssue("Unschedulable", ONLY_AFFINITY).node_fit
    assert PodIssue("Unschedulable", GPU_TAINT).node_fit
    assert not PodIssue("FailedCreate", QUOTA_OVER_HARD).node_fit
    assert not PodIssue("FailedCreate", LIMIT_RANGE).node_fit
    assert not PodIssue("Unschedulable", NO_GPU).node_fit


def test_recent_scale_up_reads_the_namespaces_events_with_a_clock() -> None:
    """I-1: a ``TriggeredScaleUp`` on *any* pod of the namespace in the last 15 min counts (a pod
    that fits a node already being added gets none of its own); an older one does not. An
    Event with no time, or one ahead of our clock, counts -- that only keeps a job waiting."""
    from lab.openshift.kube import recent_scale_up

    now = OPEN

    def ev(reason: str, ago: timedelta | None) -> SimpleNamespace:
        return SimpleNamespace(reason=reason, last_timestamp=None if ago is None else now - ago,
                               event_time=None, first_timestamp=None, metadata=None)

    assert recent_scale_up([ev("TriggeredScaleUp", timedelta(minutes=14))], now)
    assert recent_scale_up([ev("TriggeredScaleUp", timedelta(minutes=15))], now)
    assert not recent_scale_up([ev("TriggeredScaleUp", timedelta(minutes=16))], now)
    assert not recent_scale_up([ev("NotTriggerScaleUp", timedelta(minutes=1))], now)
    assert recent_scale_up([ev("TriggeredScaleUp", None)], now)  # no time: counts
    assert recent_scale_up([ev("TriggeredScaleUp", -timedelta(minutes=2))], now)  # skew
    assert not recent_scale_up([], now) and not recent_scale_up(None, now)


def test_real_pod_issue_asks_the_namespaces_events_about_a_scale_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A static refusal on a cluster that autoscales a GPU pool from zero is not the last word:
    a recent ``TriggeredScaleUp`` anywhere in the namespace says a node may be coming (I-1:
    not only on this pod -- one riding another's scale-up gets none). Only a static refusal
    costs that one extra read; an unreadable answer is unknown (never definitive); a list too
    long to read whole is itself evidence."""
    pending = SimpleNamespace(
        metadata=SimpleNamespace(name="lab-p-x-s1-abcde"),
        status=SimpleNamespace(phase="Pending", conditions=[SimpleNamespace(
            type="PodScheduled", status="False", message=ONLY_AFFINITY, reason="Unschedulable")]))
    replies: dict[str, Any] = {
        "list_namespaced_pod": SimpleNamespace(items=[pending]),
        "list_namespaced_event": SimpleNamespace(items=[]),
    }
    calls = _stub_kubernetes(monkeypatch, replies)
    ops = kube_mod._RealKubeOps(object(), "ns1")
    issue = ops.pod_issue("lab-p-x-s1")
    assert issue == PodIssue("Unschedulable", ONLY_AFFINITY) and issue.definitive
    assert calls[1] == ("list_namespaced_event", ("ns1",), {
        "field_selector": "reason=TriggeredScaleUp", "limit": kube_mod.SCALE_UP_EVENTS_LIMIT,
        "_request_timeout": kube_mod.API_TIMEOUT})
    just_now = datetime.now(UTC) - timedelta(minutes=3)
    replies["list_namespaced_event"] = SimpleNamespace(items=[SimpleNamespace(
        reason="TriggeredScaleUp", last_timestamp=just_now, involved_object=SimpleNamespace(
            name="someone-elses-pod"))])
    issue = ops.pod_issue("lab-p-x-s1")
    assert issue is not None and issue.scale_up is True and not issue.definitive
    replies["list_namespaced_event"] = SimpleNamespace(items=[SimpleNamespace(
        reason="TriggeredScaleUp", last_timestamp=just_now - timedelta(hours=1))])
    issue = ops.pod_issue("lab-p-x-s1")
    assert issue is not None and issue.scale_up is False and issue.definitive  # stale
    replies["list_namespaced_event"] = SimpleNamespace(
        items=[], metadata=SimpleNamespace(_continue="more"))
    issue = ops.pod_issue("lab-p-x-s1")
    assert issue is not None and issue.scale_up is True  # truncated: errs towards waiting
    replies["list_namespaced_event"] = _ApiError(403, "Forbidden")
    issue = ops.pod_issue("lab-p-x-s1")
    assert issue is not None and issue.scale_up is None and not issue.definitive
    calls.clear()
    replies["list_namespaced_pod"] = SimpleNamespace(items=[SimpleNamespace(
        metadata=pending.metadata, status=SimpleNamespace(phase="Pending", conditions=[
            SimpleNamespace(type="PodScheduled", status="False", message=NO_GPU,
                            reason="Unschedulable")]))])
    assert ops.pod_issue("lab-p-x-s1") == PodIssue("Unschedulable", NO_GPU)
    assert [c[0] for c in calls] == ["list_namespaced_pod"]  # capacity: no extra read


NODE_FIT_TICKS = 30  # 15 min of 30 s ticks after the first sighting


def _no_node_fails_after_fifteen_minutes(w: World, hint: str, message: str) -> datetime:
    """I-1: a refusal only for the nodes' labels or taints is held 15 min of consecutive ticks
    (not four), saying meanwhile how long until the lab gives up; then it fails. Returns the
    failing tick's time."""
    for n in range(1, NODE_FIT_TICKS + 1):
        s = w.tick(OPEN + timedelta(seconds=30 * n))
        r = w.rec()
        assert r.state == JobState.running and s.stopped == [], n
        left = 15 - (n - 1) // 2  # minutes, rounded up
        assert r.waiting_reason == (
            f"no node can take it now; the lab gives up in {left} min unless one arrives -- "
            f"{hint}: {message}")[:300], n
        assert r.definitive_sightings == n and r.definitive_since == OPEN + timedelta(seconds=30)
    at = OPEN + timedelta(seconds=30 * (NODE_FIT_TICKS + 1))
    s = w.tick(at)
    r = w.rec()
    assert r.state == JobState.failed and s.finished == [JID] and s.stopped == [JID]
    assert r.end_reason == (f"can never start as specified (no node took it for 15 min) -- "
                            f"{hint}: {message}")[:300]
    assert r.waiting_reason is None and r.definitive_since is None
    assert releases(w.store) == [(1, "confirmed")]
    return at


SELECTOR_HINT = ("no node has the labels it needs (the GPU product label? `oc get nodes -L "
                 "nvidia.com/gpu.product`; LAB_OCP_POD_OVERRIDES)")
TAINT_HINT = ("every node it may use has a taint it does not tolerate (a toleration via "
              "LAB_OCP_POD_OVERRIDES)")


def test_a_pod_no_node_will_ever_take_fails_its_job_and_frees_the_cap(w: World) -> None:
    """C8 (final2 I4): a GPU product label no node carries (``-SHARED``, MIG, NVL) left the
    segment Pending every window -- holding its model's cap and, oldest, the head of that model's
    queue -- until ``--expires`` (7 d). On four consecutive ticks it now fails, in the
    scheduler's words with a hint, and a newer job of the same model starts."""
    w.kube.configmaps["lab-schedule"] = sched_cm(caps="H100=1")
    submit(w.store)
    submit(w.store, JID2, minutes=5)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    assert w.rec(JID2).paused_reason == "gpu_cap"  # the head of the line holds the only GPU
    w.kube.unschedulable(name, ONLY_AFFINITY)
    at = _no_node_fails_after_fifteen_minutes(w, SELECTOR_HINT, ONLY_AFFINITY)
    w.tick(at + GRACE)  # its record (none will come) is waited for
    w.tick(at + GRACE + timedelta(seconds=30))
    assert w.rec(JID2).state == JobState.running and w.rec(JID2).active_job == seg_name(JID2, 1)


def test_an_untolerated_taint_says_so(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    w.kube.unschedulable(seg_name(JID, 1), GPU_TAINT)
    _no_node_fails_after_fifteen_minutes(w, TAINT_HINT, GPU_TAINT)


def test_a_node_that_arrives_inside_fifteen_minutes_is_waited_for(w: World) -> None:
    """I-1, the scenario: a pool scaled to zero is growing for *another* pod's scale-up; this
    pod rides it with no Event of its own. Fourteen minutes of "no node matches" is not a
    failure; the node joins (NotReady first: a passing condition, which restarts the clock),
    the GPU operator labels it, and the job runs."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.unschedulable(name, ONLY_AFFINITY)
    for n in range(1, 29):  # 13.5 min since the first sighting
        w.tick(OPEN + timedelta(seconds=30 * n))
    r = w.rec()
    assert r.state == JobState.running and r.waiting_reason is not None
    assert r.waiting_reason.startswith("no node can take it now; the lab gives up in 2 min")
    joining = ("0/13 nodes are available: 1 node(s) had untolerated taint "
               "{node.kubernetes.io/not-ready: }, 12 node(s) didn't match Pod's node "
               "affinity/selector.")
    w.kube.unschedulable(name, joining)
    w.tick(OPEN + timedelta(seconds=30 * 29))
    r = w.rec()
    assert r.state == JobState.running and r.definitive_sightings == 0
    assert r.definitive_since is None and r.waiting_reason == joining
    w.kube.unschedulable(name, ONLY_AFFINITY)  # Ready, but not yet labelled: the clock restarts
    for n in range(30, 50):  # another 10 min
        w.tick(OPEN + timedelta(seconds=30 * n))
        assert w.rec().state == JobState.running, n
    assert w.rec().definitive_since == OPEN + timedelta(seconds=30 * 30)
    w.kube.unschedulable_pods.clear()  # labelled: scheduled
    w.kube.set_phase(name, "running")
    w.tick(OPEN + timedelta(seconds=30 * 50))
    r = w.rec()
    assert r.state == JobState.running and r.waiting_reason is None and w.kube.deleted == []


def test_a_namespace_scale_up_resets_the_clock(w: World) -> None:
    """Scale-up evidence in the namespace (``PodIssue.scale_up``) on any tick makes the refusal
    not static: the count and the 15 min start again from the next sighting."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.unschedulable(name, ONLY_AFFINITY)
    for n in range(1, 25):
        w.tick(OPEN + timedelta(seconds=30 * n))
    pod = w.kube.pods[name][0].name
    w.kube.scaling_up.add(pod)
    w.tick(OPEN + timedelta(seconds=30 * 25))
    r = w.rec()
    assert r.definitive_sightings == 0 and r.definitive_since is None
    assert r.waiting_reason == ONLY_AFFINITY + " (the cluster autoscaler is adding a node)"
    w.kube.scaling_up.discard(pod)
    for n in range(26, 26 + NODE_FIT_TICKS):  # a full 15 min again, never failed
        w.tick(OPEN + timedelta(seconds=30 * n))
        assert w.rec().state == JobState.running, n
    w.tick(OPEN + timedelta(seconds=30 * (26 + NODE_FIT_TICKS)))
    assert w.rec().state == JobState.failed


def test_an_unreadable_event_list_never_counts_toward_failing(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.unschedulable(name, ONLY_AFFINITY)
    w.kube.scale_up_unknown = True
    for n in range(1, 3 * NODE_FIT_TICKS):
        w.tick(OPEN + timedelta(seconds=30 * n))
        r = w.rec()
        assert r.state == JobState.running and r.definitive_sightings == 0, n
        assert r.waiting_reason == ONLY_AFFINITY


def test_node_fit_patience_starts_over_after_a_restart(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    w.kube.unschedulable(seg_name(JID, 1), ONLY_AFFINITY)
    for n in range(1, 25):
        w.tick(OPEN + timedelta(seconds=30 * n))
    c2 = Controller(w.store, w.kube, SETTINGS, release_wait_s=0, release_poll_s=0)
    c2.tick(OPEN + timedelta(seconds=30 * 25))
    r = w.rec()
    assert r.definitive_sightings == 1 and r.definitive_since == OPEN + timedelta(seconds=750)
    assert r.waiting_reason is not None and "gives up in 15 min" in r.waiting_reason


def test_admission_refusals_keep_the_four_tick_rule_beside_a_node_fit_one(w: World) -> None:
    """Quota hard limits and LimitRanges cannot change by themselves: four ticks, as before."""
    submit(w.store)
    w.tick(OPEN)
    w.kube.fail_pod_create(seg_name(JID, 1), QUOTA_OVER_HARD, OPEN)
    for n in (1, 2, 3):
        w.tick(OPEN + timedelta(seconds=30 * n))
    w.tick(OPEN + timedelta(seconds=120))
    assert w.rec().state == JobState.failed


@pytest.mark.parametrize("message, hint", [
    (QUOTA_OVER_HARD, "a request is over a quota's hard limit"),
    (LIMIT_RANGE, "a LimitRange forbids its size"),
    (NO_PRIORITY_CLASS, "its priorityClassName names no PriorityClass (`oc get priorityclass`; "
                        "fix LAB_OCP_POD_OVERRIDES"),
    (NO_RUNTIME_CLASS, "its runtimeClassName names no RuntimeClass (`oc get runtimeclass`; fix "
                       "LAB_OCP_POD_OVERRIDES"),
])
def test_an_admission_that_will_never_admit_the_pod_fails_its_job(
    w: World, message: str, hint: str,
) -> None:
    submit(w.store)
    w.tick(OPEN)
    w.kube.fail_pod_create(seg_name(JID, 1), message, OPEN)
    w.tick(OPEN + timedelta(seconds=30))
    r = w.rec()
    assert r.waiting_reason is not None and r.waiting_reason.startswith(
        f"can never start as specified -- {hint}")
    for n in (2, 3):
        w.tick(OPEN + timedelta(seconds=30 * n))
    s = w.tick(OPEN + timedelta(seconds=120))
    r = w.rec()
    assert r.state == JobState.failed and s.finished == [JID]
    assert r.end_reason is not None and hint in r.end_reason


@pytest.mark.parametrize("issue", [
    ("unschedulable", NO_GPU),
    ("unschedulable", "0/5 nodes are available: 1 node(s) had untolerated taint "
                      "{node.kubernetes.io/not-ready: }, 4 node(s) didn't match Pod's node "
                      "affinity/selector."),
    ("fail_pod_create", GPU_QUOTA),
])
def test_capacity_and_a_quota_full_now_keep_waiting(w: World, issue: tuple[str, str]) -> None:
    """R36: Insufficient resources, a node under a passing condition, a quota that is full only
    now -- the job waits, shown, never counted, for as long as it takes."""
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    how, message = issue
    if how == "unschedulable":
        w.kube.unschedulable(name, message)
    else:
        w.kube.fail_pod_create(name, message, OPEN)
    for n in range(1, 12):
        w.tick(OPEN + timedelta(seconds=30 * n))
        r = w.rec()
        assert r.state == JobState.running and r.definitive_sightings == 0, n
        assert r.waiting_reason and not r.waiting_reason.startswith("can never")


def test_a_scale_up_keeps_the_job_waiting(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.unschedulable(name, ONLY_AFFINITY)
    w.kube.scaling_up.update(p.name for p in w.kube.pods[name])
    for n in range(1, 8):
        w.tick(OPEN + timedelta(seconds=30 * n))
        r = w.rec()
        assert r.state == JobState.running and r.definitive_sightings == 0
        assert r.waiting_reason == ONLY_AFFINITY + " (the cluster autoscaler is adding a node)"


def test_a_job_create_over_a_quotas_hard_limit_fails_on_the_fourth_tick(w: World) -> None:
    """The Job create itself refused by a quota whose hard limit is below the request (a
    ``count/jobs.batch`` of 0): no Job could ever be created. A quota only full now retries
    (``test_a_passing_create_refusal_keeps_retrying_with_a_reason``)."""
    submit(w.store)
    w.kube.create_errors[JID] = KubeError(
        403, 'jobs.batch "x" is forbidden: exceeded quota: jobs, requested: count/jobs.batch=1, '
             'used: count/jobs.batch=0, limited: count/jobs.batch=0', reason="Forbidden")
    shown = ("cannot create the segment Job: 403 Forbidden: a request is over a quota's hard "
             "limit (lower --cpus/--memory/--accelerators, or ask for more quota): exceeded quota "
             "jobs: count/jobs.batch requested 1, used 0/0")
    for n in range(3):
        w.tick(OPEN + timedelta(seconds=30 * n))
        assert w.rec().waiting_reason == shown and w.rec().definitive_sightings == n + 1
    w.tick(OPEN + timedelta(seconds=90))
    assert w.rec().state == JobState.failed and w.rec().end_reason == shown


# ------------------------------------------------------------------------------ C10: pod overrides


def test_the_controller_applies_its_pod_overrides_to_every_segment(tmp_path: Path) -> None:
    ov = json.dumps({"labels": {"kueue.x-k8s.io/queue-name": "q"},
                     "nodeSelector": {"pool": "gpu"}})
    w = make_world(tmp_path, settings=SETTINGS.model_copy(update={"pod_overrides": ov}))
    submit(w.store)
    w.tick(OPEN)
    [job] = w.kube.created
    assert job["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] == "q"
    assert job["spec"]["template"]["spec"]["nodeSelector"] == {"pool": "gpu"}


def test_a_pod_override_setup_would_refuse_is_logged_and_none_used(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """A hand-edited Deployment: never a crash loop over it (like the checkpoint TTL)."""
    w = make_world(tmp_path, settings=SETTINGS.model_copy(
        update={"pod_overrides": '{"activeDeadlineSeconds": 1}'}))
    assert w.c.pod_overrides == {}
    assert "using no pod overrides" in capsys.readouterr().out  # the controller logs JSON lines
    submit(w.store)
    w.tick(OPEN)
    [job] = w.kube.created
    assert job == segment_job(make_spec(), 1, job["spec"]["activeDeadlineSeconds"], CLOSE, None,
                              SETTINGS.model_copy(update={"grace_s": 600}))


# ------------------------------------------------------------------------------ C9: Kueue


def test_a_job_suspended_by_admission_says_so_and_keeps_waiting(tmp_path: Path) -> None:
    """C9: with Kueue managing the namespace, a segment Job is created ``suspend: true`` and has
    no pod -- it read plain ``running``. Its ``waiting_reason`` says why now; it keeps waiting
    (holding its place under the cap like any waiting segment, never failed for it), and once
    admitted it runs."""
    w = make_world(tmp_path, FakeKube(configmaps={"lab-schedule": sched_cm(caps="H100=1"),
                                                  "lab-cancel": {}}))
    submit(w.store)
    submit(w.store, JID2, minutes=5)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.suspend(name)
    for n in range(1, 10):
        w.tick(OPEN + timedelta(seconds=30 * n))
        r = w.rec()
        assert r.state == JobState.running and r.active_job == name, n
        assert r.waiting_reason == ("the Job is suspended by the cluster's admission (Kueue?): "
                                    "set a queue label via LAB_OCP_POD_OVERRIDES")
        assert r.definitive_sightings == 0
        assert w.rec(JID2).paused_reason == "gpu_cap"  # it counts like any waiting segment
    assert w.kube.deleted == [] and w.kube.pod_issue_calls == []  # no pod to ask about
    w.kube.suspend(name, False)  # admitted
    w.kube.set_phase(name, "running")
    w.tick(OPEN + timedelta(minutes=6))
    assert w.rec().waiting_reason is None and w.rec().state == JobState.running


def test_a_suspended_job_with_a_queue_label_waits_for_its_queue(tmp_path: Path) -> None:
    ov = json.dumps({"labels": {"kueue.x-k8s.io/queue-name": "gpu-queue"}})
    w = make_world(tmp_path, settings=SETTINGS.model_copy(update={"pod_overrides": ov}))
    submit(w.store)
    w.tick(OPEN)
    w.kube.suspend(seg_name(JID, 1))
    w.tick(OPEN + timedelta(seconds=30))
    assert w.rec().waiting_reason == ("the Job is suspended by the cluster's admission (Kueue?): "
                                      "waiting for its queue 'gpu-queue' to admit it")


def test_kjob_from_reads_a_suspended_job() -> None:
    def job(suspend: Any, conditions: list[Any] | None = None) -> SimpleNamespace:
        return SimpleNamespace(
            metadata=SimpleNamespace(name="lab-p-x-s1", uid="u1", labels={
                "lab-job-id": JID, "lab-segment": "1"}),
            spec=SimpleNamespace(suspend=suspend),
            status=SimpleNamespace(conditions=conditions, ready=0))

    assert kjob_from(job(True)).suspended is True  # type: ignore[union-attr]
    assert kjob_from(job(None)).suspended is False  # type: ignore[union-attr]
    assert kjob_from(job(False)).suspended is False  # type: ignore[union-attr]
    cond = SimpleNamespace(type="Suspended", status="True", reason="JobSuspended")
    assert kjob_from(job(None, [cond])).suspended is True  # type: ignore[union-attr]
    assert kjob_from(job(True)).phase == "pending"  # type: ignore[union-attr]


# ------------------------------------------------------------------------------ M5, M6


def test_an_adopted_segment_keeps_the_close_and_deadline_it_was_created_with(w: World) -> None:
    """final2 M5: adoption (a create whose reply was lost) left the segment without a close or a
    deadline -- no ``segments_past_new_close``, no deadline evidence, an uncapped release
    allowance. They come from the adopted Job itself now."""
    submit(w.store)
    real_write = w.store.write_record

    def killed_after_create(rec: Any) -> None:
        if rec.active_job:
            raise OSError("controller killed")
        real_write(rec)

    w.store.write_record = killed_after_create  # type: ignore[method-assign]
    w.tick(OPEN)
    [created] = w.kube.created
    name = seg_name(JID, 1)
    w.kube.jobs[name].created_at = OPEN
    w.store.write_record = real_write  # type: ignore[method-assign]
    w.tick(OPEN + timedelta(seconds=30))
    r = w.rec()
    assert r.active_job == name
    assert r.active_close_at == CLOSE
    assert r.active_deadline_at == OPEN + timedelta(seconds=created["spec"]["activeDeadlineSeconds"])
    assert r.active_deadline_at == STOP_AT  # close - grace, as at a normal start


def test_kjob_from_reads_what_the_job_was_created_with() -> None:
    job = SimpleNamespace(
        metadata=SimpleNamespace(name="lab-p-x-s1", uid="u1", creation_timestamp=OPEN,
                                 labels={"lab-job-id": JID, "lab-segment": "1"}),
        spec=SimpleNamespace(suspend=None, active_deadline_seconds=3600, template=SimpleNamespace(
            spec=SimpleNamespace(containers=[SimpleNamespace(name="run", env=[
                SimpleNamespace(name="LAB_JOB_ID", value=JID),
                SimpleNamespace(name="LAB_WINDOW_CLOSE_AT", value=CLOSE.isoformat())])]))),
        status=SimpleNamespace(conditions=None, ready=0))
    k = kjob_from(job)
    assert k is not None and (k.created_at, k.deadline_s, k.close_at) == (OPEN, 3600, CLOSE)
    bare = SimpleNamespace(metadata=job.metadata, spec=None, status=job.status)
    k = kjob_from(bare)
    assert k is not None and (k.deadline_s, k.close_at) == (None, None)


def test_first_release_waits_share_one_budget_per_tick(tmp_path: Path) -> None:
    """final2 M6: every first release waited up to 10 s, one after another: at a close with N
    segments still saving, the last delete went out about N x 10 s late. The waits now share one
    budget per tick; past it every remaining delete is still issued in the same tick, without
    waiting, and its release -- unknown inside its grace -- is retried next tick."""
    clock = [0.0]
    slept: list[float] = []

    def sleep(sec: float) -> None:
        slept.append(sec)
        clock[0] += sec

    kube = FakeKube(configmaps={"lab-schedule": sched_cm(caps="H100=4"), "lab-cancel": {}})
    w = make_world(tmp_path, kube, release_wait_s=10.0, release_poll_s=5.0,
                   monotonic=lambda: clock[0], sleep=sleep)
    jids = [JID, JID2, JID3]
    for i, jid in enumerate(jids):
        submit(w.store, jid, minutes=i)
    w.tick(OPEN)
    for jid in jids:
        w.kube.set_phase(seg_name(jid, 1), "running")
        w.kube.linger(seg_name(jid, 1))  # each pod saves inside its grace
    s = w.tick(STOP_AT)
    assert sorted(s.stopped) == sorted(jids)
    assert sorted(w.kube.deleted) == sorted(seg_name(j, 1) for j in jids)  # all in this tick
    assert sum(slept) == pytest.approx(c := 20.0) and c == w.c.release_budget_s
    assert all(releases(w.store, j) == [] for j in jids)  # in progress, not a problem yet


def test_tick_stats_report_the_time_spent_in_the_bounded_budgets(tmp_path: Path) -> None:
    """S-5: workspace removal and first-release waits are bounded per tick; /healthz says how
    much of the last tick went to each, so a tick can be judged net of them."""
    clock = [0.0]

    def sleep(sec: float) -> None:
        clock[0] += sec

    kube = FakeKube(configmaps={"lab-schedule": sched_cm(caps="H100=4"), "lab-cancel": {}})
    w = make_world(tmp_path, kube, release_wait_s=10.0, release_poll_s=5.0,
                   monotonic=lambda: clock[0], sleep=sleep)
    assert w.c.tick_stats()["last_tick_workspace_s"] is None
    assert w.c.tick_stats()["last_tick_release_wait_s"] is None
    jids = [JID, JID2]
    for i, jid in enumerate(jids):
        submit(w.store, jid, minutes=i)
    w.tick(OPEN)
    assert w.c.tick_stats()["last_tick_release_wait_s"] == 0.0
    for jid in jids:
        w.kube.set_phase(seg_name(jid, 1), "running")
        w.kube.linger(seg_name(jid, 1))
    w.tick(STOP_AT)
    stats = w.c.tick_stats()
    assert stats["last_tick_release_wait_s"] == 20.0 and stats["last_tick_workspace_s"] == 0.0
    assert stats["last_tick_duration_s"] == 20.0


def test_release_wait_time_counts_only_the_waiting(tmp_path: Path) -> None:
    """``last_tick_release_wait_s`` is netted out of a tick as a bounded budget (at most 20 s a
    tick), so it counts only the sleeps spent waiting for released pods to go: the DELETE and
    each pod listing are the tick's own work, and a tick of many retries (each a DELETE and a
    listing, none waiting) must not hide them in the budget."""
    clock = [0.0]

    def sleep(sec: float) -> None:
        clock[0] += sec

    class SlowKube(FakeKube):
        def delete_job(self, name: str) -> None:
            clock[0] += 1.5
            super().delete_job(name)

        def pods_for(self, job_name: str) -> list[KPod]:
            clock[0] += 0.5
            return super().pods_for(job_name)

    kube = SlowKube(configmaps={"lab-schedule": sched_cm(caps="H100=4"), "lab-cancel": {}})
    w = make_world(tmp_path, kube, release_wait_s=10.0, release_poll_s=5.0,
                   monotonic=lambda: clock[0], sleep=sleep)
    submit(w.store)
    w.tick(OPEN)
    name = seg_name(JID, 1)
    w.kube.set_phase(name, "running")
    w.kube.linger(name)
    w.tick(STOP_AT)  # DELETE 1.5 s; poll 0.5, sleep 5, poll 0.5, sleep 4 (to the 10 s), poll 0.5
    assert w.c.tick_stats()["last_tick_release_wait_s"] == 9.0
    w.tick(STOP_AT + timedelta(seconds=30))  # a retry: a DELETE and a poll, no waiting
    assert w.c.tick_stats()["last_tick_release_wait_s"] == 0.0


def test_tick_stats_report_workspace_removal_time(tmp_path: Path) -> None:
    clock = [0.0]
    w = make_world(tmp_path, monotonic=lambda: clock[0])
    submit(w.store)
    w.start_running()
    make_workspace(w.store)
    real = w.store.remove_workspace

    def slow(job_id: str, **kw: Any) -> bool:
        clock[0] += 4.25
        return real(job_id, **kw)

    w.store.remove_workspace = slow  # type: ignore[method-assign]
    w.end_segment(JID, 1, "finished", at=OPEN + timedelta(hours=1), started=OPEN, exit_code=0)
    assert w.c.tick_stats()["last_tick_workspace_s"] == 4.25
    assert w.c.tick_stats()["last_tick_duration_s"] == 4.25
    w.tick(OPEN + timedelta(hours=2))  # nothing left to remove: reset at the tick's start
    assert w.c.tick_stats()["last_tick_workspace_s"] == 0.0


def test_controller_tracks_the_net_max_tick_across_ticks(tmp_path: Path) -> None:
    clock = [0.0]
    w = make_world(tmp_path, monotonic=lambda: clock[0])
    assert w.c.tick_stats()["max_tick_net_s"] == 0.0
    submit(w.store)
    w.start_running()
    make_workspace(w.store)
    real = w.store.remove_workspace

    def slow(job_id: str, **kw: Any) -> bool:
        clock[0] += 6.0  # all of the tick's 6 s is workspace removal
        return real(job_id, **kw)

    w.store.remove_workspace = slow  # type: ignore[method-assign]
    w.end_segment(JID, 1, "finished", at=OPEN + timedelta(hours=1), started=OPEN, exit_code=0)
    stats = w.c.tick_stats()
    assert stats["max_tick_duration_s"] == 6.0 and stats["max_tick_net_s"] == 0.0
    ticks = iter([100.0, 103.5])  # a later 3.5 s tick with no budget spent
    w.c.monotonic = lambda: next(ticks, 103.5)
    w.tick(OPEN + timedelta(hours=2))
    stats = w.c.tick_stats()
    assert stats["max_tick_net_s"] == 3.5 and stats["max_tick_duration_s"] == 6.0
    ticks2 = iter([200.0, 201.0])
    w.c.monotonic = lambda: next(ticks2, 201.0)
    w.tick(OPEN + timedelta(hours=3))
    assert w.c.tick_stats()["max_tick_net_s"] == 3.5  # a max never goes down


def test_slow_tick_line_carries_the_budget_times(capsys: pytest.CaptureFixture[str]) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    stop = threading.Event()
    clock = [0.0]

    class Ticks:
        last_tick_at = None

        def tick(self, now: datetime) -> TickSummary:
            clock[0] += 18.0
            stop.set()
            return TickSummary(duration_s=18.0)

        def tick_stats(self) -> dict[str, float | None]:
            return {"last_tick_workspace_s": 9.5, "last_tick_release_wait_s": 3.25}

    run_forever(Ticks(), server, interval_s=0.01, stop=stop,  # type: ignore[arg-type]
                monotonic=lambda: clock[0])
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    slow = next(x for x in lines if x["event"] == "slow_tick")
    assert slow["workspace_s"] == 9.5 and slow["release_wait_s"] == 3.25


# ------------------------------------------------------------------------------ m-5: CA bundle


def test_a_ca_bundle_configmap_gone_since_setup_is_said_not_hung_on(tmp_path: Path) -> None:
    """m-5: the CA volume is optional now, so a pod no longer waits in ContainerCreating -- with
    no waiting_reason -- holding its GPUs. The controller reads the ConfigMap each tick: a
    segment started without it says so, and /healthz carries its name until it is back."""
    w = make_world(tmp_path, settings=SETTINGS.model_copy(
        update={"ca_bundle_configmap": "trusted-ca"}))
    submit(w.store)
    s = w.tick(OPEN)
    shown = ("LAB_OCP_CA_BUNDLE_CONFIGMAP trusted-ca is missing (or has no ca-bundle.crt): pods "
             "start without the CA bundle, so TLS through an intercepting proxy fails -- "
             "re-create it (`oc create configmap trusted-ca` and label it "
             "config.openshift.io/inject-trusted-cabundle=true)")
    assert w.c.ca_bundle_missing == "trusted-ca" and shown in s.errors
    assert w.rec().state == JobState.running and w.rec().waiting_reason == shown
    s = w.tick(OPEN + timedelta(seconds=30))  # pending with no other reason: still said
    assert w.rec().waiting_reason == shown and shown not in s.errors  # logged once
    w.kube.configmaps["trusted-ca"] = {"ca-bundle.crt": "-----BEGIN CERTIFICATE-----"}
    w.tick(OPEN + timedelta(seconds=60))
    assert w.c.ca_bundle_missing is None and w.rec().waiting_reason is None
    w.kube.configmap_errors["trusted-ca"] = KubeError(None, "connection reset")
    w.kube.configmaps.pop("trusted-ca")
    w.tick(OPEN + timedelta(seconds=90))
    assert w.c.ca_bundle_missing is None  # unreadable: no news, the last answer stands


def test_no_ca_bundle_configured_reads_nothing(w: World) -> None:
    submit(w.store)
    w.tick(OPEN)
    assert w.c.ca_bundle_missing is None and w.rec().waiting_reason is None


def test_tick_reports_its_duration(tmp_path: Path) -> None:
    clock = iter([100.0, 102.5])  # began, then every later read
    w = make_world(tmp_path, monotonic=lambda: next(clock, 102.5))
    out = w.tick(OPEN)
    assert out.duration_s == 2.5
    assert w.c.last_tick_duration_s == 2.5
    assert w.c.max_tick_duration_s == 2.5


def test_failing_tick_still_records_its_duration(tmp_path: Path) -> None:
    clock = iter([10.0, 17.0])
    w = make_world(tmp_path, monotonic=lambda: next(clock, 17.0))

    def boom() -> int:
        raise RuntimeError("volume gone")  # not an OSError: tick does not catch it

    w.store.free_bytes = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        w.tick(OPEN)
    assert w.c.last_tick_duration_s == 7.0
    assert w.c.max_tick_duration_s == 7.0


def test_tick_stats_contract(tmp_path: Path) -> None:
    ticks = iter([0.0, 4.0, 10.0, 11.0])  # began/end of tick 1, then tick 2
    w = make_world(tmp_path, monotonic=lambda: next(ticks, 11.0))
    w.tick(OPEN)
    w.tick(OPEN)
    stats = w.c.tick_stats()
    assert {"last_tick_duration_s", "max_tick_duration_s", "peak_rss_bytes"} <= set(stats)
    rss = stats["peak_rss_bytes"]
    assert isinstance(rss, int) and rss > 0
    assert stats["last_tick_duration_s"] < stats["max_tick_duration_s"] == 4.0  # type: ignore[operator]
