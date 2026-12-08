"""The OpenShift controller: every 30 s, one :meth:`Controller.tick` over the cluster and the volume.

A tick:

1. reads the schedule (ConfigMap ``lab-schedule``; missing = never open) and ``lab-cancel`` (keys
   are job ids), and lists the lab's segment Jobs. At or after ``close - grace`` (whenever no
   window is open) the **close-time pass** comes next (S-3, :meth:`Controller._close_stops`):
   steps 2 and 3 for just the jobs the listing shows holding a live segment, applying only the
   stops and finishes -- so the close deletes go out before the rest of the volume is read (a
   ``state.json`` stat and two reads per job, ~19 s at 2000 jobs on an EFS-like volume), and the
   documented bound on them (a tick late, plus a tick's 20 s of shared release waits) holds --
   while the tick before fits its interval: :func:`run_forever` ticks at a fixed rate, so a
   longer tick (every tick still reads every unsettled job) makes the close tick start late.
   Steps 2 and 3 then run as always, the decision over every job, on those records as written;
2. **observes** each job (once a tick: one the close-time pass observed is not observed again):
   retries its unconfirmed releases, adopts a segment Job created just before a crash, releases
   a stray one, ingests the active segment's outcome once it is over (its ``segments.jsonl``
   record, or the Job's end with no record -- see *a finished segment's record* below), and
   releases the GPUs of a segment that is over or being stopped;
3. runs :func:`~lab.openshift.decide.decide` and applies it: ``Start`` creates the next segment
   Job, ``Stop`` deletes it, ``Finish`` writes the terminal record; then the paused reasons;
4. records why an active segment has no running pod (``waiting_reason``, summarised by
   :func:`waiting_text`: a ``FailedCreate`` such as "exceeded quota", an unschedulable pod's
   "Insufficient nvidia.com/gpu", a container stuck in ``ImagePullBackOff``) -- the cluster says
   so only in its Events and pod status, and the lab would otherwise just show ``running``. A pod
   that *cannot* start as specified (``CreateContainerConfigError``: a ``--secret-env`` Secret
   that does not exist) on :data:`DEFINITIVE_SIGHTINGS` consecutive ticks of this controller
   (~2 min, which rides out the kubelet's retry lag for a Secret created just after the submit)
   is stopped and its job failed with that reason: it would hold its GPUs for nothing until the
   window closes. So is one the cluster can *never* run as specified (:data:`NEVER_FITS`):
   a quota whose hard limit is below the request, a LimitRange -- and every node refusing it
   only for its labels or an untolerated taint (no node rejected for capacity, none under a
   passing condition, no autoscaler scale-up in the namespace's last 15 min), but that one only
   once it has lasted :data:`NODE_FIT_PATIENCE` of consecutive ticks, since a node that fits
   can still arrive (I-1: a pool scaled from zero, a replaced node); meanwhile
   ``waiting_reason`` says when the lab gives up. Each would otherwise hold its model's cap,
   and the head of that model's queue, until ``--expires``. A pod that waits for capacity, or
   for a quota that is only full now, keeps waiting (R36). A segment Job the API server refuses to create says so the same way
   (``cannot create the segment Job: ...``); a definitive refusal (an admission webhook, RBAC, an
   invalid object, a request the client itself will not send) on as many consecutive ticks fails
   the job, anything passing is retried;
5. deletes ``checkpoint/`` of jobs terminal for longer than ``LAB_OCP_CHECKPOINT_TTL_DAYS``, and
   a finished job's workspace (``venv/`` and ``code/``) once its pods are confirmed gone -- a
   paused job resumes into it, so a job that is not terminal never loses it. Recorded in the job's
   record (``workspace_cleaned``), so it is done once; at most :data:`WORKSPACE_BUDGET_S` a tick
   (an NFS-like volume removes a venv's thousands of files one round trip at a time, and the next
   tick's stops must not wait behind it); a removal that fails is reported and retried next tick.
   A directory holding only an upload (a bundle, no spec, no record: a submit that died before
   its spec) untouched for :data:`ABANDONED_UPLOAD_S` is removed too. So is the checkpoint of a
   workload item whose result is accepted, once no worker of it can still write there -- at most
   :data:`CHECKPOINT_CLEANUP_BUDGET_S` a tick, the rest carried over (I2). A *settled* job (finished,
   no segment, workspace removed) is read at most every :data:`SETTLED_RESCAN` -- unless a lab Job
   of it is listed again.

**GPU release is three-state and conservative** (:func:`release`): ``confirmed`` only once the
segment's pods are verifiably gone; ``failed`` only for a definitive refusal of the delete;
anything else ``unknown``. A segment keeps ``active_job`` -- and its GPUs keep counting toward the
cap, even after the job is terminal -- until its release is confirmed, with one exception (S-1):
a delete that was refused (or got no answer for the whole allowance below) never confirms (the
Job object lingers), yet once that Job is listed finished (it makes no new pod) with no pod
pending or running (a Completed pod holds no GPU), nothing of it can hold a GPU, so the segment
is let go as after a confirmed release and its model's queue moves on, while its release stays
``failed``/``unknown`` with the detail ``the Job is finished (<phase>) with no pod pending or
running, so its GPUs are free``. A delete that got no answer (a 5xx, a timeout) is a transient
blip far more often than not, and every segment end deletes a Job, so inside the allowance it is
retried silently, as before S-1, and one alone past it (it may land on the allowance's last tick)
is retried once more before it is reported (R10). A release confirms on a 404 with no pods, or --
when the delete is refused or unanswered (RBAC answers 403 for a Job that no longer exists) --
once the tick's listing succeeded without the Job and it has no pods; so a let-go segment's
confirms once the Job's TTL (an hour) has removed it. Every tick retries every unconfirmed
release, a let-go segment's too, whether its Job is still listed or gone. Each ended segment gets
exactly one :class:`~lab.models.GpuRelease`, upgraded in place when a retry confirms, and never
downgraded from ``failed`` to ``unknown``. A deleted pod may legitimately live on for its grace
while it saves, so an ``unknown`` inside that allowance (``min(first delete + grace, window
close) + 60 s``) is a release in progress, not a problem; past it (for an unanswered delete, two
in a row), or on ``failed``, the entry is written and a ``LabGpuReleaseUnconfirmed`` Event is
emitted on the Job.

**A finished segment's record.** On an NFS-like volume (EFS, CephFS) a file the wrapper has just
written can stay invisible here for up to a minute (a cached "no such file"), so a segment whose
Job is over with no record readable is not concluded on that tick: from the first sight
(``record_wait_since``, saved, so a restarted controller keeps the same clock) its record gets
:data:`RECORD_GRACE_S`, re-read every tick; then the pod log's copy of it
(:meth:`~lab.openshift.kube.KubeOps.segment_record_from_log`); only then the Job's end decides,
as of the first sight. Meanwhile the segment stays active, counted toward the cap. A *finished*
Job (no pod pending or running: a Completed pod holds no GPU) is not deleted until its outcome is
ingested or the grace is over, since deleting it takes the pod log with it. Everything else is
released exactly as before -- a running segment at ``close - grace``, a stop already under way,
a definitive container error -- and never waits on the record.

**Crash safety.** A record is written whole after each step. Every API call is idempotent except
``create_job``: a Job created just before a crash (or whose create reply was lost) is adopted on
the next tick from its labels or its ``409``. The evidence that a segment was ended *by us* is
saved before it can be needed: the segment's deadline (``active_deadline_at``) with the record
that starts it, and ``release_started_at`` with an atomic write **before** the first delete (if
that write fails the delete still goes ahead -- the GPU comes first). So a segment later found
gone without a record, at/after its deadline or after our delete, is ``paused``, never "pod
lost". A job whose step raises is reloaded from its last written record and reported in
``TickSummary.errors``; one job's error never stops the others. A segments file that cannot be
read defers the segment's outcome (the segment stays active) but never its release. A schedule
or cancel list that cannot be read starts and stops nothing that tick, and a job whose state is
unreadable while one of its segment Jobs is live holds every start (its GPUs can't be counted);
the pod wrapper and ``activeDeadlineSeconds`` still end every segment by the close.

**A tick that completes is not a healthy tick** (F16). Behind a proxy that refused the API server
every tick failed to read its schedule -- and completed, so ``last_tick_at`` stayed fresh and
``/healthz`` read healthy while nothing started or stopped. :attr:`Controller.tick_health` counts
the consecutive ticks that hit a *tick-wide* failure (schedule or cancel list unreadable, lab Jobs
unlistable -- never one job's error) and keeps the first such error of the last one (masked,
cut to :data:`TICK_ERROR_MAX`); ``/healthz`` and a job's record carry both. It never makes
``/healthz`` 503: restarting cannot fix an outside fault (the proxy, the API server), so only a
stale tick does that.
"""

from __future__ import annotations

import functools
import json
import math
import re
import secrets
import shutil
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from typing import Any, Literal, NamedTuple

import lab
from lab.events.sanitize import mask_text
from lab.models import GpuRelease, JobState
from lab.openshift.decide import (
    STORAGE_MARGIN_BYTES,
    Finish,
    JobView,
    Start,
    Stop,
    decide,
    stops_due,
)
from lab.openshift.kube import (
    CANCEL_CONFIGMAP,
    CONTAINER_WAITING_REASONS,
    quota_over_hard,
    JobPhase,
    KJob,
    KPod,
    KubeError,
    KubeOps,
    PodIssue,
)
from lab.openshift.objects import (
    CA_BUNDLE_KEY,
    CONTROLLER_PORT,
    DATA_MOUNT,
    OcpJobSpec,
    OcpSettings,
    k8s_memory,
    default_resources,
    MAX_CHECKPOINT_TTL_DAYS,
    parse_checkpoint_ttl_days,
    parse_pod_overrides,
    segment_job,
    segment_job_name,
)
from lab.openshift.schedule import Interval, Schedule, open_interval, schedule_from_configmap
from lab.openshift.state import TERMINAL, JobRecord, VolumeStore
from lab.openshift.workload.decide import WorkerView, WorkloadDecision
from lab.openshift.workload.model import BLOCKED_PREFIX, WorkerCounts, WorkloadSpec
from lab.openshift.workload.service import (
    TOKEN_FILE,
    VERIFY_BUDGET_S,
    WorkloadError,
    WorkloadService,
)
from lab.openshift.wrapper import DISK_FULL_BELOW_BYTES, TIMEOUT_EXIT_CODE

#: ``in_progress`` only from :func:`release_detailed` with ``lingering="in_progress"`` (a cancel
#: whose pod is inside its grace); the controller itself judges lingering pods by its allowance.
ReleaseOutcome = Literal["confirmed", "failed", "unknown", "in_progress"]

SCHEDULE_CONFIGMAP = "lab-schedule"
UNCONFIRMED_EVENT = "LabGpuReleaseUnconfirmed"
DEFAULT_CHECKPOINT_TTL_DAYS = 7.0
#: How long past a pod's own deadline its release may still be in progress before it is reported.
RELEASE_SLACK_S = 60.0
#: Not a definitive refusal, though 4xx: the server asks us to come back.
_RETRYABLE_4XX = frozenset({408, 429})
_STILL_RUNNING: frozenset[JobPhase] = frozenset({"pending", "running"})
#: A listed Job in these phases may have pods holding GPUs (DeadlineExceeded pods still save).
_MAY_HOLD_GPUS: frozenset[JobPhase] = frozenset({"pending", "running", "deadline_exceeded"})
#: A listed Job in these phases has ended (``Complete``/``Failed``, or the ``SuccessCriteriaMet``/
#: ``FailureTarget`` that precede them): the Job controller makes no new pod for it (S-1).
_FINISHED: frozenset[JobPhase] = frozenset({"succeeded", "failed", "deadline_exceeded"})
#: ``JobRecord.waiting_reason`` (:func:`waiting_text`) is cut to this length.
WAITING_REASON_MAX = 300
#: The controller's tick interval (:func:`run_forever`).
TICK_S = 30.0
#: Consecutive ticks a definitive waiting reason must be seen on before the job is failed.
DEFINITIVE_SIGHTINGS = 4
#: How long a refusal only for the nodes' labels or taints (:attr:`PodIssue.node_fit`) must last,
#: on consecutive ticks, before the job is failed (I-1): longer than a GPU node's boot plus its
#: driver install and labelling, so a pool scaled from zero, a node being replaced, or a pod that
#: rides another pod's scale-up (no Event of its own) is waited for -- yet the model's cap is
#: still freed inside the window, not at ``--expires``.
NODE_FIT_PATIENCE = timedelta(minutes=15)
#: How long a finished segment's record may take to become readable on the volume.
RECORD_GRACE_S = 120.0
#: At most this long per tick removing finished jobs' workspaces; the rest waits for later ticks.
WORKSPACE_BUDGET_S = 10.0
#: At most this long per tick removing accepted workload items' checkpoints (I2); the rest waits
#: for later ticks. Counted with the workspaces' time as a bounded budget (S-5).
CHECKPOINT_CLEANUP_BUDGET_S = 5.0
#: At most this long per tick waiting for released pods to go (each first release waits up to
#: ``release_wait_s``); past it the remaining deletes are issued without waiting (M6).
RELEASE_WAIT_BUDGET_S = 20.0
#: A job directory with a bundle but no spec, untouched this long, is an abandoned upload (M7).
ABANDONED_UPLOAD_S = 24 * 3600.0
#: A settled job (finished, no segment, workspace removed) is read again at most this often: all
#: that is left for it is its checkpoint TTL (M8).
SETTLED_RESCAN = timedelta(hours=1)
#: ``TickHealth.last_tick_error`` (``/healthz``'s ``last_tick_error``) is cut to this length.
TICK_ERROR_MAX = 300
#: ``waiting_reason`` of a job whose segment Job the API server refused to create (I5).
CREATE_REFUSED = "cannot create the segment Job"
#: Create refusals that pass: throttling, a timeout, and 401 (the controller's own token, not the
#: job's doing). A 409 is not a refusal: the Job exists (adopted).
_PASSING_CREATE_4XX = frozenset({401, 408, 429})
#: ``waiting_reason`` of a segment whose Job an admission controller holds (``spec.suspend``,
#: e.g. Kueue's: a Job with no queue label it manages waits there forever).
SUSPENDED = "the Job is suspended by the cluster's admission (Kueue?)"
SUSPENDED_HINT = "set a queue label via LAB_OCP_POD_OVERRIDES"
KUEUE_QUEUE_LABEL = "kueue.x-k8s.io/queue-name"
#: ``waiting_reason`` (and, on the fourth sighting, ``end_reason``) of a segment the cluster can
#: never run as specified (:attr:`PodIssue.never_fits`): followed by a hint and its own words.
NEVER_FITS = "can never start as specified"
#: ``waiting_reason`` of a segment no node takes now (:attr:`PodIssue.node_fit`) while the lab
#: waits :data:`NODE_FIT_PATIENCE` for one to arrive; :data:`NEVER_FITS` once it gives up.
NO_NODE_FITS = "no node can take it now"
#: The hint for each :attr:`PodIssue.never_fits` kind -- short: the cluster's message follows,
#: and the whole is cut at :data:`WAITING_REASON_MAX`.
NEVER_FITS_HINTS = {
    "selector": "no node has the labels it needs (the GPU product label? `oc get nodes -L "
                "nvidia.com/gpu.product`; LAB_OCP_POD_OVERRIDES)",
    "taint": "every node it may use has a taint it does not tolerate (a toleration via "
             "LAB_OCP_POD_OVERRIDES)",
    "quota": "a request is over a quota's hard limit (lower --cpus/--memory/--accelerators, or "
             "ask for more quota)",
    "quota_must_specify": "a quota needs a limit the lab does not set (ask the admins for a "
                          "LimitRange default)",
    "limitrange": "a LimitRange forbids its size (`oc get limitrange -o yaml`; set "
                  "--cpus/--memory within it)",
    "priority_class": "its priorityClassName names no PriorityClass (`oc get priorityclass`; "
                      "fix LAB_OCP_POD_OVERRIDES and re-run setup)",
    "runtime_class": "its runtimeClassName names no RuntimeClass (`oc get runtimeclass`; fix "
                     "LAB_OCP_POD_OVERRIDES and re-run setup)",
}
#: A worker job's ``expires_at`` from its creation: one that cannot start in a week is failed like
#: any job, and its workload starts another if it still needs one.
WORKER_EXPIRES = timedelta(days=7)
#: ``end_reason`` of a worker job whose segment ended without finishing (``paused``): a worker
#: never resumes -- its items carry the resumable state -- so it is finished, ``succeeded``.
WORKER_ENDED = "worker ended ({})"
_WORKER_ENDED_WHY = {"window_closed": "window closed", "storage_full": "storage full"}
#: ``end_reason`` of a worker job its workload's decision cancelled (a lower target, a pause, a
#: cancel, or its lease lost) -- not a ``lab cancel`` of the job, which keeps decide()'s reason.
WORKER_STOPPED = "worker stopped by its workload"
#: Draws of a new worker job id before a create gives up (as many as the laptop's submit makes).
WORKER_ID_DRAWS = 16
#: P2-R16: worker jobs of a workload in a row that ended ``failed`` before they ever claimed (a
#: segment the cluster can never run, code that crashes before its first claim) -- "duds" --
#: after which the workload is blocked: no new worker but one probe every BLOCKED_PROBE_S, until
#: a worker claims, or a resume or retry; an item-adding append makes the next probe due at once
#: and clears nothing (P2-R22). In controller memory: a restart re-learns a block in at most this
#: many duds.
BLOCKED_AFTER_DUDS = 2
BLOCKED_PROBE_S = 600.0


@dataclass
class _Duds:
    """One workload's run of duds (P2-R16), in controller memory. ``generation`` is the
    service's (:meth:`WorkloadService.generation`) when last seen: moved, it clears the run.
    ``appends`` is :meth:`WorkloadService.appends` when last seen: moved while blocked, the next
    probe is due at once (P2-R22)."""

    generation: int
    appends: int = 0
    streak: int = 0
    reason: str | None = None  # the last dud's end_reason
    probe_at: datetime | None = None  # while blocked: no worker job is made before this

    @property
    def blocked(self) -> bool:
        return self.streak >= BLOCKED_AFTER_DUDS

    def clear(self, generation: int) -> None:
        self.generation, self.streak, self.reason, self.probe_at = generation, 0, None, None


# ---------------------------------------------------------------- release


class ReleaseResult(NamedTuple):
    outcome: ReleaseOutcome
    detail: str
    #: The delete itself failed -- refused, no answer, an error we can't read -- so the Job object
    #: may still be there; ``False`` once it was accepted or the Job was already gone.
    delete_failed: bool = False


def release_detailed(
    kube: KubeOps,
    job_name: str,
    *,
    wait_s: float = 60.0,
    poll_s: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    lingering: Literal["unknown", "in_progress"] = "unknown",
) -> ReleaseResult:
    """Delete ``job_name`` (foreground), then poll its pods for up to ``wait_s`` until none is left.

    ``confirmed``: the pods are gone (after our delete, or a 404 = already gone). ``failed``: the
    delete was refused definitively (403, or any 4xx but 404/408/429). ``unknown``: everything
    else -- a pod list that errored, a 5xx or no answer, and pods still there after ``wait_s``
    (which a caller that knows they are inside their grace reports as ``lingering``:
    ``in_progress``). A delete that was not accepted never confirms, even with no pods: the Job
    could still make one (``delete_failed`` says so; the controller still lets the segment go
    once that Job shows finished with no live pod -- at once on ``failed``, past the allowance on
    ``unknown`` -- S-1, see :meth:`Controller._release_active`).
    """
    try:
        kube.delete_job(job_name)
        how = "deleted"
    except KubeError as exc:
        if exc.status == 404:
            how = "already gone"
        elif exc.status is not None and 400 <= exc.status < 500 and exc.status not in _RETRYABLE_4XX:
            return ReleaseResult("failed", f"delete of job {job_name} refused: {exc}", True)
        else:
            return ReleaseResult("unknown", f"delete of job {job_name} did not complete: {exc}",
                                 True)
    except Exception as exc:  # noqa: BLE001 — anything we can't read is "unknown", never success
        return ReleaseResult("unknown", f"delete of job {job_name} errored: {_describe(exc)}",
                             True)
    deadline = clock() + max(0.0, wait_s)
    while True:
        try:
            pods = kube.pods_for(job_name)
        except Exception as exc:  # noqa: BLE001
            return ReleaseResult("unknown", f"job {how}; listing its pods errored: {_describe(exc)}")
        if not pods:
            return ReleaseResult("confirmed", f"job {how}; no pods left")
        left = deadline - clock()
        if left <= 0:
            names = ", ".join(sorted(p.name for p in pods)[:5])
            return ReleaseResult(
                lingering, f"job {how}; {len(pods)} pod(s) still present after {wait_s:g}s: {names}"
            )
        sleep(min(max(poll_s, 0.01), left))


def release(
    kube: KubeOps,
    job_name: str,
    *,
    wait_s: float = 60.0,
    poll_s: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> ReleaseOutcome:
    """:func:`release_detailed`'s outcome alone."""
    return release_detailed(
        kube, job_name, wait_s=wait_s, poll_s=poll_s, clock=clock, sleep=sleep
    ).outcome


# ---------------------------------------------------------------- the tick


@dataclass
class TickSummary:
    started: list[str] = field(default_factory=list)  # job ids given a new segment Job
    stopped: list[str] = field(default_factory=list)  # job ids whose segment was told to stop
    finished: list[str] = field(default_factory=list)  # job ids that became terminal
    released: list[str] = field(default_factory=list)  # segment Job names confirmed released
    errors: list[str] = field(default_factory=list)
    removed_uploads: list[str] = field(default_factory=list)  # abandoned bundles removed (M7)
    duration_s: float = 0.0  # Controller.monotonic() across the whole tick

    def busy(self) -> bool:
        return any((self.started, self.stopped, self.finished, self.released, self.errors,
                    self.removed_uploads))


class TickHealth(NamedTuple):
    """The controller's tick-wide failures as ``/healthz`` reports them (F16): how many ticks in a
    row could not read what every start and stop depends on, and the first such error of the last
    tick (``None`` when the last tick was clean). One value, swapped whole, so the HTTP thread
    never reads a count from one tick with the text of another."""

    consecutive_failed_ticks: int = 0
    last_tick_error: str | None = None


def tick_error_text(error: str) -> str:
    """A tick error as ``/healthz`` shows it: likely secrets masked (a proxy URL's userinfo, a
    bearer token in an echoed request), cut to :data:`TICK_ERROR_MAX`."""
    return mask_text(error)[:TICK_ERROR_MAX]


@dataclass
class _Tick:
    """One tick's inputs, shared by the per-job steps."""

    now: datetime
    out: TickSummary
    grace_s: int
    free: int | None
    cancel: set[str] | None  # None: unreadable this tick
    listed: dict[str, list[KJob]] | None  # by job id; None: unreadable this tick
    prev_tick_at: datetime | None = None  # this controller's previous tick; None: its first
    began: float = 0.0  # Controller.monotonic() when the tick began (see Controller._fresh_now)
    #: what is left of this tick's budget for first-release waits (:data:`RELEASE_WAIT_BUDGET_S`)
    release_wait_left: float = 0.0
    attempted: set[str] = field(default_factory=set)  # job ids whose release was tried this tick
    # job ids whose finished segment (no pod left to hold a GPU) awaits its record: kept, not
    # deleted, while the pod log is still the fallback
    awaiting_record: set[str] = field(default_factory=set)
    # job ids whose segment Job create was refused this tick: their waiting_reason says why
    create_refused: set[str] = field(default_factory=set)
    # worker job ids the workload pass put in ``cancel`` (not in the cancel list itself)
    worker_cancel: set[str] = field(default_factory=set)

    def cancelled(self, job_id: str) -> bool:
        return self.cancel is not None and job_id in self.cancel


def checkpoint_ttl_from_setting(raw: str | None) -> float:
    """Days a finished job's checkpoints are kept: ``LAB_OCP_CHECKPOINT_TTL_DAYS`` as setup
    rendered it into the Deployment (``OcpSettings.checkpoint_ttl_days``), else the default. One
    setup would have refused (a hand-edited Deployment) is logged: a number over the cap (``1e9``,
    ``inf``: "keep forever") is clamped to :data:`MAX_CHECKPOINT_TTL_DAYS` -- keeping checkpoints
    longer than asked is the safe direction, deleting them sooner is not (Task 28 m1) -- and
    anything else that is not a number of days >= 0 gets the default."""
    try:
        days = parse_checkpoint_ttl_days(raw)
    except ValueError as exc:
        try:
            over = float((raw or "").strip()) > MAX_CHECKPOINT_TTL_DAYS  # nan compares False
        except ValueError:
            over = False
        use = MAX_CHECKPOINT_TTL_DAYS if over else DEFAULT_CHECKPOINT_TTL_DAYS
        _log({"event": "config", "warning": f"{exc}; using {use:g}"})
        return use
    return DEFAULT_CHECKPOINT_TTL_DAYS if days is None else days


def pod_overrides_from_setting(raw: str | None) -> dict[str, Any]:
    """``LAB_OCP_POD_OVERRIDES`` as setup rendered it, parsed (:func:`parse_pod_overrides`). One
    setup would have refused (a hand-edited Deployment) is logged, and none used: never a crash
    loop over it."""
    try:
        return parse_pod_overrides(raw)
    except ValueError as exc:
        _log({"event": "config", "warning": f"{exc}; using no pod overrides"})
        return {}


class Controller:
    def __init__(
        self,
        store: VolumeStore,
        kube: KubeOps,
        settings: OcpSettings,
        *,
        release_wait_s: float = 10.0,
        release_poll_s: float = 2.0,
        checkpoint_ttl_days: float | None = None,
        workspace_budget_s: float = WORKSPACE_BUDGET_S,
        monotonic: Callable[[], float] = time.monotonic,
        release_budget_s: float = RELEASE_WAIT_BUDGET_S,
        sleep: Callable[[float], None] = time.sleep,
        workloads: WorkloadService | None = None,
    ) -> None:
        self.store = store
        self.kube = kube
        self.settings = settings
        # The first release attempt of a segment waits this long (a finished pod's deletion takes
        # seconds); retries don't wait, so a pod saving inside its grace costs one check a tick.
        self.release_wait_s = release_wait_s
        self.release_poll_s = release_poll_s
        ttl = (checkpoint_ttl_from_setting(settings.checkpoint_ttl_days)
               if checkpoint_ttl_days is None else checkpoint_ttl_days)
        try:
            self.checkpoint_ttl = timedelta(days=ttl)
        except (OverflowError, ValueError) as exc:  # never a crash loop over a TTL (m1)
            _log({"event": "config", "warning": f"checkpoint TTL {ttl!r} days is unusable "
                  f"({type(exc).__name__}); using {DEFAULT_CHECKPOINT_TTL_DAYS:g}"})
            self.checkpoint_ttl = timedelta(days=DEFAULT_CHECKPOINT_TTL_DAYS)
        self.pod_overrides = pod_overrides_from_setting(settings.pod_overrides)
        self.workspace_budget_s = workspace_budget_s
        self.checkpoint_cleanup_budget_s = CHECKPOINT_CLEANUP_BUDGET_S
        self.monotonic = monotonic
        self.release_budget_s = release_budget_s
        self.sleep = sleep
        # Reported by /healthz; and what makes a definitive sighting "consecutive" (_diagnose).
        # In memory only: a restarted controller has not been watching.
        self.last_tick_at: datetime | None = None
        # Reported by /healthz and on a job's record (F16). In memory, like last_tick_at.
        self.tick_health = TickHealth()
        # Tick duration, reported by /healthz (stress-test telemetry). In memory, like the above.
        self.last_tick_duration_s: float | None = None
        self.max_tick_duration_s: float = 0.0
        # Seconds the last tick spent in the two bounded budgets (S-5): finished workspaces'
        # removal and first-release waits (the sleeps only: never the DELETEs or pod listings).
        # None before the first tick; reset when one begins.
        self.max_tick_net_s: float = 0.0
        self.last_tick_workspace_s: float | None = None
        self.last_tick_release_wait_s: float | None = None
        self._tick_workspace_s = 0.0
        self._tick_release_wait_s = 0.0
        # Settled jobs -> when their record was last read (M8). In memory: a restart reads all.
        self._settled: dict[str, datetime] = {}
        # Segment Jobs whose last delete by _release_active got no answer (a 5xx, a timeout):
        # past the allowance only a second one in a row is reported (R10). In memory: a
        # restarted controller retries once more before it reports one.
        self._unanswered: set[str] = set()
        # LAB_OCP_CA_BUNDLE_CONFIGMAP's name when the last read found it absent (m-5); reported
        # by /healthz and on a waiting segment. Unchanged by a read that fails (no news).
        self.ca_bundle_missing: str | None = None
        # The workloads this controller runs (None: none; then nothing below is ever used).
        self.workloads = workloads
        # The schedule as the workload service sees it (P2-R1): (open, seconds left to close -
        # grace, min_slice_s, the monotonic time it was taken), one tuple swapped whole -- the
        # service reads it under a workload's lock, never waiting on the tick.
        self._window: tuple[bool, float | None, float, float] = (False, None, 0.0, 0.0)
        #: The last tick's free-space reading of the volume (:meth:`workload_free_bytes`).
        self._free: int | None = None
        # Worker jobs not yet gone -> (workload id, submitted_at): found once at start
        # (rebuild_workers), kept current as the pass creates workers and sees them go. So
        # telling a worker from any other job never costs a spec read per job per tick.
        self._worker_jobs: dict[str, tuple[str, datetime]] = {}
        # Each workload's live worker jobs, {"running": started, "starting": not yet} and why its
        # items wait on them: the service's status and /healthz read it; a new dict each pass,
        # never mutated in place.
        self._worker_counts: dict[str, WorkerCounts] = {}
        # P2-R16, all in memory: each workload's run of duds; the worker jobs this process saw
        # live (an end is judged once, and only one this process saw happen); and those it saw
        # claim (a worker's first claim clears its workload's run).
        self._duds: dict[str, _Duds] = {}
        self._live_seen: set[str] = set()
        self._claimers: set[str] = set()
        # Jobs whose spec could not be read when the workers were looked for, and that no
        # workload's state names: read again each pass until the spec says whether each is a
        # worker (I1). Only rebuild_workers adds to it -- every worker made later is tracked.
        self._unclassified: set[str] = set()

    # ------------------------------------------------------------------ tick

    def tick(self, now: datetime) -> TickSummary:
        if now.tzinfo is None:
            raise ValueError("tick requires a tz-aware datetime")
        began = self.monotonic()
        self._tick_workspace_s = self._tick_release_wait_s = 0.0
        try:
            out = self._tick(now, began)
        finally:  # a tick that raises is the slowest one a stress run most needs to see
            d = self.monotonic() - began
            self.last_tick_duration_s = d
            self.max_tick_duration_s = max(self.max_tick_duration_s, d)
            self.last_tick_workspace_s = round(self._tick_workspace_s, 3)
            self.last_tick_release_wait_s = round(self._tick_release_wait_s, 3)
            # the tick net of the two bounded budgets (S-5); same restart semantics as the max
            net = max(0.0, d - self._tick_workspace_s - self._tick_release_wait_s)
            self.max_tick_net_s = max(self.max_tick_net_s, net)
        out.duration_s = d
        return out

    def _tick(self, now: datetime, began: float) -> TickSummary:
        out = TickSummary()
        # Tick-wide failures: the reads every start and stop depends on (F16). The first errors
        # of the tick, in this order, and the only ones tick_health counts.
        wide: list[str] = []
        sched_ok, sched = self._read_schedule(wide)
        t = _Tick(
            now=now,
            began=began,
            out=out,
            grace_s=sched.grace_s if sched is not None else self.settings.grace_s,
            free=self._free_bytes(),
            cancel=self._read_cancel(wide),
            listed=self._list_jobs(wide),
            prev_tick_at=self.last_tick_at,
            release_wait_left=self.release_budget_s,
        )
        out.errors.extend(wide)
        self._free = t.free  # what the workload service's claims read (M4)
        self._read_ca_bundle(out)
        decides = sched_ok and t.cancel is not None
        in_window = (self._note_window(sched, t) if self.workloads is not None and sched_ok
                     else False)
        # S-3: from close - grace, the live segments are stopped before the queue is read.
        first, first_specs = (self._close_stops(sched, t) if decides and stops_due(sched, now)
                              else ({}, {}))
        if self.workloads is not None and decides:
            # After the close-time pass, whose stops go out before any other read (P2-R17), and
            # before the queue is read: its cancels reach this tick's decision, and the workers
            # it creates are on the volume before the jobs are listed below. Creates never meet
            # the close pass: both turn on close - grace, from opposite sides.
            self._workload_pass(t, creates=in_window, read=first)
        records: dict[str, JobRecord] = {}
        specs: dict[str, OcpJobSpec] = {}
        known = self.store.job_ids()
        present = set(known)
        self._settled = {j: at for j, at in self._settled.items() if j in present}
        resting: set[str] = set()  # settled, and not read this tick (M8)
        for jid in known:
            if jid in first:  # read, observed and stopped by the close-time pass: not again
                records[jid], specs[jid] = first[jid], first_specs[jid]
            elif self._resting(jid, t):
                resting.add(jid)
            else:
                self._read_job(jid, records, specs, t, report=True)
        if t.listed is not None:
            for jid in sorted(set(t.listed) - set(known)):
                names = ", ".join(k.name for k in t.listed[jid])
                out.errors.append(f"{jid}: lab job(s) {names} have no state on the volume; "
                                  "not touched (see `lab reconcile`)")

        for jid in list(records):
            if jid not in first:
                self._update(records, jid, lambda r: self._observe(r, specs[r.job_id], t), t)

        # A job we can't read whose segment Job is live holds GPUs we can't count: start nothing.
        blind = sorted(
            jid for jid in set(known) - set(records) - resting
            for k in (t.listed or {}).get(jid, []) if k.phase in _MAY_HOLD_GPUS
        )
        if blind:
            out.errors.append(f"starts held: live segment job(s) of unreadable job(s) "
                              f"{', '.join(dict.fromkeys(blind))} hold GPUs that can't be counted")
        if decides:
            self._decide_and_apply(sched, records, specs, t, allow_starts=not blind)
        elif sched_ok:
            out.errors.append("cancel list unreadable: nothing started or stopped this tick")

        for jid in list(records):
            self._update(records, jid, lambda r: self._diagnose(r, specs[r.job_id], t), t)
        self._gc(records, t, known)
        self.tick_health = (
            TickHealth() if not wide else
            TickHealth(self.tick_health.consecutive_failed_ticks + 1, tick_error_text(wide[0])))
        self.last_tick_at = now
        return out

    def tick_stats(self) -> dict[str, float | int | None]:
        """What ``/healthz`` reports about tick cost: last/max duration and the process's peak
        RSS (Linux ``ru_maxrss`` is KiB; omitted where ``resource`` is unavailable)."""
        stats: dict[str, float | int | None] = {
            "last_tick_duration_s": self.last_tick_duration_s,
            "max_tick_duration_s": self.max_tick_duration_s,
            "last_tick_workspace_s": self.last_tick_workspace_s,
            "last_tick_release_wait_s": self.last_tick_release_wait_s,
            "max_tick_net_s": round(self.max_tick_net_s, 3)}
        try:
            import resource

            stats["peak_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
        except ImportError:
            pass
        if self.workloads is not None:  # every workload's live worker jobs, as the last pass saw
            counts = list(self._worker_counts.values())
            stats["workers_running"] = sum(c.get("running", 0) for c in counts)
            stats["workers_starting"] = sum(c.get("starting", 0) for c in counts)
        return stats

    # ------------------------------------------------------------------ workloads

    def workload_window(self) -> tuple[bool, float | None, float]:
        """``(window_open, window_left_s, min_slice_s)`` for the workload service (P2-R1): open
        while a window is open and its ``close - grace`` is ahead; ``left`` is the seconds to
        it. The last schedule read's answer, aged by the time since (a monotonic clock), so it
        closes on time between ticks -- and while the schedule cannot be read. ``(False, None,
        0.0)`` before the first read. Never blocks and takes no lock: the service calls it
        under a workload's lock."""
        is_open, left, min_slice, taken = self._window
        if not is_open or left is None:
            return False, None, min_slice
        left -= max(0.0, self.monotonic() - taken)
        if left <= 0:
            return False, None, min_slice
        return True, left, min_slice

    def workload_free_bytes(self) -> int | None:
        """The volume's free bytes as the last tick read them (``None``: not read yet, or not
        readable). Never blocks: the service's claim reads it under a workload's lock (M4)."""
        return self._free

    def workload_workers(self, wid: str) -> WorkerCounts:
        """``wid``'s live worker jobs as the last pass counted them: ``running`` (a segment
        was created) and ``starting`` (none yet), and ``waiting_reason`` (:meth:`_waiting`).
        Never blocks: the service's status reads it."""
        got = self._worker_counts.get(wid)
        if got is None:
            return {"running": 0, "starting": 0, "waiting_reason": None}
        return {"running": got["running"], "starting": got["starting"],
                "waiting_reason": got["waiting_reason"]}

    def rebuild_workers(self) -> None:
        """Find the worker jobs on the volume that are not gone, and register the live ones
        with the workload service. Run once at start, before the server serves: a worker whose
        call is refused (an unregistered worker id) ends. Reads every job's spec once -- and
        only when a workload is loaded; from then on the pass keeps the set current. A job
        whose spec cannot be read is not dropped (:meth:`_classify`): the pass reads it again."""
        svc = self.workloads
        if svc is None:
            return
        loaded = svc.loaded()
        if not loaded:
            return
        now = _utcnow()
        for jid in self.store.job_ids():
            self._classify(jid, loaded, now, None)
        holders = svc.lease_holders()
        counts: dict[str, WorkerCounts] = {}
        for jid, (wid, _) in sorted(self._worker_jobs.items()):
            try:
                rec = self.store.record(jid)
                started, terminal = rec.segments > 0, rec.state in TERMINAL
                gone = terminal and rec.active_job is None
            except Exception:  # noqa: BLE001 -- unreadable: it may live, so it may call
                started, terminal, gone = True, False, False
            if terminal:
                svc.forget_worker(wid, jid)
            # A gone worker that still holds an open lease stays for the first pass, which
            # sees it gone -- its lease expires at once (P2-R21), not after the restart grace
            # -- and then drops it.
            if gone and jid not in holders.get(wid, ()):
                del self._worker_jobs[jid]
            elif not terminal:
                self._live_seen.add(jid)  # an end from here on is judged (P2-R16)
                c = counts.setdefault(wid, {"running": 0, "starting": 0,
                                            "waiting_reason": None})
                c["running" if started else "starting"] += 1
        self._worker_counts = counts

    def _classify(self, jid: str, loaded: dict[str, WorkloadSpec], now: datetime,
                  t: _Tick | None) -> None:
        """Track and register ``jid`` if it is a worker job of a loaded workload: its spec says
        so -- or, while the spec cannot be read, that workload's own state does (an open lease
        or a fence of ``jid``: only a live worker of it was ever granted one, so ``jid`` holds
        that fence while it may live). Neither: it holds nothing, and stays in
        :attr:`_unclassified`, said in the tick's errors (``t``; the pod log before the first
        tick) and read again next pass, until the spec says what it is or it is removed."""
        svc = self.workloads
        assert svc is not None
        try:
            spec = self.store.spec(jid)
        except Exception as exc:  # noqa: BLE001
            if self._vanished(jid, exc):
                self._unclassified.discard(jid)
                return
            wid = svc.worker_of(jid)
            if wid is None:
                self._unclassified.add(jid)
                why = (f"{jid}: unreadable spec: not known whether it is a workload's worker "
                       f"job (no workload's lease or fence names it); read again next tick: "
                       f"{_describe(exc)}")
                if t is not None:
                    t.out.errors.append(why)
                else:
                    _log({"event": "workers", "warning": why})
                return
            submitted = now  # unknown; it orders only unstarted workers, and this one started
        else:
            wid, submitted = spec.workload_id, spec.submitted_at
        self._unclassified.discard(jid)
        if wid is None or wid not in loaded or jid in self._worker_jobs:
            return
        self._worker_jobs[jid] = (wid, submitted)
        svc.register_worker(wid, jid)  # the pass forgets it again if its record is terminal

    def _note_window(self, sched: Schedule | None, t: _Tick) -> bool:
        """Keep this tick's :meth:`workload_window`; whether a window is open before its
        ``close - grace`` (not :func:`~lab.openshift.decide.stops_due`)."""
        iv = open_interval(sched, t.now) if sched is not None else None
        min_slice = float(sched.min_slice_s) if sched is not None else 0.0
        if sched is not None and iv is not None:
            stop_at = iv.close_at - timedelta(seconds=sched.grace_s)
            if t.now < stop_at:
                self._window = (True, (stop_at - t.now).total_seconds(), min_slice, t.began)
                return True
        self._window = (False, None, min_slice, t.began)
        return False

    def _workload_pass(self, t: _Tick, *, creates: bool,
                       read: dict[str, JobRecord]) -> None:
        """Decide for every loaded workload (:meth:`WorkloadService.tick`) over its worker jobs
        not yet gone, then act on it: cancel ``cancel_workers`` -- into this tick's cancel set,
        so the decision below stops and finishes them as it does a ``lab cancel`` -- and, only
        with ``creates`` (a window open before its ``close - grace``), create ``start_workers``
        new worker jobs, which the same tick's decision may start; a blocked workload gets one
        probe every BLOCKED_PROBE_S instead (:meth:`_note_duds`, P2-R16). Every workload's
        tick shares one verification deadline, VERIFY_BUDGET_S from the first (P2-R26). A worker
        job's record is read here (they are few) unless the close-time pass just read it
        (``read``); a terminal one is forgotten by the service (its calls are refused from then
        on) and dropped once it is gone. One workload's error never stops another. First, the
        jobs whose spec could not be read at start are read again (:meth:`_classify`)."""
        svc = self.workloads
        assert svc is not None and t.cancel is not None
        loaded = svc.loaded()
        if not loaded:  # nothing to decide for: no read, no write (a tick's cost unchanged)
            self._worker_counts = {}
            self._duds = {}
            return
        for jid in sorted(self._unclassified):
            self._classify(jid, loaded, t.now, t)
        seen: dict[str, list[tuple[WorkerView, JobRecord | None]]] = {wid: [] for wid in loaded}
        duds: dict[str, list[str]] = {}  # workload -> the end reasons of its new duds
        claimed: set[str] = set()  # workloads a worker of which claimed for the first time
        gone: list[tuple[str, str]] = []
        for jid, (wid, submitted) in sorted(self._worker_jobs.items()):
            if wid not in loaded:
                continue  # its workload is broken: nothing decides for it
            view, rec = self._worker_view(jid, wid, submitted, t, read.get(jid))
            if view is None or view.terminal:
                svc.forget_worker(wid, jid)
            if view is None or view.gone:
                gone.append((wid, jid))
            if view is None:
                continue
            seen[wid].append((view, rec))
            if jid not in self._claimers and svc.worker_claimed(wid, jid):
                self._claimers.add(jid)
                claimed.add(wid)
            if not view.terminal:
                self._live_seen.add(jid)
            elif jid in self._live_seen:  # it ended since the last pass: judged once
                self._live_seen.discard(jid)
                if (rec is not None and rec.state == JobState.failed
                        and not svc.worker_claimed(wid, jid)):
                    duds.setdefault(wid, []).append(rec.end_reason or "failed")
        counts: dict[str, WorkerCounts] = {}
        # P2-R26: ONE verification deadline for the whole pass, on the service's clock: past
        # it no workload's tick begins a check (the rest waits for the next tick), so the pass
        # verifies for VERIFY_BUDGET_S however many workloads have results due.
        verify_until = svc.monotonic() + VERIFY_BUDGET_S
        for wid, ws in loaded.items():
            run = self._note_duds(wid, duds.get(wid, []), wid in claimed, t)
            live = [(v, r) for v, r in seen[wid] if not v.terminal]
            created = 0
            decision: WorkloadDecision | None = None
            try:
                decision = svc.tick(wid, t.now, [v for v, _ in seen[wid]],
                                    verify_until=verify_until)
            except Exception as exc:  # noqa: BLE001 -- one workload never stops the others
                why = exc.message if isinstance(exc, WorkloadError) else _describe(exc)
                t.out.errors.append(f"workload {wid}: its tick failed: {why}")
            else:
                for jid in decision.cancel_workers:
                    if jid not in t.cancel:
                        t.cancel.add(jid)
                        t.worker_cancel.add(jid)
                created = self._create_workers(
                    wid, ws, decision.start_workers if creates else 0, run, t)
            counts[wid] = {
                "running": sum(1 for v, _ in live if v.started),
                "starting": sum(1 for v, _ in live if not v.started) + created,
                "waiting_reason": _waiting(run, live, created, decision, t.free)}
        for wid, jid in gone:
            self._worker_jobs.pop(jid, None)
            self._live_seen.discard(jid)
            self._claimers.discard(jid)
            svc.drop_worker(wid, jid)
        self._duds = {wid: run for wid, run in self._duds.items() if wid in loaded}
        self._worker_counts = counts

    def _note_duds(self, wid: str, new: list[str], claimed: bool, t: _Tick) -> _Duds:
        """``wid``'s run of duds after this pass (P2-R16): cleared when the service's generation
        moved (a resume, or a retry), lengthened by each new dud (``new``, their end reasons),
        and cleared by a worker's first claim (``claimed``) -- a claim is counted after the duds
        seen with it, so it wins. A run that reaches BLOCKED_AFTER_DUDS blocks the workload: the
        first probe is due BLOCKED_PROBE_S later, and the tick says so. An item-adding append
        to a workload already blocked makes its next probe due now -- one worker, the block
        kept (P2-R22)."""
        svc = self.workloads
        assert svc is not None
        generation, appends = svc.generation(wid), svc.appends(wid)
        run = self._duds.get(wid)
        if run is None:
            run = self._duds[wid] = _Duds(generation, appends)
        if generation != run.generation:
            run.clear(generation)
        if appends != run.appends:
            run.appends = appends
            if run.blocked and run.probe_at is not None and run.probe_at > t.now:
                run.probe_at = t.now
        for why in new:
            run.streak, run.reason = run.streak + 1, why
        if claimed:
            run.clear(generation)
        if run.blocked and run.probe_at is None:
            run.probe_at = t.now + timedelta(seconds=BLOCKED_PROBE_S)
            t.out.errors.append(
                f"workload {wid}: {BLOCKED_PREFIX}{run.reason} -- {run.streak} worker jobs in a "
                f"row ended failed before they claimed; one probe worker every "
                f"{BLOCKED_PROBE_S:g} s until a worker claims (or a resume or retry; an append "
                f"makes the next probe due at once)")
        return run

    def _create_workers(self, wid: str, ws: WorkloadSpec, want: int, run: _Duds,
                        t: _Tick) -> int:
        """Create up to ``want`` worker jobs of ``wid``; blocked, one probe once it is due. How
        many were made (a failed create is said in the tick's errors; the next tick retries)."""
        if run.blocked:
            if want <= 0 or run.probe_at is None or t.now < run.probe_at:
                return 0
            want = 1
        created = 0
        for _ in range(want):
            if self._create_worker(wid, ws, t) is None:
                break
            created += 1
        if run.blocked and created:
            run.probe_at = t.now + timedelta(seconds=BLOCKED_PROBE_S)
        return created

    def _worker_view(self, jid: str, wid: str, submitted: datetime, t: _Tick,
                     rec: JobRecord | None) -> tuple[WorkerView | None, JobRecord | None]:
        """``jid`` as the workload's decision sees it, and its record -- ``rec`` when given
        (read this tick). ``(None, None)`` when its directory was removed (``lab openshift gc``
        removes only a finished job whose release is confirmed: gone). One that cannot be read
        counts as live and started, with no record: it may still run, and hold its group."""
        try:
            rec = rec if rec is not None else self.store.record(jid)
        except Exception as exc:  # noqa: BLE001
            if self._vanished(jid, exc):
                return None, None
            t.out.errors.append(f"{jid}: worker of workload {wid}: unreadable state, counted "
                                f"as a live worker: {_describe(exc)}")
            return WorkerView(jid, True, False, False, submitted), None
        terminal = rec.state in TERMINAL
        return WorkerView(jid, rec.segments > 0, terminal, terminal and rec.active_job is None,
                          submitted), rec

    def _create_worker(self, wid: str, ws: WorkloadSpec, t: _Tick) -> str | None:
        """A new worker job of ``wid``: a job id drawn like the laptop's (its directory made
        exclusively, so no other job's can be taken), the workload's bundle hard-linked in, a
        spec from the workload's -- no run-time cap, a week to start, the worker env (the
        controller's address and the workload's token *file*, never a token) -- then registered
        with the service. ``None`` when it could not be made (said in the tick's errors)."""
        svc = self.workloads
        assert svc is not None
        jid: str | None = None
        try:
            jid = self._new_job_dir(t.now)
            self.store.link_bundle(jid, svc.bundle_path(wid))
            self.store.put_spec(OcpJobSpec(
                job_id=jid, project=ws.project, runs_dir_hash=ws.runs_dir_hash,
                command=ws.command, gpu=ws.gpu, cpus=ws.cpus, memory=ws.memory, timeout_s=None,
                expires_at=t.now + WORKER_EXPIRES, mounts=list(ws.mounts),
                secret_env=list(ws.secret_env), submitted_at=t.now, lab_version=lab.__version__,
                workload_id=wid, env={
                    "LAB_WORKLOAD_ID": wid, "LAB_WORKER_ID": jid,
                    "LAB_CONTROLLER_URL": (f"http://lab-controller.{self.settings.namespace}"
                                           f".svc:{CONTROLLER_PORT}"),
                    "LAB_WORKER_TOKEN_FILE": f"{DATA_MOUNT}/workloads/{wid}/{TOKEN_FILE}",
                    "LAB_SEED": "0", "LAB_RUN_ID": jid}))
        except Exception as exc:  # noqa: BLE001
            t.out.errors.append(f"workload {wid}: could not create a worker job"
                                f"{f' {jid}' if jid else ''}: {_describe(exc)}")
            if jid is None or not self._job_exists(jid):
                if jid is not None:
                    self._discard_job_dir(jid)
                return None
            # its record was written before the error: it is a job, and a worker, after all
        svc.register_worker(wid, jid)
        self._worker_jobs[jid] = (wid, t.now)
        self._live_seen.add(jid)  # it may end before a pass sees it live (P2-R16)
        return jid

    def _new_job_dir(self, now: datetime) -> str:
        """A fresh job id (``YYYYMMDD-HHMMSS-xxxxxx``, as the laptop draws one) whose directory
        this call created: an id already on the volume -- a job, or an upload in progress -- is
        drawn again."""
        stamp = now.astimezone(UTC).strftime("%Y%m%d-%H%M%S")
        for _ in range(WORKER_ID_DRAWS):
            jid = f"{stamp}-{secrets.token_hex(3)}"
            try:
                self.store.job_dir(jid).mkdir(parents=True)
            except FileExistsError:
                continue
            return jid
        raise RuntimeError(f"no unused job id in {WORKER_ID_DRAWS} draws")

    def _job_exists(self, jid: str) -> bool:
        try:
            return (self.store.job_dir(jid) / "state.json").is_file()
        except OSError:
            return True  # cannot tell: never remove what may be a job

    def _discard_job_dir(self, jid: str) -> None:
        """Best effort: the directory of a worker job that was never made (no record)."""
        try:
            shutil.rmtree(self.store.job_dir(jid))
        except OSError:
            pass  # an abandoned upload, which the GC removes in a day if it holds a bundle

    def _resting(self, jid: str, t: _Tick) -> bool:
        """Whether a settled job (:func:`_settled`) can go unread this tick: read within
        :data:`SETTLED_RESCAN` (its checkpoint TTL needs no more), and no lab Job of it is listed
        -- a stray, or a listing that failed, is never left unread."""
        seen = self._settled.get(jid)
        if seen is None or t.now - seen >= SETTLED_RESCAN or t.now < seen:
            return False
        return t.listed is not None and not t.listed.get(jid)

    def _read_job(self, jid: str, records: dict[str, JobRecord], specs: dict[str, OcpJobSpec],
                  t: _Tick, *, report: bool) -> None:
        """Read ``jid``'s record and spec into ``records`` and ``specs``. A job that cannot be
        read is left out -- one unreadable job never stops the others -- and, with ``report``,
        said in the tick's errors, unless `lab openshift gc` removed it under us (gone, not
        broken)."""
        try:
            records[jid], specs[jid] = self.store.record(jid), self.store.spec(jid)
        except Exception as exc:  # noqa: BLE001
            self._settled.pop(jid, None)
            if report and not self._vanished(jid, exc):
                t.out.errors.append(f"{jid}: unreadable state, skipped: {_describe(exc)}")
            return
        if _settled(records[jid]):
            self._settled[jid] = t.now
        else:
            self._settled.pop(jid, None)

    def _close_stops(self, sched: Schedule | None,
                     t: _Tick) -> tuple[dict[str, JobRecord], dict[str, OcpJobSpec]]:
        """The close-time pass (S-3), run first in a tick at or after ``close - grace`` (whenever
        :func:`~lab.openshift.decide.stops_due`): reads only the jobs the Job listing shows
        holding a live segment (a Job pending, running, or past its deadline: one that may hold
        GPUs), observes them, decides over just them and applies that decision's stops -- the
        window's close, a cancel, an expiry (F15) -- and finishes (a cancel's, an expiry's).
        Returns their records and specs, which the full read takes instead of reading them again.

        So the close deletes go out before the queue's reads -- a ``state.json`` stat and two
        reads per job, ~19 s at 2000 jobs on an EFS-like volume -- which the documented bound (a
        tick late, plus a tick's 20 s of shared release waits) does not include. decide() decides
        each stop and finish from its job alone, so these are the ones the full decision would
        make. That decision still runs afterwards over every job, on these records as this pass
        wrote them (one writer, :meth:`_update`): a job stopped here is in ``t.attempted``
        (:meth:`_stop` skips it), one finished here is terminal (:meth:`_finish` skips it).
        Starts and paused reasons weigh the whole queue and are left to it. Without the listing
        the live jobs are unknown: nothing is read here, and the full decision stops them after
        the reads, as before. A job unreadable here is left to the full read, which reports it."""
        records: dict[str, JobRecord] = {}
        specs: dict[str, OcpJobSpec] = {}
        if t.listed is None:
            return records, specs
        for jid in sorted(t.listed):
            if any(k.phase in _MAY_HOLD_GPUS for k in t.listed[jid]):
                self._read_job(jid, records, specs, t, report=False)
        if not records:
            return records, specs
        for jid in list(records):
            self._update(records, jid, lambda r: self._observe(r, specs[r.job_id], t), t)
        self._decide_and_apply(sched, records, specs, t, allow_starts=False, close_pass=True)
        return records, specs

    def _read_ca_bundle(self, out: TickSummary) -> None:
        """Is ``LAB_OCP_CA_BUNDLE_CONFIGMAP`` (when set) still there, with its bundle? Its volume
        is optional (m-5), so a deleted one no longer hangs a pod: this is what says so."""
        name = self.settings.ca_bundle_configmap
        if not name:
            self.ca_bundle_missing = None
            return
        try:
            data = self.kube.read_configmap(name)
        except Exception:  # noqa: BLE001 — no news: keep the last answer
            return
        missing = data is None or not (data.get(CA_BUNDLE_KEY) or "").strip()
        if missing and self.ca_bundle_missing is None:
            out.errors.append(ca_missing_text(name))
        self.ca_bundle_missing = name if missing else None

    def _read_schedule(self, errors: list[str]) -> tuple[bool, Schedule | None]:
        try:
            return True, schedule_from_configmap(self.kube.read_configmap(SCHEDULE_CONFIGMAP) or {})
        except Exception as exc:  # noqa: BLE001
            errors.append(
                f"schedule unreadable: nothing started or stopped this tick: {_describe(exc)}"
            )
            return False, None

    def _read_cancel(self, errors: list[str]) -> set[str] | None:
        try:
            return set(self.kube.read_configmap(CANCEL_CONFIGMAP) or {})
        except Exception as exc:  # noqa: BLE001
            errors.append(f"cancel list unreadable: {_describe(exc)}")
            return None

    def _list_jobs(self, errors: list[str]) -> dict[str, list[KJob]] | None:
        try:
            jobs = self.kube.list_lab_jobs()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"lab jobs unlistable: {_describe(exc)}")
            return None
        by_id: dict[str, list[KJob]] = {}
        for k in jobs:
            by_id.setdefault(k.job_id, []).append(k)
        return by_id

    def _free_bytes(self) -> int | None:
        try:
            return self.store.free_bytes()
        except OSError:
            return None

    def _vanished(self, jid: str, exc: BaseException) -> bool:
        """A job whose directory was removed under this tick (``DELETE /v1/jobs/<id>`` only
        removes finished jobs): the file error is expected, not a failure."""
        return isinstance(exc, FileNotFoundError) and not (
            self.store.job_dir(jid) / "state.json").exists()

    def _update(self, records: dict[str, JobRecord], jid: str,
                step: Callable[[JobRecord], None], t: _Tick) -> None:
        """Run ``step`` on a copy of the record and write it if it changed. If the step raises,
        the job keeps its last written record (re-done next tick) and the error is reported."""
        rec = records.get(jid)
        if rec is None:
            return
        work = rec.model_copy(deep=True)
        try:
            step(work)
            if work != rec:
                self.store.write_record(work)
        except Exception as exc:  # noqa: BLE001 — one job's error never stops the others
            if self._vanished(jid, exc):
                records.pop(jid, None)  # deleted by `lab openshift gc` mid-tick
                return
            t.out.errors.append(f"{jid}: {_describe(exc)}")
            try:  # a step may have saved part of its work (the stop before a delete): use disk
                records[jid] = self.store.record(jid)
            except Exception:  # noqa: BLE001 — keep what we had; the error is reported above
                pass
            return
        records[jid] = work

    # ------------------------------------------------------------------ observe

    def _observe(self, rec: JobRecord, spec: OcpJobSpec, t: _Tick) -> None:
        listed = None if t.listed is None else t.listed.get(rec.job_id, [])
        self._retry_releases(rec, spec, listed or [], t)
        if listed:
            self._adopt_or_release_strays(rec, listed, t)
        if rec.active_job is None:
            return
        phase: JobPhase | None = None
        unreadable = False
        if rec.ingested_segments < rec.segments:
            if listed is not None:
                phase = next((k.phase for k in listed if k.name == rec.active_job), "missing")
            status = self._try_ingest(rec, spec, phase, t, pods_gone=False)
            if status == "waiting" and rec.release_started_at is None:
                # Over, and no pod of it holds a GPU: its Job stays (the pod log is the record's
                # fallback) and the segment stays active, counted toward the cap. A stop already
                # under way carries on below: its delete was sent and the log goes with it.
                t.awaiting_record.add(rec.job_id)
                return
            unreadable = status == "unreadable"
        if (
            rec.ingested_segments >= rec.segments  # over
            or (unreadable and phase is not None and phase not in _STILL_RUNNING)  # over, unread
            or rec.release_started_at is not None  # being stopped
            or rec.state in TERMINAL  # a terminal job never keeps a segment, whatever was lost
        ):
            self._release_active(rec, spec, t)

    def _adopt_or_release_strays(self, rec: JobRecord, listed: list[KJob], t: _Tick) -> None:
        for k in sorted(listed, key=lambda k: k.segment):
            if k.name == rec.active_job:
                continue
            if rec.active_job is None and rec.state not in TERMINAL and k.segment > rec.segments:
                # Created just before a crash (or its create reply was lost): carry on with it.
                rec.segments, rec.active_job, rec.state = k.segment, k.name, JobState.running
                rec.active_started_at = t.now
                rec.started_at = rec.started_at or t.now
                # What it was created with (M5): its close (``window set``'s
                # segments_past_new_close, the release allowance) and its deadline (the no-record
                # evidence that the deadline, not a lost pod, ended it).
                rec.active_close_at = k.close_at
                rec.active_deadline_at = (
                    k.created_at + timedelta(seconds=k.deadline_s)
                    if k.created_at is not None and k.deadline_s is not None else None)
                rec.release_started_at = rec.paused_reason = rec.record_wait_since = None
                t.out.errors.append(f"{rec.job_id}: adopted segment job {k.name}, which was "
                                    "created but never recorded")
                continue
            if any(g.segment == k.segment for g in rec.gpu_release):
                # Released, the object just finishing its foreground deletion; or its release is
                # not confirmed yet, which _retry_releases retries: not a stray either way.
                continue
            res = release_detailed(self.kube, k.name, wait_s=0.0)
            t.out.errors.append(f"{rec.job_id}: released stray segment job {k.name}: "
                                f"{res.outcome} ({res.detail})")
            self._record_release(rec, k.segment, k.name, res, t)
            if res.outcome == "confirmed":
                t.out.released.append(k.name)

    def _retry_releases(self, rec: JobRecord, spec: OcpJobSpec, listed: list[KJob],
                        t: _Tick) -> None:
        """Retry every unconfirmed release of a segment the job no longer holds -- one let go
        while its delete was refused, its Job finished with no live pod (S-1), or a stray's --
        whether its Job is still listed or gone. A retry that reads a 404 with no pods confirms
        it in place; so does one whose delete is still refused (RBAC answers 403 for a Job that
        no longer exists) once nothing of the Job is left (:meth:`_nothing_left`, which
        :meth:`_release_active` uses too): so it confirms once the Job's TTL removes it, an hour
        after it finished, whatever the cause. The active segment's is
        :meth:`_release_active`'s."""
        for g in list(rec.gpu_release):
            if g.outcome == "confirmed" or (rec.active_job is not None
                                            and g.segment == rec.segments):
                continue
            name = next((k.name for k in listed if k.segment == g.segment), None)
            if name is None:
                try:
                    name = segment_job_name(rec.job_id, g.segment, spec.project)
                except ValueError:
                    continue  # no Job could have had this name
            res = release_detailed(self.kube, name, wait_s=0.0)
            if res.outcome != "confirmed" and res.delete_failed:
                res = self._nothing_left(res, name, g.segment, listed, t)
            if self._record_release(rec, g.segment, name, res, t) and res.outcome == "confirmed":
                t.out.released.append(name)

    def _nothing_left(self, res: ReleaseResult, name: str, segment: int, listed: list[KJob],
                      t: _Tick) -> ReleaseResult:
        """``confirmed`` when this tick's listing of the lab's Jobs succeeded without ``name``'s
        segment and ``name`` has no pods -- nothing of it exists, so whatever refused its delete
        no longer matters; ``res`` otherwise, and whenever either cannot be read."""
        if t.listed is None or any(k.segment == segment for k in listed):
            return res
        try:
            pods = self.kube.pods_for(name)
        except Exception:  # noqa: BLE001 — cannot tell: keep the unconfirmed outcome
            return res
        if pods:
            return res
        return ReleaseResult("confirmed", f"{res.detail}; but the Job is no longer listed and "
                                          "has no pods, so nothing of it is left")

    def _try_ingest(self, rec: JobRecord, spec: OcpJobSpec, phase: JobPhase | None, t: _Tick,
                    *, pods_gone: bool) -> Literal["done", "pending", "waiting", "unreadable"]:
        """Apply the active segment's outcome if it is over. Its record decides. With no record
        readable, it is over only once the Job has ended and no pod of it can still write one;
        then it is ``waiting`` for :data:`RECORD_GRACE_S` from the first sight, after which the
        pod log's copy of the record decides, else the Job's end. Never raises for a read it
        can't make: the release must not depend on it.

        Every ``pending`` answer forgets ``record_wait_since``: the grace is from a sight of the
        segment over *that lasted*, so one anomalous tick cannot leave a stale first sight that a
        later end would be judged by at once."""
        try:
            seg = self._segment_record(rec.job_id, rec.segments)
        except OSError as exc:
            t.out.errors.append(f"{rec.job_id}: segments.jsonl unreadable, its outcome waits: "
                                f"{_describe(exc)}")
            return "unreadable"
        if seg is not None:
            self._apply_record(rec, spec, seg, t)
            return "done"
        pods: list[KPod] = []  # how its pods ended, when they are still there to say (F12)
        if pods_gone:
            phase = "missing"  # we deleted it and its pods are gone
        elif phase is None or phase in _STILL_RUNNING:
            rec.record_wait_since = None
            return "pending"
        else:
            assert rec.active_job is not None
            try:
                pods = self.kube.pods_for(rec.active_job)
            except Exception as exc:  # noqa: BLE001
                t.out.errors.append(f"{rec.job_id}: could not check the pods of "
                                    f"{rec.active_job}: {_describe(exc)}")
                rec.record_wait_since = None
                return "pending"
            if any(p.phase in _STILL_RUNNING for p in pods):
                rec.record_wait_since = None
                return "pending"  # terminating, e.g. saving after DeadlineExceeded
        # Over, and nothing readable says how: the volume may not show the record yet.
        if rec.record_wait_since is None or rec.record_wait_since > t.now:
            rec.record_wait_since = t.now
        if t.now - rec.record_wait_since < timedelta(seconds=RECORD_GRACE_S):
            return "waiting"
        if not pods_gone:
            logged = self._record_from_log(rec, t)
            if logged is not None:
                self._apply_record(rec, spec, logged, t)
                return "done"
        self._apply_no_record(rec, spec, phase, t, pods)
        return "done"

    def _record_from_log(self, rec: JobRecord, t: _Tick) -> dict[str, Any] | None:
        """The active segment's record from its Job's pod log, once the volume has not shown it
        for the whole grace (said in the tick's errors: the volume failed us)."""
        assert rec.active_job is not None
        try:
            seg = self.kube.segment_record_from_log(rec.active_job, rec.segments)
        except Exception as exc:  # noqa: BLE001 — never raises by contract; a breach is no record
            t.out.errors.append(f"{rec.job_id}: could not read the pod log of {rec.active_job}: "
                                f"{_describe(exc)}")
            return None
        if not isinstance(seg, dict) or type(seg.get("segment")) is not int or (
            seg["segment"] != rec.segments
        ):
            return None
        t.out.errors.append(
            f"{rec.job_id}: segment {rec.segments}'s record was not readable on the volume after "
            f"{RECORD_GRACE_S:g}s; taken from the pod log of {rec.active_job}"
        )
        return seg

    def _segment_record(self, job_id: str, segment: int) -> dict[str, Any] | None:
        found = None
        for line in self.store.segments(job_id):
            if line.get("segment") == segment:
                found = line  # the last one wins
        return found

    def _apply_record(self, rec: JobRecord, spec: OcpJobSpec, seg: dict[str, Any],
                      t: _Tick) -> None:
        rec.ingested_segments = rec.segments
        rec.record_wait_since = None
        started, ended = _when(seg.get("started_at")), _when(seg.get("ended_at"))
        if started is not None and ended is not None and ended > started:
            rec.gpu_seconds += (ended - started).total_seconds() * spec.gpu.count
        rec.run_seconds += _seconds(seg.get("run_seconds"))
        rec.ever_saved = rec.ever_saved or seg.get("saved_checkpoint") is True
        ckpt = seg.get("checkpoint_bytes")
        if isinstance(ckpt, int) and not isinstance(ckpt, bool) and ckpt >= 0:
            rec.last_checkpoint_bytes = ckpt
        outcome = seg.get("outcome")
        disk_full = seg.get("disk_full") is True
        rc = seg.get("exit_code")
        rc = rc if isinstance(rc, int) and not isinstance(rc, bool) else None
        if (
            outcome == "paused"
            and not rec.ever_saved
            and not disk_full  # failing because the disk filled is not failing to save
            and seg.get("entry_started_at") is not None  # stopped before it ran: no chance to save
        ):
            rec.unsaved_pauses += 1
        if rec.state in TERMINAL:
            return  # e.g. cancelled while this segment was stopping: accounting only
        end = ended or t.now
        if outcome == "paused":
            rec.state = JobState.paused
            rec.paused_reason = "storage_full" if disk_full else "window_closed"
        elif outcome == "finished" and rc == 0:
            self._terminal(rec, JobState.succeeded, "completed", t, ended_at=end, exit_code=0)
        elif outcome == "finished" and seg.get("oom_killed") is True:  # the cgroup said so
            self._terminal(rec, JobState.failed, _oom_reason(spec, rec.segments), t,
                           ended_at=end, exit_code=rc if rc is not None else OOM_EXIT_CODE)
        elif outcome == "finished":
            self._terminal(rec, JobState.failed, f"exit code {rc}", t, ended_at=end, exit_code=rc)
        elif outcome == "timed_out":
            self._terminal(rec, JobState.timed_out, _timeout_reason(spec.timeout_s), t,
                           ended_at=end, exit_code=TIMEOUT_EXIT_CODE)
        elif outcome == "setup_failed":
            self._terminal(rec, JobState.failed, "setup failed (see the job's logs)", t,
                           ended_at=end, exit_code=rc)
        else:
            self._terminal(rec, JobState.failed, f"unrecognised segment outcome {outcome!r}", t,
                           ended_at=end, exit_code=rc)

    def _apply_no_record(self, rec: JobRecord, spec: OcpJobSpec, phase: JobPhase, t: _Tick,
                         pods: list[KPod]) -> None:
        """The segment is over and no record of it was found, judged as of when it was first
        seen over (the grace in between is ours, not the job's). No record is no evidence about
        saving, so none of these pauses counts toward the runaway guard. A stop (ours, the
        deadline, a cancel) comes first; otherwise the pods' own terminated reason is named --
        an OOM kill (which on cgroup v2 takes the wrapper too, so no record) as "out of
        memory" (F12)."""
        seen = rec.record_wait_since or t.now
        rec.ingested_segments = rec.segments
        rec.record_wait_since = None
        if rec.state in TERMINAL:
            return
        if (
            phase == "deadline_exceeded"
            or rec.release_started_at is not None  # we stopped it (e.g. a Pending pod at close)
            # at/after its deadline it was ended for the window, whatever the Job reads now
            # (e.g. removed by ttlSecondsAfterFinished while the controller was down)
            or (rec.active_deadline_at is not None and seen >= rec.active_deadline_at)
            or t.cancelled(rec.job_id)
        ):
            rec.state, rec.paused_reason = JobState.paused, "window_closed"
        elif t.free is not None and t.free < DISK_FULL_BELOW_BYTES:
            rec.state, rec.paused_reason = JobState.paused, "storage_full"  # the record was lost
        elif (oom := next((p for p in pods if p.reason == OOM_KILLED), None)) is not None:
            self._terminal(rec, JobState.failed, _oom_reason(spec, rec.segments), t,
                           ended_at=seen, exit_code=oom.exit_code or OOM_EXIT_CODE)
        else:
            notes = ["no segment record"] if phase == "succeeded" else []
            ended = next((p for p in pods if p.reason), None)
            if ended is not None and ended.reason:
                notes.append(ended.reason if ended.exit_code is None
                             else f"{ended.reason}, exit {ended.exit_code}")
            what = f"{phase} ({'; '.join(notes)})" if notes else phase
            self._terminal(rec, JobState.failed, f"pod lost: {what}", t, ended_at=seen,
                           exit_code=ended.exit_code if ended is not None and ended.exit_code
                           else None)  # a 0 on a failed job would only mislead

    def _terminal(self, rec: JobRecord, state: JobState, reason: str, t: _Tick, *,
                  ended_at: datetime | None = None, exit_code: int | None = None) -> None:
        rec.state, rec.end_reason, rec.paused_reason = state, reason, None
        rec.ended_at = ended_at or t.now
        rec.terminal_at = t.now
        if exit_code is not None:
            rec.exit_code = exit_code
        t.out.finished.append(rec.job_id)

    # ------------------------------------------------------------------ release

    def _release_active(self, rec: JobRecord, spec: OcpJobSpec, t: _Tick) -> None:
        name, segment = rec.active_job, rec.segments
        assert name is not None
        t.attempted.add(rec.job_id)
        first = rec.release_started_at is None
        if first:
            rec.release_started_at = t.now
            try:  # the evidence that *we* ended it, saved before the delete it explains
                self.store.write_record(rec)
            except Exception as exc:  # noqa: BLE001 — the GPU comes first: delete anyway
                t.out.errors.append(f"{rec.job_id}: could not save the stop of {name} before "
                                    f"deleting it (deleting anyway): {_describe(exc)}")
        # Only a first release waits, and all of a tick's first releases share one budget
        # (M6): N segments still saving at a close no longer push the last delete N x 10 s late.
        # A release cut short reads `unknown` inside its grace and is retried next tick.
        wait = min(self.release_wait_s, t.release_wait_left) if first else 0.0
        began = self.monotonic()

        def waiting(seconds: float) -> None:
            # What /healthz reports as the budget's time is only this waiting: the DELETE and
            # the pod listings are the tick's own work (and a retry, which never waits, makes
            # them too), so they stay in the tick a stress run judges net of the budget.
            before = self.monotonic()
            self.sleep(seconds)
            self._tick_release_wait_s += max(0.0, self.monotonic() - before)

        res = release_detailed(self.kube, name, wait_s=max(0.0, wait),
                               poll_s=self.release_poll_s, clock=self.monotonic, sleep=waiting)
        # The budget itself is charged the whole call, so the close's last delete stays within
        # it (M6) however slow the API is.
        t.release_wait_left -= max(0.0, self.monotonic() - began)
        if res.outcome != "confirmed" and res.delete_failed:
            # A delete that was refused or got no answer still confirms when nothing of the Job
            # is left (gone from this tick's listing, no pods): RBAC answers 403 for a Job that
            # is gone, and a 5xx on the last tick of a long grace must not read as a leak.
            res = self._nothing_left(res, name, segment, (t.listed or {}).get(rec.job_id, []), t)
        unanswered = res.outcome == "unknown" and res.delete_failed
        again = unanswered and name in self._unanswered
        if unanswered:
            self._unanswered.add(name)
        else:
            self._unanswered.discard(name)
        if res.outcome == "confirmed":
            if self._record_release(rec, segment, name, res, t):
                t.out.released.append(name)  # once: a retry while the record is awaited is quiet
            self._let_go(rec, spec, segment, t)
            return
        if res.outcome == "unknown" and (t.now < self._release_allowance_end(rec, t)
                                         or (unanswered and not again)):
            # The pod is still inside its grace, or the delete got no answer (a 5xx, a timeout):
            # a release in progress, not a problem. Every segment end deletes a finished Job, so
            # a transient error here is common -- it is retried next tick and raises no alarm
            # unless it outlasts the allowance (R10); and one alone past the allowance (it may
            # land on the allowance's last tick) is retried once more before it is reported.
            return
        finished = self._finished_with_no_live_pod(rec, name, t) if res.delete_failed else None
        if finished is not None:
            # S-1: the delete was refused (or got no answer for the whole allowance), so the Job
            # object lingers and the release stays unconfirmed (the alarm). But that Job makes no
            # new pod and none of its pods is pending or running: nothing of it can hold a GPU,
            # and nothing is saving inside a grace, so it is recorded now and the segment let go
            # -- its model's queue moves on instead of waiting for the Job's TTL.
            # _retry_releases keeps retrying the delete.
            self._record_release(rec, segment, name, res, t, note=gpus_free_text(finished))
            self._unanswered.discard(name)  # let go: _retry_releases retries it from here on
            self._let_go(rec, spec, segment, t, finished=finished)
            return
        self._record_release(rec, segment, name, res, t)

    def _let_go(self, rec: JobRecord, spec: OcpJobSpec, segment: int, t: _Tick, *,
                finished: JobPhase | None = None) -> None:
        """The segment holds no GPU any more: its pods are confirmed gone, or (``finished``, S-1)
        its Job is finished with no pod pending or running. Once its outcome is ingested the job
        forgets it, and it no longer counts toward its model's cap; until then it stays active."""
        if rec.ingested_segments < segment:
            status = (self._try_ingest(rec, spec, "missing", t, pods_gone=True) if finished is None
                      else self._try_ingest(rec, spec, finished, t, pods_gone=False))
            if status != "done":
                return  # the GPUs are free; the segment stays active until its record is read
        rec.active_job = rec.active_started_at = rec.active_close_at = None
        rec.active_deadline_at = rec.release_started_at = rec.record_wait_since = None

    def _finished_with_no_live_pod(self, rec: JobRecord, name: str, t: _Tick) -> JobPhase | None:
        """``name``'s phase when it is listed this tick as finished (:data:`_FINISHED`: it makes
        no new pod) and none of its pods is pending or running -- a Completed or Failed pod holds
        no GPU, one in an unknown phase reads as running. ``None`` otherwise, and whenever either
        cannot be read: the segment then keeps its slot."""
        if t.listed is None:
            return None
        k = next((k for k in t.listed.get(rec.job_id, []) if k.name == name), None)
        if k is None or k.phase not in _FINISHED:
            return None
        try:
            pods = self.kube.pods_for(name)
        except Exception:  # noqa: BLE001 — cannot tell: it may still hold them
            return None
        return None if any(p.phase in _STILL_RUNNING for p in pods) else k.phase

    def _release_allowance_end(self, rec: JobRecord, t: _Tick) -> datetime:
        """When a deleted pod must be gone by: its grace after the first delete, but never past
        the window's close (the wrapper and ``activeDeadlineSeconds`` end it by then)."""
        assert rec.release_started_at is not None
        end = rec.release_started_at + timedelta(seconds=t.grace_s)
        if rec.active_close_at is not None:
            end = min(end, rec.active_close_at)
        return end + timedelta(seconds=RELEASE_SLACK_S)

    def _record_release(self, rec: JobRecord, segment: int, job_name: str, res: ReleaseResult,
                        t: _Tick, *, note: str | None = None) -> bool:
        """One :class:`GpuRelease` per segment: appended once, upgraded in place by a retry.
        A new or changed non-confirmed outcome raises a Kubernetes Event on the Job. ``failed``
        is never downgraded: a retry that gets no answer says nothing new about a refusal, so
        the entry, its note and the one Event stand (only ``confirmed`` replaces it). ``note``
        (S-1: why an unconfirmed segment was let go) follows the detail; an entry that already
        has this outcome gains it with no second Event, and one whose unconfirmed outcome changes
        carries it forward. Returns whether the entry is new or its outcome changed."""
        idx = next((i for i, g in enumerate(rec.gpu_release) if g.segment == segment), None)
        detail = res.detail if note is None else f"{res.detail}; {note}"
        outcome = res.outcome
        if idx is None:
            changed = True
            rec.gpu_release.append(
                GpuRelease(segment=segment, at=t.now, outcome=outcome, detail=detail)
            )
        else:
            old = rec.gpu_release[idx]
            if old.outcome == "failed" and outcome != "confirmed":
                outcome = "failed"
            changed = old.outcome != outcome
            if changed:
                if outcome == "confirmed":
                    detail = (f"{detail}; confirmed after an unconfirmed release "
                              f"({old.outcome} at {old.at.isoformat()}: {old.detail})")
                elif (kept := note or _gpus_free_note(old.detail)) and kept not in detail:
                    detail = f"{detail}; {kept}"
                rec.gpu_release[idx] = GpuRelease(
                    segment=segment, at=t.now, outcome=outcome, detail=detail
                )
            elif note is not None and note not in (old.detail or ""):
                kept_detail = (detail if res.outcome == old.outcome
                               else "; ".join(d for d in (old.detail, note) if d))
                rec.gpu_release[idx] = old.model_copy(update={"detail": kept_detail})
        if outcome == "confirmed":
            return changed
        t.out.errors.append(f"{rec.job_id}: GPU release of {job_name} unconfirmed "
                            f"({res.outcome}): {detail}")
        if changed:
            listed = (t.listed or {}).get(rec.job_id, [])
            uid = next((k.uid for k in listed if k.name == job_name), None)
            try:
                self.kube.emit_event(
                    job_name, UNCONFIRMED_EVENT,
                    f"segment {segment}: GPU release {outcome}: {detail}", uid=uid,
                )
            except Exception as exc:  # noqa: BLE001 — the record above is what matters
                t.out.errors.append(f"{rec.job_id}: could not emit {UNCONFIRMED_EVENT} on "
                                    f"{job_name}: {_describe(exc)}")
        return changed

    # ------------------------------------------------------------------ decide and apply

    def _decide_and_apply(self, sched: Schedule | None, records: dict[str, JobRecord],
                          specs: dict[str, OcpJobSpec], t: _Tick, *, allow_starts: bool,
                          close_pass: bool = False) -> None:
        """Decide over ``records`` and apply it. The ``close_pass`` (:meth:`_close_stops`)
        applies only the stops and finishes: no start, no paused reason.

        A worker job never resumes (its items carry the resumable state): one whose segment
        ended without finishing (``paused``: a window's close, a full volume) is finished
        first, ``succeeded``, so decide() never makes it a start candidate; its workload starts
        a new worker if it needs one. A cancelled one is decide()'s, as any cancelled job."""
        for jid in [j for j, r in records.items()
                    if r.state == JobState.paused and specs[j].workload_id is not None
                    and not t.cancelled(j)]:
            ended = Finish(jid, JobState.succeeded,
                           WORKER_ENDED.format(_worker_ended_why(records[jid].paused_reason)))
            self._update(records, jid, functools.partial(self._finish, action=ended, t=t), t)
        views: list[JobView] = []
        for jid, rec in records.items():
            spec = specs[jid]
            terminal = rec.state in TERMINAL
            if terminal and rec.active_job is None:
                continue
            views.append(JobView(
                job_id=jid,
                # A terminal job whose pods are not confirmed gone still holds GPUs: it counts
                # toward the cap as a running one, and decide() is never asked to act on it.
                state=JobState.running if terminal else rec.state,
                cap_key=spec.gpu.cap_key,
                gpu_count=spec.gpu.count,
                submitted_at=spec.submitted_at,
                active=rec.active_job is not None,
                timeout_remaining_s=(
                    None if spec.timeout_s is None else spec.timeout_s - rec.run_seconds
                ),
                expires_at=spec.expires_at,
                unsaved_pauses=rec.unsaved_pauses,
                last_checkpoint_bytes=rec.last_checkpoint_bytes,
                cancel_requested=not terminal and t.cancelled(jid),
                timeout_s=spec.timeout_s,
                segment_started=not self._never_ran(rec, spec, t),
            ))
        decision = decide(sched, t.now, views, free_bytes=t.free)
        iv = open_interval(sched, t.now) if sched is not None and not close_pass else None
        for action in decision.actions:
            jid = action.job_id
            if isinstance(action, Start):
                if not allow_starts or close_pass or sched is None or iv is None:
                    continue
                s, i, a = sched, iv, action
                self._update(records, jid, lambda r: self._start(r, specs[r.job_id], a, s, i, t), t)
            elif isinstance(action, Stop):
                self._update(records, jid, lambda r: self._stop(r, specs[r.job_id], t), t)
            elif isinstance(action, Finish):
                f = action
                self._update(records, jid, lambda r: self._finish(r, f, t), t)
        if close_pass:
            return  # the paused reasons weigh the whole queue: the full decision's
        for jid, reason in decision.paused_reasons.items():
            self._update(records, jid, functools.partial(_set_paused_reason, reason=reason), t)

    def _never_ran(self, rec: JobRecord, spec: OcpJobSpec, t: _Tick) -> bool:
        """Whether the active segment of a job past its ``--expires`` provably never ran (F15):
        its Job is listed this tick with no ready pod, and none of its pods has left ``Pending``
        (or it has none: the namespace quota refused it). decide() then stops it and fails the
        job, instead of letting it hold its cap slot until the Job's deadline. Anything
        unreadable counts as "may have run" -- today's rule, the slice waited out: a segment that
        ran may be saving, or have finished, its work.

        Cost: one pod listing a tick for each expired, non-terminal, not-cancelled job (decide()
        cancels a cancelled one whatever this says) with no stop under way whose Job is listed
        without a ready pod. Usually that is one tick: the answer is "never ran" and the job is
        stopped. A segment one of whose pods did run but whose Job reads that way again (its
        node gone NotReady) is listed every tick until its slice ends."""
        name = rec.active_job
        if (name is None or rec.state in TERMINAL or t.now < spec.expires_at
                or rec.release_started_at is not None or t.listed is None
                or t.cancelled(rec.job_id)):
            return False
        if next((k.phase for k in t.listed.get(rec.job_id, []) if k.name == name), None) != "pending":
            return False
        try:
            pods = self.kube.pods_for(name)
        except Exception as exc:  # noqa: BLE001 — unknown: today's rule
            t.out.errors.append(f"{rec.job_id}: could not check whether {name} ever ran: "
                                f"{_describe(exc)}")
            return False
        return all(p.phase == "pending" for p in pods)

    def _fresh_now(self, t: _Tick) -> datetime:
        """Now, read again: the tick's ``now`` plus the time the tick has taken so far (a
        monotonic clock, so a wall-clock step cannot make it run backwards)."""
        return t.now + timedelta(seconds=max(0.0, self.monotonic() - t.began))

    def _start(self, rec: JobRecord, spec: OcpJobSpec, action: Start, sched: Schedule,
               iv: Interval, t: _Tick) -> None:
        """Create the next segment Job. decide() judged the slice at the tick's start; a tick
        slowed by a stalled call reaches here later, so the clock is read again right before
        the create (I2): a slice no longer there is left for the next tick, and the deadline is
        the stop instant (``close - grace``) minus *that* now -- never decide()'s, which a slow
        tick would carry past ``close - grace``. ``action.deadline_s`` is not used."""
        if rec.state in TERMINAL or rec.active_job is not None:
            return
        # Never reuse a segment number a lost run already recorded: its record would read as ours.
        recorded = max((int(s["segment"]) for s in self.store.segments(rec.job_id)), default=0)
        segment = max(rec.segments, recorded) + 1
        remaining = None if spec.timeout_s is None else int(max(0.0, spec.timeout_s - rec.run_seconds))
        # The schedule's grace is the one decide() stopped at: the pod's must be the same.
        settings = self.settings.model_copy(update={"grace_s": sched.grace_s})
        stop_at = iv.close_at - timedelta(seconds=sched.grace_s)
        fresh = self._fresh_now(t)
        if (iv.close_at - fresh).total_seconds() < sched.min_slice_s:
            return  # the slice went while this tick ran: nothing starts short
        deadline_s = int((stop_at - fresh).total_seconds())
        try:
            manifest = segment_job(spec, segment, deadline_s, iv.close_at, remaining, settings,
                                   overrides=self.pod_overrides)
        except ValueError as exc:  # the spec can never render: waiting would not help
            self._terminal(rec, JobState.failed, f"cannot render the segment job: {exc}", t)
            return
        name = str(manifest["metadata"]["name"])
        try:
            self.kube.create_job(manifest)
        except KubeError as exc:
            if exc.status != 409:
                self._create_refused(rec, exc, t)
                return
            # It exists: we created it and lost the reply, or died before recording it.
        _clear_waiting(rec)
        rec.segments, rec.active_job, rec.state = segment, name, JobState.running
        rec.active_started_at = fresh
        rec.active_close_at = iv.close_at
        rec.active_deadline_at = fresh + timedelta(seconds=deadline_s)
        rec.started_at = rec.started_at or fresh
        rec.release_started_at = rec.paused_reason = rec.record_wait_since = None
        t.out.started.append(rec.job_id)

    def _create_refused(self, rec: JobRecord, exc: KubeError, t: _Tick) -> None:
        """The segment Job was refused (I5). Said at once as ``waiting_reason`` (``lab
        status``), never only in the controller's log. A definitive refusal -- a 4xx but
        401/408/429 that is not a quota's: an admission webhook, RBAC, an invalid object; or a
        request the client itself refused to send (``the request was invalid``, F13) -- seen on
        :data:`DEFINITIVE_SIGHTINGS` consecutive ticks (the rule of :meth:`_diagnose`) fails the
        job with it. Anything else is waited out with the reason shown, uncounted: a 5xx or no
        answer, throttling, and a quota that is full *now* (the namespace's Job count frees as
        other Jobs end: failing the job on it would record an outcome that is not true)."""
        if exc.invalid:
            what = "the request was invalid"
        else:
            what = f"{exc.status} {exc.reason}".strip() if exc.status is not None else "no answer"
        quota = None if exc.invalid else _quota_summary(exc.message)
        # A quota that is full *now* passes; one whose hard limit is below the request does not.
        over_hard = quota is not None and bool(quota_over_hard(exc.message))
        definitive = exc.invalid or (exc.status is not None and 400 <= exc.status < 500
                                     and exc.status not in _PASSING_CREATE_4XX
                                     and (quota is None or over_hard))
        text = (f"{CREATE_REFUSED}: {what}: {NEVER_FITS_HINTS['quota']}: {quota}" if over_hard
                else f"{CREATE_REFUSED}: {what}: {exc.message}")
        t.out.errors.append(f"{rec.job_id}: {text}")
        t.create_refused.add(rec.job_id)
        if not definitive:
            _clear_waiting(rec)
            why = quota or f"{what}: {exc.message}"
            rec.waiting_reason = f"{CREATE_REFUSED} (retrying): {why}"[:WAITING_REASON_MAX]
            return
        previous, last = rec.waiting_reason, rec.definitive_seen_at
        consecutive = (
            previous is not None and previous.startswith(f"{CREATE_REFUSED}: {what}:")
            and last is not None and t.prev_tick_at is not None and last == t.prev_tick_at
        )
        rec.definitive_sightings = rec.definitive_sightings + 1 if consecutive else 1
        rec.definitive_seen_at = t.now
        rec.waiting_reason = text[:WAITING_REASON_MAX]
        if rec.definitive_sightings >= DEFINITIVE_SIGHTINGS:
            self._terminal(rec, JobState.failed, text[:WAITING_REASON_MAX], t)
            _clear_waiting(rec)

    def _stop(self, rec: JobRecord, spec: OcpJobSpec, t: _Tick) -> None:
        if rec.active_job is None or rec.job_id in t.attempted:
            return  # nothing running, or this tick already (re)tried its release
        if rec.job_id in t.awaiting_record:
            return  # finished: nothing holds a GPU, and its Job is kept for the pod log
        t.out.stopped.append(rec.job_id)
        self._release_active(rec, spec, t)

    def _finish(self, rec: JobRecord, action: Finish, t: _Tick) -> None:
        if rec.state not in TERMINAL:
            reason = action.reason
            if action.state == JobState.cancelled and rec.job_id in t.worker_cancel:
                reason = WORKER_STOPPED  # its workload's decision, not a person's cancel
            self._terminal(rec, action.state, reason, t)

    # ------------------------------------------------------------------ diagnose

    def _diagnose(self, rec: JobRecord, spec: OcpJobSpec, t: _Tick) -> None:
        """Set ``waiting_reason``: why the active segment has no running pod (R31b). Asked only
        of a segment whose Job is listed without a ready pod; cleared once it runs, is being
        stopped, or ends. Runs after this tick's decisions, so it sees the record they left. A
        question that cannot be answered keeps the last answer (no news), and never raises.

        A *definitive* issue (:attr:`PodIssue.definitive`) seen on :data:`DEFINITIVE_SIGHTINGS`
        consecutive ticks stops the segment and fails the job with it: such a pod would hold its
        GPUs for nothing until the window closes. Fewer is not enough: a Secret created just
        after the submit reaches the kubelet on one of its retries, which can lag. The count is
        kept in the record with the tick of the last sighting (``definitive_sightings`` /
        ``definitive_seen_at``). A sighting is consecutive when the last one was on *this
        controller's previous tick* (:attr:`Controller.last_tick_at`, kept in memory) -- however
        long that tick took. Anything else starts the count again: a tick in between that could
        not ask, another reason, or a restart (a restarted controller has no previous tick, so a
        count saved before it is never taken for one it watched)."""
        name = rec.active_job
        if rec.job_id in t.create_refused:
            return  # this tick's create was refused: _create_refused said why
        if name is None or rec.state in TERMINAL or rec.release_started_at is not None:
            _clear_waiting(rec)
            return
        if t.listed is None:
            return  # the Jobs could not be listed this tick
        listed = next((k for k in t.listed.get(rec.job_id, []) if k.name == name), None)
        if listed is not None and listed.suspended:
            # Held by an admission controller (Kueue): no pod exists to ask about. It waits like
            # any waiting segment -- holding its place under the cap -- and says why.
            _clear_waiting(rec)
            queue = listed.labels.get(KUEUE_QUEUE_LABEL)
            rec.waiting_reason = (f"{SUSPENDED}: waiting for its queue {queue!r} to admit it"
                                  if queue else f"{SUSPENDED}: {SUSPENDED_HINT}")
            return
        phase = listed.phase if listed is not None else None
        missing_ca = (ca_missing_text(self.ca_bundle_missing)
                      if self.ca_bundle_missing is not None else None)
        if phase != "pending":
            # running; or over (its release is under way); or created after the listing
            _clear_waiting(rec)
            if listed is None and missing_ca is not None:
                rec.waiting_reason = missing_ca  # just started, without its CA bundle (m-5)
            return
        try:
            issue: PodIssue | None = self.kube.pod_issue(name)
        except Exception:  # noqa: BLE001 — pod_issue never raises by contract; a breach is no news
            return
        previous, last = rec.waiting_reason, rec.definitive_seen_at
        text = waiting_text(issue) if issue else None
        if issue is None or not issue.definitive:
            _clear_waiting(rec)
            rec.waiting_reason = text if text is not None else missing_ca
            return
        node_fit = issue.node_fit
        same = (NO_NODE_FITS if node_fit else NEVER_FITS if issue.never_fits is not None
                else f"{issue.reason}: ")
        consecutive = (
            previous is not None and previous.startswith(same)
            and last is not None and t.prev_tick_at is not None and last == t.prev_tick_at
        )
        rec.definitive_sightings = rec.definitive_sightings + 1 if consecutive else 1
        since = rec.definitive_since if consecutive and rec.definitive_since else t.now
        rec.definitive_since = since
        rec.definitive_seen_at = t.now
        rec.waiting_reason = text
        if node_fit:
            # I-1: a node that fits may still arrive; believe "never" only once it has lasted.
            left = NODE_FIT_PATIENCE - (t.now - since)
            if left > timedelta(0) or rec.definitive_sightings < DEFINITIVE_SIGHTINGS:
                rec.waiting_reason = node_fit_waiting_text(issue, left)
                return
            text = node_fit_end_text(issue)
        if rec.definitive_sightings >= DEFINITIVE_SIGHTINGS:
            self._terminal(rec, JobState.failed, text or issue.reason, t)
            _clear_waiting(rec)
            t.out.stopped.append(rec.job_id)
            self._release_active(rec, spec, t)  # the GPUs go now, not at the window's close

    # ------------------------------------------------------------------ GC

    def _gc(self, records: dict[str, JobRecord], t: _Tick, known: list[str]) -> None:
        for jid, rec in records.items():
            if (
                rec.state in TERMINAL
                and rec.active_job is None
                and rec.terminal_at is not None
                and t.now - rec.terminal_at > self.checkpoint_ttl
            ):
                try:
                    self.store.remove_checkpoint(jid)
                except Exception as exc:  # noqa: BLE001
                    if self._vanished(jid, exc):
                        continue
                    t.out.errors.append(f"{jid}: checkpoint cleanup failed: {_describe(exc)}")
        until = time.monotonic() + max(0.0, self.workspace_budget_s)
        for jid in list(records):
            if not _workspace_due(records[jid], t):
                continue
            if time.monotonic() >= until:
                break  # the rest on later ticks
            began_ws = self.monotonic()
            try:
                self._update(records, jid,
                             functools.partial(self._clean_workspace, t=t, until=until), t)
            finally:
                self._tick_workspace_s += max(0.0, self.monotonic() - began_ws)
        if self.workloads is not None:
            self._clean_item_checkpoints(t)
        self._gc_abandoned_uploads(t, known)

    def _clean_item_checkpoints(self, t: _Tick) -> None:
        """Remove accepted workload items' checkpoints for at most CHECKPOINT_CLEANUP_BUDGET_S
        (:meth:`WorkloadService.clean_checkpoints`, I2): a failure is said in the tick's errors,
        never fatal, and retried next tick."""
        svc = self.workloads
        assert svc is not None
        began = self.monotonic()
        try:
            t.out.errors.extend(svc.clean_checkpoints(
                until=time.monotonic() + max(0.0, self.checkpoint_cleanup_budget_s)))
        except Exception as exc:  # noqa: BLE001 -- best effort, retried next tick
            t.out.errors.append(f"removing accepted workload items' checkpoints failed, "
                                f"retried next tick: {_describe(exc)}")
        finally:
            self._tick_workspace_s += max(0.0, self.monotonic() - began)

    def _gc_abandoned_uploads(self, t: _Tick, known: list[str]) -> None:
        """Remove upload-only job directories untouched for :data:`ABANDONED_UPLOAD_S` (M7)."""
        try:
            stale = self.store.abandoned_uploads(
                older_than=t.now.timestamp() - ABANDONED_UPLOAD_S, known=known)
        except Exception as exc:  # noqa: BLE001 — best effort, retried next tick
            t.out.errors.append(f"listing abandoned uploads failed: {_describe(exc)}")
            return
        for jid in stale:
            try:
                if self.store.remove_abandoned_upload(jid):
                    t.out.removed_uploads.append(jid)
            except Exception as exc:  # noqa: BLE001
                t.out.errors.append(f"{jid}: removing an abandoned upload failed: "
                                    f"{_describe(exc)}")

    def _clean_workspace(self, rec: JobRecord, *, t: _Tick, until: float) -> None:
        """Remove a finished job's ``venv/`` and ``code/`` (as much as fits before ``until``)."""
        try:
            done = self.store.remove_workspace(rec.job_id, until=until)
        except Exception as exc:  # noqa: BLE001 — best effort: said, retried next tick
            t.out.errors.append(f"{rec.job_id}: removing its finished workspace (venv/, code/) "
                                f"failed, retried next tick: {_describe(exc)}")
            return
        rec.workspace_cleaned = done


def _settled(rec: JobRecord) -> bool:
    """Finished, no segment holding GPUs, every release confirmed (an unconfirmed one is retried
    every tick, S-1), workspace removed: nothing left for the tick but the checkpoint TTL (M8)."""
    return (rec.state in TERMINAL and rec.active_job is None and rec.workspace_cleaned
            and all(g.outcome == "confirmed" for g in rec.gpu_release))


def gpus_free_text(phase: JobPhase) -> str:
    """Why a segment whose release is not confirmed was let go (S-1): the end of its detail."""
    return f"the Job is finished ({phase}) with no pod pending or running, so its GPUs are free"


_GPUS_FREE_RE = re.compile(re.escape(gpus_free_text("succeeded")).replace("succeeded", "[a-z_]+"))


def _gpus_free_note(detail: str | None) -> str | None:
    """The :func:`gpus_free_text` note in ``detail``, if any."""
    m = _GPUS_FREE_RE.search(detail or "")
    return m.group(0) if m else None


def _workspace_due(rec: JobRecord, t: _Tick) -> bool:
    """Whether a job's workspace may go now: it has finished, it has no active segment (its
    pods confirmed gone, or -- S-1 -- its Job finished with no pod pending or running, its release
    still unconfirmed: that release does not hold the workspace back, nothing of it runs out of
    it), and none of its segment Jobs listed this tick may still run a pod out of it (a stray,
    one whose release this tick confirmed: its Job is gone by the next listing, or a let-go one
    listed ``deadline_exceeded``). A listing that failed defers it -- that can't be told."""
    if rec.workspace_cleaned or rec.state not in TERMINAL or rec.active_job is not None:
        return False
    if t.listed is None:
        return False
    return not any(k.phase in _MAY_HOLD_GPUS for k in t.listed.get(rec.job_id, []))


def ca_missing_text(name: str) -> str:
    """What says ``LAB_OCP_CA_BUNDLE_CONFIGMAP`` is gone (m-5): ``waiting_reason`` of a segment
    started without it, the controller's log, ``/healthz``'s ``ca_bundle_missing`` (doctor)."""
    return (f"LAB_OCP_CA_BUNDLE_CONFIGMAP {name} is missing (or has no {CA_BUNDLE_KEY}): pods "
            "start without the CA bundle, so TLS through an intercepting proxy fails -- "
            f"re-create it (`oc create configmap {name}` and label it "
            "config.openshift.io/inject-trusted-cabundle=true)")[:WAITING_REASON_MAX]


def _clear_waiting(rec: JobRecord) -> None:
    rec.waiting_reason = None
    rec.definitive_sightings, rec.definitive_seen_at, rec.definitive_since = 0, None, None


# The quota admission plugin's refusal: ``exceeded quota: NAME, requested: R=X[,R=X], used:
# R=Y[,...], limited: R=Z[,...]`` -- only the exceeded resources, each list ``key=value`` joined
# by commas (no spaces), ``used`` empty when nothing is used yet.
_QUOTA = re.compile(r"exceeded quota: (?P<name>[^,\s]+), requested: (?P<requested>\S+), "
                    r"used: (?P<used>\S*), limited: (?P<limited>\S+)")
# The pod-name prefix of a scheduler message: ``pods "lab-...-x7k2p" ...``.
_POD_PREFIX = re.compile(r'^pods? "[^"]*"\s*')


def _quantities(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in filter(None, text.split(",")):
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise ValueError(item)
        out[key] = value
    return out


def _quota_summary(message: str) -> str | None:
    """``exceeded quota NAME: RESOURCE requested X, used Y/LIMIT[; ...]``, or ``None`` when
    ``message`` is not a quota refusal in the shape this reads."""
    m = _QUOTA.search(message)
    if m is None:
        return None
    try:
        requested, used = _quantities(m["requested"]), _quantities(m["used"])
        limited = _quantities(m["limited"])
    except ValueError:
        return None
    if not requested:
        return None
    parts = [f"{res} requested {x}, used {used.get(res, '0')}/{limited.get(res, '?')}"
             for res, x in requested.items()]
    return f"exceeded quota {m['name']}: {'; '.join(parts)}"


def waiting_text(issue: PodIssue) -> str:
    """What ``waiting_reason`` stores for ``issue``, at most :data:`WAITING_REASON_MAX` long, the
    useful part first (live: the raw message was cut exactly where it said which quota):

    * a quota refusal -> ``exceeded quota NAME: RESOURCE requested X, used Y/LIMIT`` (each
      exceeded resource; the raw message, cut, when it is not in the standard shape);
    * a scheduling message (``Unschedulable``/``FailedScheduling``) -> the scheduler's message
      without its ``pods "<name>"`` prefix;
    * a container's wait -> ``<Reason>: <message>`` (:attr:`PodIssue.text`);
    * anything else -> the cluster's message as it is.

    A pod that can never start as specified (:attr:`PodIssue.never_fits`) reads
    ``can never start as specified -- <hint>: <the above>``; a scheduling refusal the cluster
    autoscaler is acting on says so."""
    if issue.reason in CONTAINER_WAITING_REASONS:
        return issue.text[:WAITING_REASON_MAX]
    quota = _quota_summary(issue.message)
    text = quota if quota is not None else issue.text
    if issue.reason in ("Unschedulable", "FailedScheduling"):
        text = _POD_PREFIX.sub("", text, count=1) or text
    never = issue.never_fits
    if never is not None:
        text = f"{NEVER_FITS} -- {_hints(never)}: {text}"
    elif issue.scale_up is True:
        text = f"{text} (the cluster autoscaler is adding a node)"
    return text[:WAITING_REASON_MAX]


def _hints(never: str) -> str:
    return "; ".join(NEVER_FITS_HINTS.get(k, k) for k in never.split("+"))


def _cluster_words(issue: PodIssue) -> str:
    return _POD_PREFIX.sub("", issue.text, count=1) or issue.text


def node_fit_waiting_text(issue: PodIssue, left: timedelta) -> str:
    """``waiting_reason`` of a segment no node takes now (:attr:`PodIssue.node_fit`) while the lab
    waits for one: the condition, and how long until it gives up (I-1)."""
    mins = max(1, -(-int(left.total_seconds()) // 60))
    text = (f"{NO_NODE_FITS}; the lab gives up in {mins} min unless one arrives -- "
            f"{_hints(issue.never_fits or '')}: {_cluster_words(issue)}")
    return text[:WAITING_REASON_MAX]


def node_fit_end_text(issue: PodIssue) -> str:
    """``end_reason`` of a job failed once no node took it for :data:`NODE_FIT_PATIENCE`."""
    mins = int(NODE_FIT_PATIENCE.total_seconds() // 60)
    text = (f"{NEVER_FITS} (no node took it for {mins} min) -- {_hints(issue.never_fits or '')}: "
            f"{_cluster_words(issue)}")
    return text[:WAITING_REASON_MAX]


#: The container status reason of a kernel OOM kill, and its exit status (128 + SIGKILL).
OOM_KILLED = "OOMKilled"
OOM_EXIT_CODE = 137


def _oom_reason(spec: OcpJobSpec, segment: int) -> str:
    """The end_reason of an OOM-killed segment: its memory limit as rendered (``--memory``, else
    the default for its GPUs), and what the job asked for."""
    default = default_resources(spec.gpu.count)[1]
    try:
        limit = k8s_memory(spec.memory) if spec.memory else default
    except ValueError:
        limit = str(spec.memory)
    asked = spec.memory if spec.memory else f"no --memory: {default} is the default"
    return (f"out of memory: segment {segment} was OOM-killed at its {limit} memory limit -- "
            f"raise --memory (the job asked for {asked})")


def _waiting(run: _Duds, live: list[tuple[WorkerView, JobRecord | None]], created: int,
             decision: WorkloadDecision | None, free: int | None = None) -> str | None:
    """Why a workload's queued items wait on its workers, from what the pass read (P2-R16):
    ``blocked: <the last dud's end_reason>``; else, when none of its live workers runs, the
    first waiting one's own reason -- its record's ``paused_reason`` (``gpu_cap``,
    ``waiting_for_window``, ...) or ``waiting_reason`` (a quota's refusal of its pod: its segment
    Job exists, its pod does not) -- or ``starting`` while one is not started yet; else the
    workload decision's own (``window_closed``, ``worker_limit``, ``group_busy``). The
    workload's pause is the status's to say (:func:`~lab.openshift.workload.model.status_view`).
    A volume with less free space than a job needs to start (``free``) is ``storage_full``: the
    claims hand out nothing then (M4). A record read before this tick's decision: a reason may
    be a tick old."""
    if run.blocked:
        return f"{BLOCKED_PREFIX}{run.reason}"[:WAITING_REASON_MAX]
    if free is not None and free < STORAGE_MARGIN_BYTES:
        return "storage_full"

    def runs(v: WorkerView, r: JobRecord | None) -> bool:
        if r is None:  # unreadable: it may well run
            return v.started
        return r.state == JobState.running and r.waiting_reason is None

    if not any(runs(v, r) for v, r in live):
        for v, r in live:
            why = None if r is None else (r.paused_reason or r.waiting_reason)
            if why:
                return why[:WAITING_REASON_MAX]
        if created or any(not v.started for v, _ in live):
            return "starting"
    if decision is not None and decision.waiting not in (None, "paused"):
        return decision.waiting
    return None


def _worker_ended_why(paused_reason: str | None) -> str:
    """Why a worker's segment ended without finishing, for :data:`WORKER_ENDED`."""
    if not paused_reason:
        return _WORKER_ENDED_WHY["window_closed"]
    return _WORKER_ENDED_WHY.get(paused_reason, paused_reason.replace("_", " "))


def _set_paused_reason(rec: JobRecord, reason: str) -> None:
    if rec.state not in TERMINAL:
        rec.paused_reason = reason


def _timeout_reason(timeout_s: int | None) -> str:
    # The same wording as decide()'s budget-spent Finish.
    return "timed out after " + ("run-time cap" if timeout_s is None else f"{timeout_s}s run-time cap")


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _seconds(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value) if math.isfinite(value) and value > 0 else 0.0


def _describe(exc: BaseException) -> str:
    return str(exc) if isinstance(exc, KubeError) else f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------- the loop


def _log(entry: dict[str, Any]) -> None:
    """One JSON line on stdout: the controller pod's log."""
    print(json.dumps(entry, default=str), flush=True)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def run_forever(
    controller: Controller,
    server: ThreadingHTTPServer,
    *,
    interval_s: float = TICK_S,
    stop: threading.Event | None = None,
    now: Callable[[], datetime] = _utcnow,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    """Serve ``server`` on a daemon thread and tick every ``interval_s`` until ``stop`` is set
    (never, without one). A tick that raises is logged with how long it ran and the loop carries
    on; a tick that did anything logs its summary; one over half the tick interval, failed or
    not, also logs ``slow_tick``."""
    threading.Thread(target=server.serve_forever, name="lab-controller-http", daemon=True).start()
    halt = stop if stop is not None else threading.Event()
    try:
        while not halt.is_set():
            began = monotonic()
            try:
                summary = controller.tick(now())
            except Exception as exc:  # noqa: BLE001 — the loop must outlive any one tick
                took = monotonic() - began
                _log({"event": "tick_failed", "error": _describe(exc), "duration_s": took,
                      "traceback": traceback.format_exc()})
            else:
                took = summary.duration_s
                if summary.busy():
                    _log({"event": "tick", **asdict(summary)})
            if took > TICK_S / 2:
                stats = controller.tick_stats() if hasattr(controller, "tick_stats") else {}
                _log({"event": "slow_tick", "duration_s": took,
                      "workspace_s": stats.get("last_tick_workspace_s"),
                      "release_wait_s": stats.get("last_tick_release_wait_s")})
            halt.wait(max(0.0, interval_s - (monotonic() - began)))
    finally:
        server.shutdown()
        server.server_close()
