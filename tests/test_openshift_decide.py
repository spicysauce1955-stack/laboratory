from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from lab.models import JobState
from lab.openshift.decide import Finish, JobView, Start, Stop, decide, stops_due
from lab.openshift.schedule import Schedule, parse_ranges

IN_WINDOW = datetime(2026, 12, 2, 11, 0, tzinfo=UTC)  # window 10:00-14:00 UTC
CLOSE = datetime(2026, 12, 2, 14, 0, tzinfo=UTC)
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def sched(caps: dict[str, int] | None = None) -> Schedule:
    return Schedule(
        tz="UTC", ranges=parse_ranges("10:00-14:00"), gpu_caps=caps or {"H100": 4}
    )


def view(n: int = 1, **kw: object) -> JobView:
    base: dict[str, object] = dict(
        job_id=f"20261201-00000{n}-aaaaa{n}",
        state=JobState.queued,
        cap_key="H100",
        gpu_count=1,
        submitted_at=T0 + timedelta(minutes=n),
        active=False,
        timeout_remaining_s=None,
        expires_at=T0 + timedelta(days=30),
        unsaved_pauses=0,
        last_checkpoint_bytes=0,
        cancel_requested=False,
    )
    base.update(kw)
    return JobView(**base)  # type: ignore[arg-type]


def ids(d, kind):  # type: ignore[no-untyped-def]
    return [a.job_id for a in d.actions if isinstance(a, kind)]


def test_starts_oldest_first_within_cap() -> None:
    js = [view(n, gpu_count=2) for n in (3, 1, 2)]
    d = decide(sched(), IN_WINDOW, js, free_bytes=None)
    assert ids(d, Start) == [js[1].job_id, js[2].job_id]
    assert d.paused_reasons == {js[0].job_id: "gpu_cap"}


def test_pending_active_jobs_count_toward_cap() -> None:
    js = [view(1, gpu_count=4, active=True), view(2)]
    d = decide(sched(), IN_WINDOW, js, free_bytes=None)
    assert d.actions == [] and d.paused_reasons[js[1].job_id] == "gpu_cap"


def test_no_backfill_behind_blocked_job() -> None:
    js = [view(1, gpu_count=2, active=True), view(2, gpu_count=4), view(3)]
    d = decide(sched(), IN_WINDOW, js, free_bytes=None)
    assert d.actions == []
    assert d.paused_reasons == {js[1].job_id: "gpu_cap", js[2].job_id: "gpu_cap"}


def test_job_larger_than_cap_is_never_started_and_reported() -> None:
    j = view(1, gpu_count=8)
    d = decide(sched(), IN_WINDOW, [j], free_bytes=None)
    assert d.actions == [] and d.paused_reasons[j.job_id] == "over_cap"


def test_uncapped_model_never_starts() -> None:
    j = view(1, cap_key="A100")
    d = decide(sched(), IN_WINDOW, [j], free_bytes=None)
    assert d.actions == [] and d.paused_reasons[j.job_id] == "over_cap"


def test_stop_at_close_minus_grace() -> None:
    j = view(1, active=True, state=JobState.running)
    d = decide(sched(), CLOSE - timedelta(seconds=600), [j], free_bytes=None)
    assert d.actions == [Stop(j.job_id, "window_closed")]
    assert j.job_id not in d.paused_reasons
    d = decide(sched(), CLOSE - timedelta(seconds=601), [j], free_bytes=None)
    assert d.actions == []


def test_stops_due_is_decides_own_rule_for_the_close() -> None:
    """S-3: the controller sends its close-time stops first when stops_due() says so; it must be
    exactly when decide() stops an active segment for the window."""
    j = view(1, active=True, state=JobState.running)
    for now, s in [(CLOSE - timedelta(seconds=601), sched()), (CLOSE - timedelta(seconds=600),
                   sched()), (CLOSE + timedelta(hours=1), sched()), (IN_WINDOW, sched()),
                   (IN_WINDOW, None)]:
        stopped = decide(s, now, [j], free_bytes=None).actions == [Stop(j.job_id, "window_closed")]
        assert stops_due(s, now) is stopped, (now, s)
    assert not stops_due(sched(), CLOSE - timedelta(seconds=601))
    assert stops_due(sched(), CLOSE - timedelta(seconds=600)) and stops_due(None, IN_WINDOW)


def test_a_decision_over_some_jobs_stops_and_finishes_them_as_one_over_all() -> None:
    """S-3: the close-time pass decides over the jobs with a live segment only; their stops and
    finishes must be those of the full decision."""
    now = CLOSE - timedelta(seconds=300)
    live = [view(1, active=True, state=JobState.running),
            view(2, active=True, state=JobState.running, cancel_requested=True),
            view(3, active=True, state=JobState.running, segment_started=False,
                 expires_at=now - timedelta(minutes=1))]
    queued = [view(n, expires_at=now if n == 5 else T0 + timedelta(days=30)) for n in (4, 5, 6)]
    full = decide(sched(), now, live + queued, free_bytes=None)
    part = decide(sched(), now, live, free_bytes=None)
    ids_live = {j.job_id for j in live}
    assert [a for a in full.actions if a.job_id in ids_live] == part.actions
    assert ids(part, Stop) == [j.job_id for j in live] and ids(part, Finish) == [
        live[1].job_id, live[2].job_id]


def test_stop_when_schedule_removed_mid_window() -> None:
    j = view(1, active=True, state=JobState.running)
    d = decide(None, IN_WINDOW, [j], free_bytes=None)
    assert d.actions == [Stop(j.job_id, "window_closed")]
    assert d.next_window_at is None


def test_no_start_with_less_than_min_slice() -> None:
    q, p = view(1), view(2, state=JobState.paused)
    now = CLOSE - timedelta(seconds=600 + 599)
    d = decide(sched(), now, [q, p], free_bytes=None)
    assert d.actions == []
    assert d.paused_reasons == {q.job_id: "waiting_for_window", p.job_id: "window_closed"}
    d = decide(sched(), now - timedelta(seconds=1), [q], free_bytes=None)
    assert ids(d, Start) == [q.job_id]


def test_deadline_is_close_minus_grace() -> None:
    d = decide(sched(), IN_WINDOW, [view(1)], free_bytes=None)
    assert d.actions == [Start(view(1).job_id, 3600 * 3 - 600)]
    assert d.next_window_at is None


def test_waiting_outside_window_reports_next_window() -> None:
    now = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
    d = decide(sched(), now, [view(1)], free_bytes=None)
    assert d.next_window_at == datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


def test_storage_full_skips_but_does_not_block_others() -> None:
    big = view(1, last_checkpoint_bytes=5 << 30, state=JobState.paused)
    small = view(2)
    d = decide(sched(), IN_WINDOW, [big, small], free_bytes=2 << 30)
    assert ids(d, Start) == [small.job_id]
    assert d.paused_reasons == {big.job_id: "storage_full"}
    d = decide(sched({"H100": 1}), IN_WINDOW, [big, small], free_bytes=2 << 30)
    assert ids(d, Start) == [small.job_id]  # skipped job not counted against cap


def test_runaway_guard_fails_after_two_unsaved_pauses() -> None:
    j = view(1, state=JobState.paused, unsaved_pauses=2)
    d = decide(sched(), IN_WINDOW, [j], free_bytes=None)
    assert d.actions == [
        Finish(j.job_id, JobState.failed, "cannot resume: no checkpoint after 2 windows")
    ]
    assert d.paused_reasons == {}


def test_cancel_stops_then_finishes() -> None:
    a = view(1, active=True, cancel_requested=True)
    i = view(2, cancel_requested=True)
    d = decide(sched(), IN_WINDOW, [a, i], free_bytes=None)
    assert d.actions == [
        Stop(a.job_id, "cancelled"),
        Finish(a.job_id, JobState.cancelled, "cancelled by user"),
        Finish(i.job_id, JobState.cancelled, "cancelled by user"),
    ]


def test_expiry_and_timeout_finish_only_inactive_jobs() -> None:
    exp = view(1, expires_at=IN_WINDOW - timedelta(seconds=1))
    tmo = view(2, timeout_remaining_s=0)
    live = view(3, active=True, state=JobState.running, timeout_remaining_s=-5,
                expires_at=IN_WINDOW - timedelta(days=1))
    d = decide(sched(), IN_WINDOW, [exp, tmo, live], free_bytes=None)
    assert [(a.job_id, a.state) for a in d.actions if isinstance(a, Finish)] == [
        (exp.job_id, JobState.failed),
        (tmo.job_id, JobState.timed_out),
    ]
    assert ids(d, Stop) == []


def test_timeout_reason_carries_cap_when_known() -> None:
    j = view(1, timeout_remaining_s=0, timeout_s=7200)
    d = decide(sched(), IN_WINDOW, [j], free_bytes=None)
    assert d.actions == [Finish(j.job_id, JobState.timed_out, "timed out after 7200s run-time cap")]
    j = view(1, timeout_remaining_s=0)
    d = decide(sched(), IN_WINDOW, [j], free_bytes=None)
    assert d.actions == [Finish(j.job_id, JobState.timed_out, "timed out after run-time cap")]


def test_over_cap_reported_outside_window_and_beats_waiting() -> None:
    now = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)  # closed
    big, unk = view(1, gpu_count=8), view(2, cap_key="A100", state=JobState.paused)
    ok = view(3)
    d = decide(sched(), now, [big, unk, ok], free_bytes=None)
    assert d.actions == []
    assert d.paused_reasons == {
        big.job_id: "over_cap",
        unk.job_id: "over_cap",
        ok.job_id: "waiting_for_window",
    }


def test_equal_submitted_at_orders_by_job_id_regardless_of_list_order() -> None:
    a = view(1, gpu_count=3, submitted_at=T0)
    b = view(2, gpu_count=3, submitted_at=T0)
    assert a.job_id < b.job_id
    for js in ([a, b], [b, a]):
        d = decide(sched(), IN_WINDOW, js, free_bytes=None)
        assert d.actions == [Start(a.job_id, 3600 * 3 - 600)]
        assert d.paused_reasons == {b.job_id: "gpu_cap"}


def test_cancelled_active_job_still_counts_toward_cap_this_decision() -> None:
    # Its pods get the grace to save after the stop; until they are gone they hold the GPUs, so a
    # queued job must not take them in the same decision (the cap counts starting AND stopping).
    a = view(1, gpu_count=4, active=True, cancel_requested=True)
    q = view(2, gpu_count=4)
    d = decide(sched(), IN_WINDOW, [a, q], free_bytes=None)
    assert ids(d, Start) == [] and d.paused_reasons == {q.job_id: "gpu_cap"}


def test_a_raw_product_labels_cap_matches_whatever_its_case() -> None:
    """M2: `--gpus NVIDIA-A100-80GB-PCIe=2` is stored upper-cased (every cap key is); a job asking
    for that raw label kept its mixed case, so its cap read 0 and it was `over_cap` forever.
    Both sides are normalised the same way -- also for a spec written before."""
    from lab.openshift import gpus
    from lab.openshift.schedule import parse_caps

    label = "NVIDIA-A100-80GB-PCIe"
    caps = parse_caps(f"{label}=2")
    choice = gpus.resolve(f"{label}:2")
    assert choice.cap_key == "NVIDIA-A100-80GB-PCIE" and choice.cap_key in caps
    assert choice.products == (label,)  # the node label itself keeps its case
    assert gpus.resolve("h100:1").cap_key == "H100"
    legacy = view(1, cap_key=label, gpu_count=2)  # a spec from before: mixed case on disk
    d = decide(sched(caps), IN_WINDOW, [legacy], free_bytes=None)
    assert ids(d, Start) == [legacy.job_id] and d.paused_reasons == {}


def test_an_expired_job_whose_segment_never_ran_is_stopped_and_failed() -> None:
    """F15 (live): a segment Job whose pod a quota refused for 12+ minutes held its cap slot past
    the job's `--expires`, `running`, until the Job's deadline: expiry was checked only for jobs
    with no segment. A segment that never got a pod is doing none of the job's work: past the
    expiry it is stopped and the job failed -- in or out of a window. Its GPUs still count this
    decision (a scheduled pod stuck on its image holds them until it is gone)."""
    expired = IN_WINDOW - timedelta(seconds=1)
    j = view(1, gpu_count=4, active=True, state=JobState.running, segment_started=False,
             expires_at=expired)
    q = view(2, gpu_count=4)
    d = decide(sched(), IN_WINDOW, [j, q], free_bytes=None)
    assert d.actions == [Stop(j.job_id, "expired"),
                         Finish(j.job_id, JobState.failed, "expired before finishing")]
    assert d.paused_reasons == {q.job_id: "gpu_cap"}
    closed = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
    d = decide(sched(), closed, [replace(j, expires_at=closed)], free_bytes=None)
    assert d.actions == [Stop(j.job_id, "expired"),
                         Finish(j.job_id, JobState.failed, "expired before finishing")]


def test_a_started_segment_or_one_not_yet_expired_keeps_todays_rule() -> None:
    """A segment that ran finishes its slice (the expiry applies at the next decision); one
    that has not run but whose job has not expired keeps waiting, counted toward the cap; a
    cancel says why it ended, expired or not."""
    expired = IN_WINDOW - timedelta(seconds=1)
    ran = view(1, active=True, state=JobState.running, expires_at=expired)
    waiting = view(2, active=True, state=JobState.running, segment_started=False,
                   expires_at=IN_WINDOW + timedelta(seconds=1))
    d = decide(sched(), IN_WINDOW, [ran, waiting], free_bytes=None)
    assert d.actions == [] and d.paused_reasons == {}
    cancelled = replace(waiting, expires_at=expired, cancel_requested=True)
    d = decide(sched(), IN_WINDOW, [cancelled], free_bytes=None)
    assert d.actions == [Stop(cancelled.job_id, "cancelled"),
                         Finish(cancelled.job_id, JobState.cancelled, "cancelled by user")]
