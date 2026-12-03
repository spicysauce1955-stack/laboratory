"""An in-memory cluster implementing :class:`lab.openshift.kube.KubeOps`, for controller tests.

It models what the controller relies on: Jobs carry the labels of their manifest; a new Job has
one ``pending`` pod; ``delete_job`` is a foreground delete, so a Job whose pods *linger* stays
listed until the test drops them; and every call can be made to fail. Test helpers:
``set_phase``, ``drop_pods``, ``linger``, ``fail_delete``, ``fail_create``, and for
``pod_issue``: ``unschedulable`` (a Pending pod with ``PodScheduled=False``), ``stuck`` (a
scheduled Pending pod whose container waits, e.g. ``CreateContainerConfigError``) and
``fail_pod_create`` (no pod, a ``FailedCreate`` Event on the Job); ``terminate`` (a pod's
container ended for a reason, e.g. ``OOMKilled``); ``pod_logs`` for
``segment_record_from_log`` (the wrapper's ``[lab-wrapper] record:`` line, readable only while the
Job's pods exist); and ``mark_error`` for ``mark_cancelled``. ``history`` lists the cancel marks and
Job deletes in the order they were made.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from lab.openshift.kube import KJob, KPod, KubeError, PodIssue


@dataclass
class FakeJob:
    manifest: dict[str, Any]
    phase: str = "pending"
    deleting: bool = False
    uid: str = ""

    @property
    def labels(self) -> dict[str, str]:
        return dict(self.manifest["metadata"].get("labels") or {})


@dataclass
class FakeKube:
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
            raise self.list_error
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
                )
            )
        return out

    def create_job(self, manifest: dict[str, Any]) -> None:
        labels = manifest["metadata"].get("labels") or {}
        err = self.create_errors.get(labels.get("lab-job-id", ""))
        if err is not None:
            raise err
        name = manifest["metadata"]["name"]
        if name in self.jobs:
            raise KubeError(409, f'jobs.batch "{name}" already exists')
        self.jobs[name] = FakeJob(manifest, uid=f"uid-{len(self.created) + 1}-{name}")
        self.pods[name] = [KPod(f"{name}-x7k2p", "pending")]
        self.created.append(manifest)

    def delete_job(self, name: str) -> None:
        self.deleted.append(name)
        self.history.append(("delete", name))
        err = self.delete_errors.get(name)
        if err is not None:
            raise err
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
            raise err
        return list(self.pods.get(job_name, []))

    def read_configmap(self, name: str) -> dict[str, str] | None:
        err = self.configmap_errors.get(name)
        if err is not None:
            raise err
        data = self.configmaps.get(name)
        return None if data is None else dict(data)

    def mark_cancelled(self, job_id: str, value: str) -> None:
        """Like the real one: ``job_id: value`` into ConfigMap ``lab-cancel``, created if missing."""
        self.history.append(("mark", job_id))
        if self.mark_error is not None:
            raise self.mark_error
        self.configmaps.setdefault("lab-cancel", {})[job_id] = value

    def emit_event(self, job_name: str, reason: str, message: str, *,
                   uid: str | None = None) -> None:
        if self.event_error is not None:
            raise self.event_error
        self.events.append((job_name, reason, message))
        self.event_uids.append(uid)

    def pod_issue(self, job_name: str) -> PodIssue | None:
        """Like the real one: a Pending pod's PodScheduled=False message, else its container's
        waiting reason; with no pod at all, the newest FailedCreate Event on the Job; otherwise
        ``None``."""
        self.pod_issue_calls.append(job_name)
        if self.pod_issue_error is not None:
            raise self.pod_issue_error
        pods = self.pods.get(job_name, [])
        for p in pods:
            if p.phase == "pending" and p.name in self.unschedulable_pods:
                return PodIssue("Unschedulable", self.unschedulable_pods[p.name])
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
            raise self.pod_log_error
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
