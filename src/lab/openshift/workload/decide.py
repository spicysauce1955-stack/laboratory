"""The per-workload decision: pure -- no I/O, no kubernetes.

Each tick the service reads a workload's state, its worker jobs and its open leases, calls
:func:`decide_workload`, and acts on the result.
"""

from __future__ import annotations

from datetime import datetime
from typing import NamedTuple

from pydantic import BaseModel

from lab.openshift.workload.model import (
    ItemState,
    WorkloadPhase,
    WorkloadState,
    busy_groups,
    effective_phase,
)

LEASE_TTL_S = 120.0
RESTART_GRACE_S = 120.0
VERIFY_GRACE_S = 120.0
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
    cancel_workers: list[str] = []
    expire: list[str] = []
    verify: list[str] = []
    fail_unverified: list[str] = []
    clear_fences: list[str] = []
    waiting: str | None = None


def decide_workload(state: WorkloadState, now: datetime, *, workers: list[WorkerView],
                    leases: list[LeaseView], started_at: datetime,
                    window_open: bool) -> WorkloadDecision:
    spec = state.spec
    cancelled = state.phase is WorkloadPhase.cancelled
    busy = busy_groups(state)
    queued_groups = {it.group for it in state.items.values() if it.state is ItemState.queued}
    free_groups = queued_groups - busy
    running = sum(1 for it in state.items.values() if it.state is ItemState.running)

    if state.paused or cancelled or effective_phase(state) == "finished":
        target = 0
    else:
        target = min(spec.max_workers, running + len(free_groups))
    live = [w for w in workers if not w.terminal]

    cancel: list[str] = []
    if target < len(live):
        unstarted = sorted((w for w in live if not w.started),
                           key=lambda w: w.submitted_at, reverse=True)
        cancel = [w.job_id for w in unstarted[:len(live) - target]]
    if cancelled and state.cancelled_at is not None and (
            (now - state.cancelled_at).total_seconds() >= CANCEL_RUNNING_AFTER_S):
        cancel += [w.job_id for w in live if w.started and w.job_id not in cancel]

    expire: list[str] = []
    verify: list[str] = []
    fail_unverified: list[str] = []
    may_expire = (now - started_at).total_seconds() >= RESTART_GRACE_S
    for lv in leases:
        if lv.completion_claimed_at is not None:
            verify.append(lv.lease_id)
            if (now - lv.completion_claimed_at).total_seconds() > VERIFY_GRACE_S:
                fail_unverified.append(lv.lease_id)
        elif may_expire and (now - lv.last_seen).total_seconds() > LEASE_TTL_S:
            expire.append(lv.lease_id)

    by_id = {w.job_id: w for w in workers}
    clear = [it.key for it in state.items.values()
             if it.fence_worker is not None
             and (it.fence_worker not in by_id or by_id[it.fence_worker].gone)]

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
        start_workers=max(0, target - len(live)), cancel_workers=cancel, expire=expire,
        verify=verify, fail_unverified=fail_unverified, clear_fences=clear, waiting=waiting)
