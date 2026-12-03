"""An in-memory cluster implementing :class:`lab.openshift.kube.KubeOps`, for controller tests.

It models what the controller relies on: Jobs carry the labels of their manifest; a new Job has
one ``pending`` pod; ``delete_job`` is a foreground delete, so a Job whose pods *linger* stays
listed until the test drops them; and every call can be made to fail. Test helpers:
``set_phase``, ``drop_pods``, ``linger``, ``fail_delete``, ``fail_create``,
``create_then_raise`` (the Job is created, then the reply is lost), and for
``pod_issue``: ``unschedulable`` (a Pending pod with ``PodScheduled=False``), ``stuck`` (a
scheduled Pending pod whose container waits, e.g. ``CreateContainerConfigError``) and
``fail_pod_create`` (no pod, a ``FailedCreate`` Event on the Job); ``terminate`` (a pod's
container ended for a reason, e.g. ``OOMKilled``); ``pod_logs`` for
``segment_record_from_log`` (the wrapper's ``[lab-wrapper] record:`` line, readable only while the
Job's pods exist); and ``mark_error`` for ``mark_cancelled``. ``history`` lists the cancel marks and
Job deletes in the order they were made.

:class:`FakeControllerCluster` is the other side: the controller as ``lab openshift setup``
watches it (``AdminOps.controller_view`` / ``controller_log_tail``). It holds stand-ins shaped
like the client's API objects and reads them with the real
:func:`lab.openshift.kube.controller_view_from`, so the tests drive the real mapping.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as _Obj
from typing import Any

from lab.openshift.kube import (
    ControllerView,
    KJob,
    KPod,
    KubeError,
    PodIssue,
    controller_view_from,
)
from lab.openshift.objects import CONFIG_HASH_ANNOTATION, CONTROLLER_CONTAINER


def _close_of(manifest: dict[str, Any]) -> datetime | None:
    """``LAB_WINDOW_CLOSE_AT`` of a segment manifest's ``run`` container (like the real one)."""
    containers = (manifest.get("spec", {}).get("template", {}).get("spec", {})
                  .get("containers") or [])
    for c in containers:
        for e in c.get("env") or []:
            if c.get("name") == "run" and e.get("name") == "LAB_WINDOW_CLOSE_AT":
                return datetime.fromisoformat(e["value"])
    return None


@dataclass
class FakeJob:
    manifest: dict[str, Any]
    phase: str = "pending"
    deleting: bool = False
    uid: str = ""
    suspended: bool = False  # an admission controller (Kueue) holds it: no pod
    created_at: datetime | None = None  # its creationTimestamp, when a test sets one

    @property
    def labels(self) -> dict[str, str]:
        return dict(self.manifest["metadata"].get("labels") or {})


@dataclass
class FakeKube:
    """A stored ``*_error`` is raised with a fresh traceback each time: raising one instance again
    chains every raise's frames onto it, so a soak that re-raises it each tick would keep every
    tick's locals (its records and specs) alive for good."""

    jobs: dict[str, FakeJob] = field(default_factory=dict)
    pods: dict[str, list[KPod]] = field(default_factory=dict)
    configmaps: dict[str, dict[str, str]] = field(default_factory=dict)
    events: list[tuple[str, str, str]] = field(default_factory=list)
    event_uids: list[str | None] = field(default_factory=list)
    created: list[dict[str, Any]] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    lingering: set[str] = field(default_factory=set)
    delete_errors: dict[str, Exception] = field(default_factory=dict)
    create_errors: dict[str, Exception] = field(default_factory=dict)  # keyed by lab-job-id
    #: lab-job-ids whose segment Job create is stored and *then* raises (the reply was lost)
    create_then_raise: set[str] = field(default_factory=set)
    pods_errors: dict[str, Exception] = field(default_factory=dict)
    configmap_errors: dict[str, Exception] = field(default_factory=dict)
    list_error: Exception | None = None
    event_error: Exception | None = None
    # pod name -> its PodScheduled=False message (the pod is Pending and cannot be placed)
    unschedulable_pods: dict[str, str] = field(default_factory=dict)
    # pod name -> its container's waiting (reason, message) (scheduled, but cannot start)
    waiting_containers: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Job name -> the Events the cluster recorded on it: (time, reason, message)
    job_events: dict[str, list[tuple[datetime, str, str]]] = field(default_factory=dict)
    pod_issue_error: Exception | None = None  # pod_issue raises (a contract breach) when set
    pod_issue_calls: list[str] = field(default_factory=list)
    #: pods the cluster autoscaler has said it is adding a node for (``TriggeredScaleUp``)
    scaling_up: set[str] = field(default_factory=set)
    #: the namespace's Events cannot be read: whether a scale-up is under way is unknown
    scale_up_unknown: bool = False
    # Job name -> its pod's log (readable only while the Job's pods exist, as on a cluster)
    pod_logs: dict[str, str] = field(default_factory=dict)
    pod_log_error: Exception | None = None  # segment_record_from_log raises (a breach) when set
    log_reads: list[tuple[str, int]] = field(default_factory=list)
    mark_error: Exception | None = None  # mark_cancelled raises it (nothing is written) when set
    # ("mark", job_id) and ("delete", job name), in call order
    history: list[tuple[str, str]] = field(default_factory=list)

    # ------------------------------------------------------------------ KubeOps

    def list_lab_jobs(self) -> list[KJob]:
        if self.list_error is not None:
            raise self.list_error.with_traceback(None)
        out = []
        for name, job in self.jobs.items():
            labels = job.labels
            if labels.get("app.kubernetes.io/managed-by") != "laboratory":
                continue
            seg = labels.get("lab-segment", "")
            if "lab-job-id" not in labels or not seg.isdigit() or int(seg) < 1:
                continue  # like kube.kjob_from: not a segment Job
            out.append(
                KJob(
                    name=name,
                    job_id=labels["lab-job-id"],
                    segment=int(labels.get("lab-segment", "0")),
                    phase=job.phase,  # type: ignore[arg-type]
                    labels=labels,
                    uid=job.uid,
                    suspended=job.suspended,
                    created_at=job.created_at,
                    deadline_s=job.manifest.get("spec", {}).get("activeDeadlineSeconds"),
                    close_at=_close_of(job.manifest),
                )
            )
        return out

    def create_job(self, manifest: dict[str, Any]) -> None:
        labels = manifest["metadata"].get("labels") or {}
        err = self.create_errors.get(labels.get("lab-job-id", ""))
        if err is not None:
            raise err.with_traceback(None)
        name = manifest["metadata"]["name"]
        if name in self.jobs:
            raise KubeError(409, f'jobs.batch "{name}" already exists')
        self.jobs[name] = FakeJob(manifest, uid=f"uid-{len(self.created) + 1}-{name}")
        self.pods[name] = [KPod(f"{name}-x7k2p", "pending")]
        self.created.append(manifest)
        if labels.get("lab-job-id", "") in self.create_then_raise:
            raise KubeError(None, f"creating {name}: connection reset; the reply was lost")

    def delete_job(self, name: str) -> None:
        self.deleted.append(name)
        self.history.append(("delete", name))
        err = self.delete_errors.get(name)
        if err is not None:
            raise err.with_traceback(None)
        if name not in self.jobs:
            raise KubeError(404, f'jobs.batch "{name}" not found')
        if name in self.lingering and self.pods.get(name):
            self.jobs[name].deleting = True  # foreground: the Job stays until its pods are gone
            return
        self.jobs.pop(name)
        self.pods.pop(name, None)

    def pods_for(self, job_name: str) -> list[KPod]:
        err = self.pods_errors.get(job_name)
        if err is not None:
            raise err.with_traceback(None)
        return list(self.pods.get(job_name, []))

    def read_configmap(self, name: str) -> dict[str, str] | None:
        err = self.configmap_errors.get(name)
        if err is not None:
            raise err.with_traceback(None)
        data = self.configmaps.get(name)
        return None if data is None else dict(data)

    def mark_cancelled(self, job_id: str, value: str) -> None:
        """Like the real one: ``job_id: value`` into ConfigMap ``lab-cancel``, created if missing."""
        self.history.append(("mark", job_id))
        if self.mark_error is not None:
            raise self.mark_error.with_traceback(None)
        self.configmaps.setdefault("lab-cancel", {})[job_id] = value

    def emit_event(self, job_name: str, reason: str, message: str, *,
                   uid: str | None = None) -> None:
        if self.event_error is not None:
            raise self.event_error.with_traceback(None)
        self.events.append((job_name, reason, message))
        self.event_uids.append(uid)

    def pod_issue(self, job_name: str) -> PodIssue | None:
        """Like the real one: a Pending pod's PodScheduled=False message, else its container's
        waiting reason; with no pod at all, the newest FailedCreate Event on the Job; otherwise
        ``None``."""
        self.pod_issue_calls.append(job_name)
        if self.pod_issue_error is not None:
            raise self.pod_issue_error.with_traceback(None)
        pods = self.pods.get(job_name, [])
        for p in pods:
            if p.phase == "pending" and p.name in self.unschedulable_pods:
                return PodIssue("Unschedulable", self.unschedulable_pods[p.name],
                                scale_up=None if self.scale_up_unknown
                                else p.name in self.scaling_up)
            if p.phase == "pending" and p.name in self.waiting_containers:
                return PodIssue(*self.waiting_containers[p.name])
        if pods:
            return None
        failed = [e for e in self.job_events.get(job_name, []) if e[1] == "FailedCreate"]
        return PodIssue("FailedCreate", max(failed, key=lambda e: e[0])[2]) if failed else None

    def segment_record_from_log(self, job_name: str, segment: int) -> dict[str, Any] | None:
        """Like the real one: the Job's pod log, parsed by the real parser -- and only while the
        pods exist (a deleted Job takes its pods' logs with it)."""
        from lab.openshift.kube import record_from_log

        self.log_reads.append((job_name, segment))
        if self.pod_log_error is not None:
            raise self.pod_log_error.with_traceback(None)
        if not self.pods.get(job_name):
            return None
        return record_from_log(self.pod_logs.get(job_name, ""), segment)

    # ------------------------------------------------------------------ test helpers

    def unschedulable(self, name: str, message: str) -> None:
        """The Job's pod is Pending and the scheduler cannot place it."""
        for p in self.pods.get(name, []):
            self.unschedulable_pods[p.name] = message

    def stuck(self, name: str, reason: str, message: str) -> None:
        """The Job's pod is scheduled (it holds its GPUs) but its container cannot start."""
        for p in self.pods.get(name, []):
            self.waiting_containers[p.name] = (reason, message)

    def fail_pod_create(self, name: str, message: str, at: datetime) -> None:
        """The Job could not create its pod (e.g. over the namespace quota): no pod, an Event."""
        self.pods[name] = []
        self.job_events.setdefault(name, []).append((at, "FailedCreate", message))

    def suspend(self, name: str, suspended: bool = True) -> None:
        """An admission controller (Kueue) holds the Job: ``spec.suspend``, no pod."""
        self.jobs[name].suspended = suspended
        self.pods[name] = [] if suspended else [KPod(f"{name}-x7k2p", "pending")]

    def set_phase(self, name: str, phase: str) -> None:
        """Set a Job's phase; its pods follow (``deadline_exceeded`` pods read as ``failed``)."""
        self.jobs[name].phase = phase
        pod_phase = "failed" if phase == "deadline_exceeded" else phase
        self.pods[name] = [KPod(p.name, pod_phase, p.reason, p.exit_code)  # type: ignore[arg-type]
                           for p in self.pods.get(name, [])]

    def terminate(self, name: str, reason: str, exit_code: int | None) -> None:
        """The Job's pods' ``run`` container terminated for ``reason`` (e.g. ``OOMKilled``)."""
        self.pods[name] = [KPod(p.name, "failed", reason, exit_code)
                           for p in self.pods.get(name, [])]

    def drop_pods(self, name: str) -> None:
        """The pods are gone; a Job being deleted in the foreground goes with them."""
        self.pods.pop(name, None)
        self.lingering.discard(name)
        job = self.jobs.get(name)
        if job is not None and job.deleting:
            self.jobs.pop(name)

    def linger(self, name: str) -> None:
        """This Job's pods survive a delete (e.g. a wrapper saving inside its grace)."""
        self.lingering.add(name)

    def fail_delete(self, name: str, status: int | None, message: str = "refused") -> None:
        self.delete_errors[name] = KubeError(status, message)

    def fail_create(self, job_id: str, status: int | None, message: str = "boom") -> None:
        self.create_errors[job_id] = KubeError(status, message)

    def remove_job(self, name: str) -> None:
        """The Job object vanishes (e.g. someone deleted it in the background)."""
        self.jobs.pop(name, None)


# ---------------------------------------------------------------------- the controller, for setup

_T0 = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
#: When setup applied its objects, by the cluster's clock in these fakes: pass it as setup's
#: ``wall`` (a ``ReplicaFailure`` set before it is stale, after it is this setup's).
APPLIED_AT = _T0


@dataclass
class FakeControllerCluster:
    """The controller's Deployment, pods and volume claim, as ``lab openshift setup`` reads them.

    A pod is ``current`` when it was made from the template setup asks about (its
    ``CONFIG_HASH_ANNOTATION`` is the hash setup passes); an old one carries another hash.
    ``on_read`` callables run one per ``controller_view`` call, in order (the cluster moving on
    while setup waits); ``logs`` is keyed by ``(pod, previous)``."""

    generation: int = 1
    observed_generation: int | None = 1
    replica_failure_message: str | None = None
    replica_failure_at: datetime | None = None
    pods: list[dict[str, Any]] = field(default_factory=list)
    pvc_phase: str | None = "Bound"
    pvc_uid: str = "uid-lab-data-1"
    pvc_events: list[dict[str, Any]] = field(default_factory=list)
    #: The pods' Events, ``{pod, reason, message, age_s}`` (``uid`` of another pod: not this one's).
    pod_events: list[dict[str, Any]] = field(default_factory=list)
    logs: dict[tuple[str, bool], str] = field(default_factory=dict)
    unreadable: tuple[str, ...] = ()
    view_error: Exception | None = None
    on_read: list[Callable[[FakeControllerCluster], None]] = field(default_factory=list)
    view_reads: list[str | None] = field(default_factory=list)  # the template hash asked about
    log_reads: list[tuple[str, int, bool]] = field(default_factory=list)

    # ------------------------------------------------------------------ AdminOps

    def controller_view(self, template_hash: str | None) -> ControllerView:
        self.view_reads.append(template_hash)
        if self.on_read:
            self.on_read.pop(0)(self)
        if self.view_error is not None:
            raise self.view_error.with_traceback(None)
        return controller_view_from(self._deployment(), [self._pod(p, template_hash)
                                                         for p in self.pods],
                                    self._pvc(), self._events(), template_hash=template_hash,
                                    unreadable=self.unreadable, pod_events=self._pod_events())

    def controller_log_tail(self, pod: str, *, lines: int, previous: bool) -> list[str] | None:
        self.log_reads.append((pod, lines, previous))
        text = self.logs.get((pod, previous))
        return None if text is None else text.splitlines()[-lines:]

    # ------------------------------------------------------------------ states

    def pod(self, name: str = "lab-controller-7d9f8-abcde", *, current: bool = True,
            phase: str = "Pending", ready: bool = False, restarts: int = 0,
            waiting: tuple[str, str] | None = None, running: bool = False,
            terminated: tuple[str, int] | None = None,
            last_terminated: tuple[str, int] | tuple[str, int, datetime] | None = None,
            unschedulable: str | None = None, deleting: bool = False,
            age_s: int = 60) -> None:
        """Replace any pod of that name with one in the given state."""
        self.pods = [p for p in self.pods if p["name"] != name]
        self.pods.append(dict(name=name, current=current, phase=phase, ready=ready,
                              restarts=restarts, waiting=waiting, running=running,
                              terminated=terminated, last_terminated=last_terminated,
                              unschedulable=unschedulable, deleting=deleting, age_s=age_s))

    def starting(self) -> None:
        """Scheduled, its container being created."""
        self.pod(waiting=("ContainerCreating", ""))

    def installing(self) -> None:
        """Running `uv tool install`: no server yet, so not ready."""
        self.pod(phase="Running", running=True)

    def cannot_start(self, reason: str, message: str) -> None:
        self.pod(waiting=(reason, message))

    def crash_loop(self, exit_code: int = 1, *, restarts: int = 3,
                   reason: str = "Error") -> None:
        """In back-off after its latest crash (the kubelet's own reading of it)."""
        self.pod(phase="Running", waiting=("CrashLoopBackOff", "back-off 40s restarting failed "
                                           "container"), restarts=restarts,
                 last_terminated=(reason, exit_code))

    def unschedulable(self, message: str) -> None:
        self.pod(unschedulable=message)

    def provisioning_failed(self, message: str, *, uid: str | None = None,
                            age_s: int = 10) -> None:
        """The claim is not bound and its provisioner said why (an Event)."""
        self.pvc_phase = "Pending"
        self.pvc_events.append({"reason": "ProvisioningFailed", "message": message,
                                "uid": uid or self.pvc_uid, "age_s": age_s})

    def replica_failure(self, message: str, *, at: datetime | None = None) -> None:
        """No pod: the ReplicaSet cannot create one (the Deployment's ReplicaFailure), set at
        ``at`` (default: a second after setup's apply, i.e. this setup's)."""
        self.pods = []
        self.replica_failure_message = message
        self.replica_failure_at = at or APPLIED_AT + timedelta(seconds=1)

    def mount_failed(self, message: str, *, reason: str = "FailedMount",
                     pod: str = "lab-controller-7d9f8-abcde", uid: str | None = None,
                     age_s: int = 5) -> None:
        """The pod waits in ContainerCreating: its volume cannot be mounted (an Event on it)."""
        if not any(p["name"] == pod for p in self.pods):
            self.pod(pod, waiting=("ContainerCreating", ""))
        self.pod_events.append({"pod": pod, "reason": reason, "message": message,
                                "uid": uid or f"uid-{pod}", "age_s": age_s})

    # ------------------------------------------------------------------ stand-ins

    def _deployment(self) -> Any:
        conditions = [] if self.replica_failure_message is None else [
            _Obj(type="ReplicaFailure", status="True", reason="FailedCreate",
                 message=self.replica_failure_message, last_update_time=self.replica_failure_at,
                 last_transition_time=self.replica_failure_at)]
        return _Obj(metadata=_Obj(name="lab-controller", generation=self.generation),
                    status=_Obj(observed_generation=self.observed_generation,
                                conditions=conditions))

    def _pod(self, p: dict[str, Any], template_hash: str | None) -> Any:
        def state(waiting: Any = None, running: bool = False, terminated: Any = None) -> Any:
            return _Obj(
                waiting=_Obj(reason=waiting[0], message=waiting[1] or None) if waiting else None,
                running=_Obj(started_at=_T0) if running else None,
                terminated=_Obj(reason=terminated[0], exit_code=terminated[1],
                                finished_at=terminated[2] if len(terminated) > 2 else None)
                if terminated else None)

        conditions = [_Obj(type="PodScheduled", status="True", reason=None, message=None)]
        if p["unschedulable"] is not None:
            conditions = [_Obj(type="PodScheduled", status="False", reason="Unschedulable",
                               message=p["unschedulable"])]
        container = _Obj(
            name=CONTROLLER_CONTAINER, ready=p["ready"], restart_count=p["restarts"],
            state=state(p["waiting"], p["running"], p["terminated"]),
            last_state=state(terminated=p["last_terminated"]))
        statuses = None if p["unschedulable"] is not None else [container]
        return _Obj(
            metadata=_Obj(name=p["name"], uid=f"uid-{p['name']}",
                          annotations={CONFIG_HASH_ANNOTATION: template_hash if p["current"]
                                       else "an-older-template"},
                          creation_timestamp=_T0 - timedelta(seconds=p["age_s"]),
                          deletion_timestamp=_T0 if p["deleting"] else None),
            status=_Obj(phase=p["phase"], conditions=conditions, container_statuses=statuses))

    def _pvc(self) -> Any:
        return _Obj(metadata=_Obj(name="lab-data", uid=self.pvc_uid),
                    status=_Obj(phase=self.pvc_phase))

    def _pod_events(self) -> list[Any]:
        return [_Obj(reason=e["reason"], message=e["message"],
                     involved_object=_Obj(kind="Pod", name=e["pod"], uid=e["uid"]),
                     last_timestamp=_T0 - timedelta(seconds=e["age_s"]), event_time=None,
                     first_timestamp=None, metadata=_Obj(creation_timestamp=None))
                for e in self.pod_events]

    def _events(self) -> list[Any]:
        return [_Obj(reason=e["reason"], message=e["message"],
                     involved_object=_Obj(kind="PersistentVolumeClaim", name="lab-data",
                                          uid=e["uid"]),
                     last_timestamp=_T0 - timedelta(seconds=e["age_s"]), event_time=None,
                     first_timestamp=None, metadata=_Obj(creation_timestamp=None))
                for e in self.pvc_events]
