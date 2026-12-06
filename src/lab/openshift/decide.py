"""Pure controller decision: which segments to start/stop and which jobs to finish. No I/O."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from lab.models import JobState
from lab.openshift.gpus import cap_key
from lab.openshift.schedule import Interval, Schedule, next_open, open_interval

STORAGE_MARGIN_BYTES = 1 << 30
RUNAWAY_UNSAVED_PAUSES = 2


@dataclass(frozen=True)
class JobView:
    job_id: str
    state: JobState  # queued | running | paused (non-terminal only)
    cap_key: str
    gpu_count: int
    submitted_at: datetime
    active: bool  # a segment Job exists (any phase, incl. Pending)
    timeout_remaining_s: float | None
    expires_at: datetime
    unsaved_pauses: int  # paused segments while no checkpoint was EVER saved
    last_checkpoint_bytes: int
    cancel_requested: bool
    timeout_s: int | None = None  # the run-time cap, for the end_reason
    # False only when the controller knows no pod of the active segment ever ran (it has none, or
    # none ever left Pending: a quota refused it, it cannot be scheduled, its image won't pull).
    # Such a segment is doing none of the job's work, so its expiry is not waited out (F15).
    segment_started: bool = True


@dataclass(frozen=True)
class Start:
    job_id: str
    deadline_s: int  # activeDeadlineSeconds for the new segment


@dataclass(frozen=True)
class Stop:
    job_id: str
    reason: str


@dataclass(frozen=True)
class Finish:
    job_id: str
    state: JobState
    reason: str


Action = Start | Stop | Finish


@dataclass(frozen=True)
class Decision:
    actions: list[Action]
    paused_reasons: dict[str, str]  # waiting_for_window | window_closed | gpu_cap | ...
    next_window_at: datetime | None


def _stop_at(s: Schedule | None, iv: Interval | None) -> datetime | None:
    """``close - grace`` of the open interval ``iv``; ``None`` when no window is open."""
    return iv.close_at - timedelta(seconds=s.grace_s) if s is not None and iv is not None else None


def stops_due(s: Schedule | None, now: datetime) -> bool:
    """Whether :func:`decide` stops every active segment at ``now`` for the window
    (``window_closed``): from ``close - grace`` until a window opens again, and always without a
    schedule. The controller sends those stops before it reads the queue (S-3)."""
    stop_at = _stop_at(s, open_interval(s, now) if s is not None else None)
    return stop_at is None or now >= stop_at


def decide(
    s: Schedule | None, now: datetime, jobs: list[JobView], *, free_bytes: int | None
) -> Decision:
    """Every :class:`Stop` and :class:`Finish` is decided from its job alone; only the starts and
    the paused reasons weigh the jobs against each other (strict oldest-first under the cap). So
    a decision over some of the jobs stops and finishes exactly those of them that a decision
    over all would (the controller's close-time pass relies on it, S-3)."""
    # One normalisation for both sides (M2): a spec written before cap keys were upper-cased
    # still finds its cap.
    jobs = [j if j.cap_key == cap_key(j.cap_key) else replace(j, cap_key=cap_key(j.cap_key))
            for j in jobs]
    iv = open_interval(s, now) if s is not None else None
    stop_at = _stop_at(s, iv)
    in_window = stop_at is not None and now < stop_at  # not stops_due(s, now)

    actions: list[Action] = []
    reasons: dict[str, str] = {}
    candidates: list[JobView] = []
    used: dict[str, int] = {}

    for j in jobs:
        if j.cancel_requested:
            if j.active:
                actions.append(Stop(j.job_id, "cancelled"))
                # Its pods keep the GPUs for up to the grace while they save: still counted.
                used[j.cap_key] = used.get(j.cap_key, 0) + j.gpu_count
            actions.append(Finish(j.job_id, JobState.cancelled, "cancelled by user"))
            continue
        if j.active and not j.segment_started and now >= j.expires_at:
            # F15: a segment that never got a pod held its cap slot past the job's expiry, until
            # the Job's deadline (close - grace). One that ran finishes its slice (below): the
            # expiry applies at the next decision, as it always did.
            actions.append(Stop(j.job_id, "expired"))
            used[j.cap_key] = used.get(j.cap_key, 0) + j.gpu_count  # until its pod is gone
            actions.append(Finish(j.job_id, JobState.failed, "expired before finishing"))
            continue
        if not j.active:
            if now >= j.expires_at:
                actions.append(Finish(j.job_id, JobState.failed, "expired before finishing"))
                continue
            if j.timeout_remaining_s is not None and j.timeout_remaining_s <= 0:
                what = "run-time cap" if j.timeout_s is None else f"{j.timeout_s}s run-time cap"
                actions.append(Finish(j.job_id, JobState.timed_out, f"timed out after {what}"))
                continue
            if j.unsaved_pauses >= RUNAWAY_UNSAVED_PAUSES:
                actions.append(
                    Finish(
                        j.job_id,
                        JobState.failed,
                        f"cannot resume: no checkpoint after {RUNAWAY_UNSAVED_PAUSES} windows",
                    )
                )
                continue
            candidates.append(j)
        elif not in_window:
            actions.append(Stop(j.job_id, "window_closed"))
        else:
            used[j.cap_key] = used.get(j.cap_key, 0) + j.gpu_count

    slice_ok = (
        s is not None
        and iv is not None
        and (iv.close_at - now).total_seconds() >= s.min_slice_s
    )
    blocked: set[str] = set()
    for j in sorted(candidates, key=lambda v: (v.submitted_at, v.job_id)):
        if s is not None and j.gpu_count > s.gpu_caps.get(j.cap_key, 0):
            reasons[j.job_id] = "over_cap"  # can never fit, in or out of a window
            continue
        if not slice_ok or s is None or stop_at is None:
            reasons[j.job_id] = "window_closed" if j.state == JobState.paused else "waiting_for_window"
            continue
        cap = s.gpu_caps.get(j.cap_key, 0)
        if free_bytes is not None and free_bytes < j.last_checkpoint_bytes + STORAGE_MARGIN_BYTES:
            reasons[j.job_id] = "storage_full"
        elif j.cap_key in blocked or used.get(j.cap_key, 0) + j.gpu_count > cap:
            blocked.add(j.cap_key)
            reasons[j.job_id] = "gpu_cap"
        else:
            used[j.cap_key] = used.get(j.cap_key, 0) + j.gpu_count
            actions.append(Start(j.job_id, int((stop_at - now).total_seconds())))

    nxt = next_open(s, now) if s is not None and iv is None else None
    return Decision(actions, reasons, nxt)
