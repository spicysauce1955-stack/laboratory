"""The per-workload decision: pure -- no I/O, no kubernetes.

Each tick the service reads a workload's state, its worker jobs and its open leases, calls
:func:`decide_workload`, and acts on the result.
"""

from __future__ import annotations

from datetime import datetime
from typing import NamedTuple

from pydantic import BaseModel, Field

from lab.openshift.workload.model import (
    Item,
    ItemState,
    WorkloadPhase,
    WorkloadState,
    busy_groups,
    effective_phase,
)

#: P2-R21: a lease outlives a controller restart of up to five minutes (the heartbeat stays
#: 20 s). Recovery from a lost pod does not wait for it: a lease whose worker job is confirmed
#: gone expires at once.
LEASE_TTL_S = 300.0
RESTART_GRACE_S = 300.0
#: How long a result that is not visible (or not whole) yet is re-checked before it counts as
#: missing -- for a completed result, and (P2-R25) for a lost attempt's fence, which holds this
#: long after the loss so that its fence-clear check sees what the volume shows late.
VERIFY_GRACE_S = 120.0
#: P2-R26: a completed result whose check is still queued or under way is never failed by
#: VERIFY_GRACE_S (that counts only "not visible / not matching"); this long after its complete
#: it is failed all the same, with the plain reason, so a check that can never end (a hung
#: read) does not leave it pending for good.
VERIFY_HARD_CAP_S = 3600.0
CANCEL_RUNNING_AFTER_S = 120.0


class WorkerView(NamedTuple):
    job_id: str
    #: A segment has been created.
    started: bool
    terminal: bool
    #: Terminal and no active segment: its pods are confirmed gone or let go.
    gone: bool
    submitted_at: datetime


class LeaseView(NamedTuple):
    key: str
    lease_id: str
    worker_id: str
    #: Last heartbeat, or claim time, or the controller's start if later.
    last_seen: datetime
    completion_claimed_at: datetime | None


class WorkloadDecision(BaseModel):
    start_workers: int = 0
    cancel_workers: list[str] = Field(default_factory=list)
    expire: list[str] = Field(default_factory=list)
    verify: list[str] = Field(default_factory=list)
    fail_unverified: list[str] = Field(default_factory=list)
    #: Completed leases past VERIFY_HARD_CAP_S: failed even while their check is under way.
    verify_overdue: list[str] = Field(default_factory=list)
    clear_fences: list[str] = Field(default_factory=list)
    waiting: str | None = None


def _held_for_verify(item: Item, fenced: str, now: datetime) -> bool:
    """P2-R25: whether ``item``'s fence on ``fenced`` holds even though that worker is gone (or
    no longer listed): the item has no accepted result and the worker's last ``lost`` attempt
    ended less than VERIFY_GRACE_S ago. A gone worker's commit may show on the volume up to a
    minute late; the fence-clear check, the lost result's last chance, must not run before it
    can. Timed by the ledger (the attempt's end), so a restart or the worker dropped from the
    views changes nothing."""
    if item.accepted_attempt is not None:
        return False
    lost = next((a for a in reversed(item.history)
                 if a.worker_id == fenced and a.outcome == "lost"), None)
    if lost is None:
        return False
    ended = lost.ended_at or lost.claimed_at
    return (now - ended).total_seconds() < VERIFY_GRACE_S


def decide_workload(state: WorkloadState, now: datetime, *, workers: list[WorkerView],
                    leases: list[LeaseView], started_at: datetime,
                    window_open: bool) -> WorkloadDecision:
    spec = state.spec
    cancelled = state.phase is WorkloadPhase.cancelled
    busy = busy_groups(state)
    queued_groups = {it.group for it in state.items.values() if it.state is ItemState.queued}
    free_groups = queued_groups - busy
    running = sum(1 for it in state.items.values() if it.state is ItemState.running)

    finished = effective_phase(state) == "finished"
    if state.paused or cancelled or finished:
        target = 0
    else:
        target = running + len(free_groups)
    live = [w for w in workers if not w.terminal]
    # A fence holder lost its lease but its job may still live: it holds the limit's slot yet
    # serves nothing, and is cancelled so the job can become gone and the fence clear.
    holders = {it.fence_worker for it in state.items.values() if it.fence_worker is not None}
    serving = [w for w in live if w.job_id not in holders]

    cancel = [w.job_id for w in live if w.job_id in holders]
    if state.paused or finished:
        # I5: paused or finished, a worker holding no lease has nothing to finish and every
        # claim answers stop -- started or not, it is cancelled (no race: no claim can be
        # granted now). One still holding a lease is told to stop on its heartbeat. (A caught-up
        # open workload keeps its idle workers: an append reaches them. A cancelled one keeps
        # its own rule below.)
        leased = {lv.worker_id for lv in leases}
        cancel += [w.job_id for w in serving if w.job_id not in leased]
    elif len(serving) > target:
        unstarted = sorted((w for w in serving if not w.started),
                           key=lambda w: w.submitted_at, reverse=True)
        cancel += [w.job_id for w in unstarted[:len(serving) - target]]
    if cancelled and state.cancelled_at is not None and (
            (now - state.cancelled_at).total_seconds() >= CANCEL_RUNNING_AFTER_S):
        cancel += [w.job_id for w in live if w.started and w.job_id not in cancel]
    cancel = list(dict.fromkeys(cancel))

    expire: list[str] = []
    verify: list[str] = []
    fail_unverified: list[str] = []
    overdue: list[str] = []
    may_expire = (now - started_at).total_seconds() >= RESTART_GRACE_S
    by_id = {w.job_id: w for w in workers}
    for lv in leases:
        holder = by_id.get(lv.worker_id)
        if lv.completion_claimed_at is not None:
            verify.append(lv.lease_id)
            waited = (now - lv.completion_claimed_at).total_seconds()
            if waited > VERIFY_GRACE_S:
                fail_unverified.append(lv.lease_id)
            if waited > VERIFY_HARD_CAP_S:
                overdue.append(lv.lease_id)
        elif holder is not None and holder.gone:
            # P2-R21: no heartbeat can come from a worker confirmed gone -- not even one the
            # restart grace waits for -- so its lease goes through the expiry at once
            expire.append(lv.lease_id)
        elif may_expire and (now - lv.last_seen).total_seconds() > LEASE_TTL_S:
            expire.append(lv.lease_id)

    clear = [it.key for it in state.items.values()
             if it.fence_worker is not None
             and (it.fence_worker not in by_id or by_id[it.fence_worker].gone)
             and not _held_for_verify(it, it.fence_worker, now)]

    waiting: str | None = None
    if state.paused:
        waiting = "paused"
    elif queued_groups:
        if not free_groups:
            waiting = "group_busy"
        elif not window_open:
            waiting = "window_closed"
        elif len(live) >= spec.max_workers:
            waiting = "worker_limit"

    return WorkloadDecision(
        start_workers=max(0, min(spec.max_workers - len(live), target - len(serving))),
        cancel_workers=cancel, expire=expire, verify=verify, fail_unverified=fail_unverified,
        verify_overdue=overdue, clear_fences=clear, waiting=waiting)
