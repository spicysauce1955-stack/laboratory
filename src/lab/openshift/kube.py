"""The controller's whole view of the Kubernetes API: a small :class:`KubeOps` Protocol.

This is the only module that touches the ``kubernetes`` client, and it imports it **inside
function bodies**, so everything else (and this module) imports without the ``openshift`` extra.
The controller sees plain values (:class:`KJob`, :class:`KPod`) and one exception type
(:class:`KubeError`, carrying the HTTP status, or ``None`` for "no answer" -- or, ``invalid``, for
a request the client refused to send; a reply the client could not read is no answer, said so).
Tests use an in-memory implementation
(``tests/fakes/fake_kube.py``); ``tests/conftest.py`` refuses :func:`real_kube_ops` and
:func:`api_client`, so no test reaches a real cluster by omission.

The pure mapping helpers (:func:`job_phase`, :func:`kjob_from`, :func:`pod_phase`,
:func:`kube_error`, :func:`record_from_log`) read the client's objects by attribute only and are
tested with stand-ins.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple, Protocol

from lab.openshift.objects import CONFIG_HASH_ANNOTATION, CONTROLLER_CONTAINER, MANAGED_BY
from lab.openshift.wrapper import RECORD_LOG_PREFIX

JobPhase = Literal["pending", "running", "succeeded", "failed", "deadline_exceeded", "missing"]

#: Every object the lab creates carries this; segment Jobs also carry ``lab-job-id``.
LAB_SELECTOR = ",".join(f"{k}={v}" for k, v in MANAGED_BY.items())
#: ``_request_timeout`` (connect, read) of every call :class:`_RealKubeOps` makes: with none, a
#: call to an API server that accepts and never answers hangs the controller's tick -- and the
#: ``close - grace`` deletes behind it -- forever (I2). The pod-log fallback keeps its own bound.
API_TIMEOUT = (5, 30)
#: How much of a segment pod's log is searched for its record (the wrapper prints it last).
POD_LOG_TAIL_LINES = 200
#: Bound on each call of the pod-log fallback (the pod listing, then each log read): one that
#: hangs must not stall the controller's tick -- and the ``close - grace`` deletes behind it.
POD_LOG_TIMEOUT_S = 10
#: The cancel list: the controller never starts (again) a job whose id is one of its keys.
CANCEL_CONFIGMAP = "lab-cancel"


class KubeError(Exception):
    """An API call failed. ``status`` is the HTTP status, ``None`` when there was none: no
    answer -- or, with ``invalid``, a request the client itself refused to send (kubernetes >= 37
    validates every call's arguments first), which no retry will change. A 2xx reply the client
    could not read is no answer too, never ``invalid``: its message starts with
    :data:`REPLY_UNREADABLE`. ``reason`` is the HTTP reason phrase when there was one
    (``Forbidden``)."""

    def __init__(self, status: int | None, message: str, *, reason: str = "",
                 invalid: bool = False) -> None:
        super().__init__(f"the request was invalid: {message}" if invalid
                         else message if status is None else f"HTTP {status}: {message}")
        self.status = status
        self.message = message
        self.reason = reason
        self.invalid = invalid


class CancelMarkError(KubeError):
    """Writing a job's cancel mark failed (:func:`write_cancel_mark`). ``verb`` is the call that
    failed (``patch`` or ``create``) and ``cause`` the client's own exception, for a caller that
    maps errors its own way (:func:`lab.openshift.client.cancel_on_cluster`)."""

    def __init__(self, verb: str, cause: BaseException) -> None:
        mapped = kube_error(cause)
        super().__init__(mapped.status,
                         f"{verb} of ConfigMap {CANCEL_CONFIGMAP} failed: {mapped.message}",
                         reason=mapped.reason, invalid=mapped.invalid)
        self.verb = verb
        self.cause = cause


@dataclass(frozen=True)
class KJob:
    """A lab segment Job as listed. ``labels`` lets a reconcile pass prove ownership."""

    name: str
    job_id: str
    segment: int
    phase: JobPhase
    labels: dict[str, str] = field(default_factory=dict)
    uid: str | None = None
    #: ``spec.suspend`` (or a ``Suspended=True`` condition): an admission controller such as
    #: Kueue holds the Job -- no pod exists until it lets it go. The lab never suspends one.
    suspended: bool = False
    #: What the Job was created with (final2 M5: an adopted segment's close and deadline):
    #: ``metadata.creationTimestamp``, ``spec.activeDeadlineSeconds`` and its ``run``
    #: container's ``LAB_WINDOW_CLOSE_AT``. ``None`` when not readable.
    created_at: datetime | None = None
    deadline_s: int | None = None
    close_at: datetime | None = None


class PodIssue(NamedTuple):
    """Why a segment Job has no running pod, in the cluster's words (:meth:`KubeOps.pod_issue`).

    ``reason`` is ``Unschedulable``, ``FailedCreate``, or a container's waiting reason
    (:data:`CONTAINER_WAITING_REASONS`); ``message`` is what the cluster said. ``scale_up``: the
    cluster autoscaler has said, in the namespace's Events of the last
    :data:`SCALE_UP_RECENT_S`, that it is adding a node (a ``TriggeredScaleUp`` on *any* pod: a
    pod that fits a node already being added gets none of its own, I-1), so a scheduling refusal
    is not the last word."""

    reason: str
    message: str
    #: ``None``: the Events could not be read, so whether a scale-up is under way is unknown.
    scale_up: bool | None = False

    @property
    def text(self) -> str:
        """What ``lab status`` shows. A scheduling or create message says what it is on its own
        (``0/12 nodes are available: ...``, ``Error creating: ... exceeded quota``); a container's
        does not (``secret "x" not found``), so it is prefixed with its reason."""
        if self.reason in CONTAINER_WAITING_REASONS:
            return f"{self.reason}: {self.message}"
        return self.message

    @property
    def never_fits(self) -> str | None:
        """What makes this pod impossible as specified -- ``"selector"``/``"taint"`` (joined by
        ``+``) for a scheduling refusal in which every node is rejected only for its labels or
        an untolerated taint (:func:`static_scheduling_refusal`), ``"quota"``/``"limitrange"``/
        ``"quota_must_specify"`` for an admission refusal (:func:`static_admission_refusal`) --
        or ``None``: a condition that can pass (capacity in use, a node not ready, preemption,
        a scale-up under way)."""
        if self.reason in ("Unschedulable", "FailedScheduling"):
            if self.scale_up is not False:
                return None
            kinds = static_scheduling_refusal(self.message)
            return "+".join(kinds) if kinds else None
        if self.reason == "FailedCreate":
            return static_admission_refusal(self.message)
        return None

    @property
    def node_fit(self) -> bool:
        """:attr:`never_fits` is about the *nodes* (``selector``/``taint``): a node that fits can
        still arrive -- a pool scaled from zero riding another pod's scale-up, a replaced node,
        a GPU operator still labelling a new one -- so the controller holds it for
        :data:`~lab.openshift.controller.NODE_FIT_PATIENCE` before believing it (I-1). An
        admission refusal (quota hard limit, LimitRange) cannot change by itself."""
        never = self.never_fits
        return never is not None and set(never.split("+")) <= NODE_FIT_KINDS

    @property
    def definitive(self) -> bool:
        """A pod that cannot start as specified and will not by waiting: a Secret the job names
        does not exist; no node will ever take it (:attr:`never_fits`); admission will never let
        it be created. It holds its model's cap (and, scheduled, its GPUs) for nothing."""
        return self.reason in DEFINITIVE_WAITING_REASONS or self.never_fits is not None


#: The cluster autoscaler's Event on a pod it is adding a node for.
SCALE_UP_EVENT = "TriggeredScaleUp"
#: A ``TriggeredScaleUp`` anywhere in the namespace this recent means a node may be on its way
#: for a pod refused only for its labels or a taint (I-1): the autoscaler gives a pod that fits
#: an *upcoming* node no Event of its own.
SCALE_UP_RECENT_S = 15 * 60
#: :attr:`PodIssue.never_fits` kinds about the nodes, which a node that arrives can change.
NODE_FIT_KINDS = frozenset({"selector", "taint"})
#: At most this many ``TriggeredScaleUp`` Events are read; a longer list is itself evidence.
SCALE_UP_EVENTS_LIMIT = 500
#: Container waiting reasons that keep a *scheduled* pod -- holding its GPUs -- from running.
CONTAINER_WAITING_REASONS = frozenset(
    {"ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError", "CreateContainerError"}
)
#: The ones that are the job's own mistake, not a passing condition: an image pull can recover (a
#: registry blip), a missing Secret or ConfigMap reference does not.
DEFINITIVE_WAITING_REASONS = frozenset({"CreateContainerConfigError"})

# The scheduler's ``PodScheduled=False`` / ``FailedScheduling`` message: ``0/N nodes are
# available: <count> <why>, <count> <why>. preemption: ...`` -- each ``why`` one filter's verdict
# on that many nodes. Only the part before ``preemption:`` says why the nodes refused.
_SCHED_HEAD = re.compile(r"(?s)\b0/(?P<nodes>\d+) nodes are available:\s*(?P<why>.*)")
_SCHED_SPLIT = re.compile(r",\s*(?=\d+\s)")
_SCHED_SELECTOR = re.compile(r"\d+ node\(s\) didn't match (?:Pod's |pod's )?node "
                             r"(?:affinity/selector|selector|affinity)\.?$")
_SCHED_TAINT = re.compile(r"\d+ node\(s\) had (?:untolerated taint\(?s?\)?|taint) "
                          r"\{(?P<key>[^:}]*)")
#: Taints a node carries while a condition lasts (not ready, cordoned, under pressure, being
#: drained by the autoscaler): a pod refused for one of them can be placed once it clears.
_PASSING_TAINT_PREFIXES = ("node.kubernetes.io/", "node.cloudprovider.kubernetes.io/",
                           "node.cluster.x-k8s.io/", "node.openshift.io/")
_PASSING_TAINTS = frozenset({"ToBeDeletedByClusterAutoscaler",
                             "DeletionCandidateOfClusterAutoscaler"})


def static_scheduling_refusal(message: str) -> list[str] | None:
    """``["selector"]``, ``["taint"]`` or both when the scheduler rejected *every* node only for
    its labels (node affinity / selector) or for a taint the pod does not tolerate -- a static
    fact no amount of waiting changes -- else ``None``: any node rejected for capacity
    (``Insufficient ...``, ``Too many pods``), for a passing condition (a not-ready, cordoned or
    draining node's taint, ``were unschedulable``), for anything this does not recognise, or a
    message in another shape. Errs towards ``None``: that only keeps the job waiting."""
    m = _SCHED_HEAD.search(message)
    if m is None or int(m["nodes"]) == 0:
        return None
    why = m["why"].split("preemption:", 1)[0].strip().rstrip(".").strip()
    kinds: set[str] = set()
    for part in filter(None, (p.strip() for p in _SCHED_SPLIT.split(why))):
        if _SCHED_SELECTOR.match(part):
            kinds.add("selector")
            continue
        taint = _SCHED_TAINT.match(part)
        if taint is None:
            return None
        key = taint["key"].strip()
        if key in _PASSING_TAINTS or key.startswith(_PASSING_TAINT_PREFIXES):
            return None
        kinds.add("taint")
    return sorted(kinds) or None


# The quota admission plugin's refusal (``exceeded quota: NAME, requested: R=X[,...], used:
# R=Y[,...], limited: R=Z[,...]``) and a quota that tracks a resource the pod does not set.
_QUOTA_REFUSAL = re.compile(r"exceeded quota: (?P<name>[^,\s]+), requested: (?P<requested>\S+), "
                            r"used: (?P<used>\S*), limited: (?P<limited>\S+)")
_QUOTA_MUST_SPECIFY = re.compile(r"failed quota: [^:\s]+: must specify ")
# The LimitRanger admission plugin's refusal: ``maximum cpu usage per Container is 4, but limit
# is 8``, ``minimum memory usage per Pod is ...``, ``cpu max limit to request ratio per ...``.
_LIMIT_RANGE = re.compile(r"(?:maximum|minimum) \S+ usage per (?:Container|Pod) is "
                          r"|max limit to request ratio per (?:Container|Pod) is ")
# The Priority and RuntimeClass admission plugins' refusals of a name that exists nowhere
# (``LAB_OCP_POD_OVERRIDES``' priorityClassName/runtimeClassName, m-2).
_NO_PRIORITY_CLASS = re.compile(r"no PriorityClass with name \S+ was found")
_NO_RUNTIME_CLASS = re.compile(r'RuntimeClass "[^"]*" not found')

_QUANTITY = re.compile(r"\s*([0-9]*\.?[0-9]+)\s*([A-Za-z]*)\s*")
_QUANTITY_UNITS = {"": 1.0, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15,
                   "E": 1e18, "Ki": 2.0**10, "Mi": 2.0**20, "Gi": 2.0**30, "Ti": 2.0**40,
                   "Pi": 2.0**50, "Ei": 2.0**60}


def parse_quantity(text: str) -> float:
    """A Kubernetes quantity (``500m``, ``32Gi``, ``4``) as a float. Raises ``ValueError``."""
    m = _QUANTITY.fullmatch(text)
    if not m or m.group(2) not in _QUANTITY_UNITS:
        raise ValueError(f"unreadable quantity {text!r}")
    return float(m.group(1)) * _QUANTITY_UNITS[m.group(2)]


def _quota_items(text: str) -> dict[str, str] | None:
    out: dict[str, str] = {}
    for item in filter(None, text.split(",")):
        key, sep, value = item.partition("=")
        if not sep or not key:
            return None
        out[key] = value
    return out


def quota_over_hard(message: str) -> list[str] | None:
    """The resources a quota refusal says were requested *above the quota's hard limit* --
    ``limited``, not what is in use -- so the pod can never fit while that quota stands; ``None``
    when none was (the quota is merely full now: it frees as other pods end) or ``message`` is
    not such a refusal in a shape this reads."""
    m = _QUOTA_REFUSAL.search(message)
    if m is None:
        return None
    requested, limited = _quota_items(m["requested"]), _quota_items(m["limited"])
    if not requested or limited is None:
        return None
    over: list[str] = []
    for res, asked in requested.items():
        try:
            if res in limited and parse_quantity(asked) > parse_quantity(limited[res]):
                over.append(res)
        except ValueError:
            return None
    return over or None


def static_admission_refusal(message: str) -> str | None:
    """``"quota"`` (a request over a quota's hard limit, :func:`quota_over_hard`),
    ``"quota_must_specify"`` (a quota tracking a resource the pod does not set: ``must specify
    limits.ephemeral-storage``) or ``"limitrange"`` (a LimitRange's per-Container/Pod minimum,
    maximum or ratio), ``"priority_class"``/``"runtime_class"`` (the pod names one that does not
    exist: a ``LAB_OCP_POD_OVERRIDES`` mistake) for a create refusal that will be repeated for
    as long as the namespace's policy stands; ``None`` for anything else, a quota that is only
    full now included."""
    if quota_over_hard(message):
        return "quota"
    if _QUOTA_MUST_SPECIFY.search(message):
        return "quota_must_specify"
    if _LIMIT_RANGE.search(message):
        return "limitrange"
    if _NO_PRIORITY_CLASS.search(message):
        return "priority_class"
    if _NO_RUNTIME_CLASS.search(message):
        return "runtime_class"
    return None


@dataclass(frozen=True)
class KPod:
    name: str
    phase: JobPhase  # pending | running | succeeded | failed
    # How the ``run`` container last terminated (``OOMKilled``, ``Error``, ``Completed``...) and
    # its exit code; else the pod's own reason (``DeadlineExceeded``). ``None`` when it has not.
    reason: str | None = None
    exit_code: int | None = None


class KubeOps(Protocol):
    def list_lab_jobs(self) -> list[KJob]: ...

    def create_job(self, manifest: dict[str, Any]) -> None: ...

    def delete_job(self, name: str) -> None:
        """Delete with foreground propagation; a missing Job raises ``KubeError(404)``."""
        ...

    def pods_for(self, job_name: str) -> list[KPod]: ...

    def read_configmap(self, name: str) -> dict[str, str] | None:
        """The ConfigMap's data, ``None`` if it does not exist."""
        ...

    def emit_event(self, job_name: str, reason: str, message: str, *,
                   uid: str | None = None) -> None:
        """A ``Warning`` Event on the Job (``uid``, when known, pins this very object)."""
        ...

    def mark_cancelled(self, job_id: str, value: str) -> None:
        """Add ``job_id: value`` to ConfigMap :data:`CANCEL_CONFIGMAP` (created if missing), so
        the controller never starts the job again: what makes deleting its Job final. Raises
        :class:`CancelMarkError` (a :class:`KubeError`). See :func:`write_cancel_mark`."""
        ...

    def pod_issue(self, job_name: str) -> PodIssue | None:
        """Why the Job has no running pod, as the cluster words it: a Pending pod's
        ``PodScheduled=False`` message (``0/12 nodes are available: 12 Insufficient
        nvidia.com/gpu``); a scheduled Pending pod's container stuck waiting
        (:data:`CONTAINER_WAITING_REASONS`: an image that won't pull, a Secret that doesn't
        exist); or -- no pod at all -- the newest ``FailedCreate`` Event on the Job (``exceeded
        quota: ...``). ``None`` otherwise, and on any error: a diagnostic never raises."""
        ...

    def segment_record_from_log(self, job_name: str, segment: int) -> dict[str, Any] | None:
        """The wrapper's record of ``segment``, read from the pod log of the Job ``job_name``
        (the last :data:`~lab.openshift.wrapper.RECORD_LOG_PREFIX` line for that segment, see
        :func:`record_from_log`); the fallback when the volume does not show it. Only the Job's
        own pods are read, so a Job that is gone has no log. ``None`` otherwise, and on any
        error: never raises."""
        ...


# ---------------------------------------------------------------- pure mapping


def job_phase(status: Any) -> JobPhase:
    """A Job's ``status`` -> phase. ``Failed``/``FailureTarget`` with reason ``DeadlineExceeded``
    is ``deadline_exceeded``; ``Complete``/``SuccessCriteriaMet`` is ``succeeded``; otherwise a
    ready pod means ``running`` and anything else ``pending``. (A 404 is ``missing``; the caller
    decides that, since there is no status to read.)"""
    conditions = [c for c in (getattr(status, "conditions", None) or [])
                  if getattr(c, "status", None) == "True"]
    for c in conditions:
        if getattr(c, "type", None) in ("Failed", "FailureTarget"):
            return "deadline_exceeded" if getattr(c, "reason", None) == "DeadlineExceeded" else "failed"
    for c in conditions:
        if getattr(c, "type", None) in ("Complete", "SuccessCriteriaMet"):
            return "succeeded"
    if (getattr(status, "ready", None) or 0) > 0:
        return "running"
    return "pending"


def pod_phase(phase: str | None) -> JobPhase:
    """A pod's ``status.phase`` -> phase. ``Unknown`` (node unreachable) reads as ``running``:
    the pod may still hold its GPUs."""
    return {
        "Pending": "pending",
        "Running": "running",
        "Succeeded": "succeeded",
        "Failed": "failed",
    }.get(phase or "", "running")  # type: ignore[return-value]


def kjob_from(obj: Any) -> KJob | None:
    """A listed Job -> :class:`KJob`; ``None`` for a lab object that is not a segment Job,
    including one whose ``lab-segment`` is missing or not a number >= 1 (never a stray)."""
    meta = getattr(obj, "metadata", None)
    labels = {str(k): str(v) for k, v in (getattr(meta, "labels", None) or {}).items()}
    job_id = labels.get("lab-job-id")
    name = getattr(meta, "name", None)
    raw = labels.get("lab-segment", "")
    if not job_id or not name or not raw.isdigit() or int(raw) < 1:
        return None
    uid = getattr(meta, "uid", None)
    status = getattr(obj, "status", None)
    suspended = getattr(getattr(obj, "spec", None), "suspend", None) is True or any(
        getattr(c, "type", None) == "Suspended" and getattr(c, "status", None) == "True"
        for c in (getattr(status, "conditions", None) or []))
    spec = getattr(obj, "spec", None)
    created = getattr(meta, "creation_timestamp", None)
    deadline = getattr(spec, "active_deadline_seconds", None)
    return KJob(str(name), job_id, int(raw), job_phase(status), labels,
                str(uid) if uid else None, suspended,
                created_at=_aware(created) if isinstance(created, datetime) else None,
                deadline_s=deadline if type(deadline) is int else None,
                close_at=_close_of(getattr(getattr(spec, "template", None), "spec", None)))


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo is not None else t.replace(tzinfo=UTC)


def _close_of(pod_spec: Any) -> datetime | None:
    """``LAB_WINDOW_CLOSE_AT`` of a segment pod template's ``run`` container, parsed."""
    for c in getattr(pod_spec, "containers", None) or []:
        if getattr(c, "name", None) != RUN_CONTAINER:
            continue
        for e in getattr(c, "env", None) or []:
            if getattr(e, "name", None) == "LAB_WINDOW_CLOSE_AT":
                try:
                    return _aware(datetime.fromisoformat(str(getattr(e, "value", ""))))
                except ValueError:
                    return None
    return None


#: Where an exception means the request went out (or tried to): the HTTP stack under the client,
#: and the JSON of a reply. Never the request's own fault.
_NOT_THE_REQUEST = frozenset({"urllib3", "http", "ssl", "socket", "requests", "websocket",
                              "aiohttp", "json"})


def _chain(exc: BaseException) -> list[BaseException]:
    """``exc`` and what it was raised from or while handling, outermost first."""
    out: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and len(out) < 16 and all(cur is not e for e in out):
        out.append(cur)
        cur = cur.__cause__ or cur.__context__
    return out


#: How a 2xx reply the client could not read is worded (M1): no answer, not a refusal.
REPLY_UNREADABLE = "the server's reply could not be read"
#: A pydantic ``ValidationError``'s title when kubernetes >= 37 validated a call's arguments
#: (``BatchV1Api.create_namespaced_job``); a reply's model is titled by its class (``V1JobList``).
_API_METHOD = re.compile(r"[A-Za-z0-9_]+Api\.[A-Za-z0-9_]+")


def _validation_title(exc: BaseException) -> str | None:
    """A pydantic ``ValidationError``'s ``title`` (what was validated); ``None`` for anything
    else."""
    title = getattr(exc, "title", None)
    return title if isinstance(title, str) and callable(getattr(exc, "errors", None)) else None


def _deserializing(exc: BaseException) -> bool:
    """Whether ``exc`` was raised while the client was turning a reply into its models: a
    ``deserialize`` frame of ``kubernetes.client.api_client`` on its traceback. Both 36 and 37
    deserialize there, and only once an answer has arrived."""
    tb = exc.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        if (frame.f_globals.get("__name__") == "kubernetes.client.api_client"
                and "deserialize" in frame.f_code.co_name):
            return True
        tb = tb.tb_next
    return False


def reply_unreadable(exc: BaseException) -> bool:
    """Whether a ``TypeError``/``ValueError`` is the client failing to *read* an answer -- a 2xx
    reply that does not fit its model (a type drift, an intermediary's ``200 text/html``) -- not
    refusing a request (M1). It must have been raised while deserializing a reply
    (:func:`_deserializing`); a pydantic error (kubernetes >= 37) must also be titled by a model,
    never by an API method, which is how 37 titles an argument it refuses. Without that evidence
    it is not called a reply: a refusal read as "no answer" is retried forever (F13)."""
    if not isinstance(exc, (TypeError, ValueError)) or not _deserializing(exc):
        return False
    title = _validation_title(exc)
    return title is None or _API_METHOD.fullmatch(title) is None


def refused_by_client(exc: BaseException) -> bool:
    """Whether the client refused to send the request at all: kubernetes >= 37 validates every
    call's arguments (a pydantic ``ValidationError``, which is a ``ValueError``, titled by the API
    method), and a ``TypeError``/``ValueError`` of the client's own code (an argument it cannot
    take) is the same verdict. Never a reply it could not read (:func:`reply_unreadable`), nor
    anything of -- or raised while handling -- the network stack or an API answer (an
    ``OSError``, a module of :data:`_NOT_THE_REQUEST`, anything carrying an HTTP ``status``, the
    client's answer-less ``status=0`` included): urllib3 has ``ValueError`` subclasses of its own,
    and those are "no answer"."""
    if not isinstance(exc, (TypeError, ValueError)) or reply_unreadable(exc):
        return False
    for e in _chain(exc):
        if isinstance(e, OSError) or getattr(e, "status", None) is not None:
            return False
        if type(e).__module__.split(".")[0] in _NOT_THE_REQUEST:
            return False
    return True


def _refusal_text(exc: BaseException) -> str:
    """A client-side refusal in one line: a pydantic error's first problem as ``location:
    message`` (``body.spec.template.spec.containers.0.resources.limits.`nvidia.com/gpu`: Input
    should be a valid string``), with how many more; else the exception's first line."""
    errors = getattr(exc, "errors", None)
    found: list[Any] = []
    if callable(errors):
        try:
            found = list(errors())
        except Exception:  # noqa: BLE001 — not pydantic's after all: its text, below
            found = []
    if found and isinstance(found[0], dict):
        first = found[0]
        loc = ".".join(f"`{p}`" if isinstance(p, str) and "." in p else str(p)
                       for p in first.get("loc") or ())
        msg = str(first.get("msg") or type(exc).__name__)
        more = f" (and {len(found) - 1} more)" if len(found) > 1 else ""
        return f"{loc}: {msg}{more}" if loc else f"{msg}{more}"
    lines = str(exc).strip().splitlines()
    return lines[0] if lines else type(exc).__name__


def kube_error(exc: BaseException) -> KubeError:
    """Any client exception -> :class:`KubeError`: the HTTP status when there was one;
    ``invalid`` when the client refused to send the request (:func:`refused_by_client` --
    definitive, never "no answer"); a reply it could not read (:func:`reply_unreadable`) is no
    answer, worded :data:`REPLY_UNREADABLE` with the model and the first problem; else no
    answer."""
    if isinstance(exc, KubeError):
        return exc
    if refused_by_client(exc):
        return KubeError(None, _refusal_text(exc)[:500], invalid=True)
    if reply_unreadable(exc):
        title = _validation_title(exc)
        what = f"{title}: {_refusal_text(exc)}" if title else _refusal_text(exc)
        return KubeError(None, f"{REPLY_UNREADABLE}: {what}"[:500])
    status = getattr(exc, "status", None)
    code = status if isinstance(status, int) and status > 0 else None
    raw_reason = getattr(exc, "reason", None)
    message = str(raw_reason or type(exc).__name__)
    body = getattr(exc, "body", None)
    if body:
        try:
            message = str(json.loads(body).get("message") or message)
        except (ValueError, TypeError, AttributeError):
            pass
    reason = str(raw_reason)[:80] if code is not None and raw_reason else ""
    return KubeError(code, message[:500], reason=reason)


def write_cancel_mark(core: Any, namespace: str, job_id: str, value: str, *,
                      request_timeout: Any = API_TIMEOUT) -> None:
    """Add ``job_id: value`` to ConfigMap :data:`CANCEL_CONFIGMAP` with the ``CoreV1Api``
    ``core``: a merge patch, a create when the ConfigMap is missing, and the patch again when a
    concurrent create won the race. The one writer of a cancel mark -- ``lab cancel``
    (:func:`lab.openshift.client.cancel_on_cluster`) and ``lab reconcile``
    (:meth:`KubeOps.mark_cancelled`) both go through it. Raises :class:`CancelMarkError`.

    "Missing" is judged on the client exception's own status, before any mapping: a real API
    server answers it with a ``Status`` body, which the controller client's mapping reads as "no
    controller answers here"."""
    body = {"data": {job_id: value}}
    bound = {"_request_timeout": request_timeout}
    try:
        core.patch_namespaced_config_map(CANCEL_CONFIGMAP, namespace, body, **bound)
        return
    except Exception as exc:  # noqa: BLE001 — classified on its raw status
        if getattr(exc, "status", None) != 404:
            raise CancelMarkError("patch", exc) from exc
    try:
        core.create_namespaced_config_map(namespace, {
            "apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": CANCEL_CONFIGMAP, "namespace": namespace,
                         "labels": dict(MANAGED_BY)},
            "data": {job_id: value},
        }, **bound)
        return
    except Exception as exc:  # noqa: BLE001 — classified on its raw status
        if getattr(exc, "status", None) != 409:
            raise CancelMarkError("create", exc) from exc
    try:
        core.patch_namespaced_config_map(CANCEL_CONFIGMAP, namespace, body, **bound)
    except Exception as exc:  # noqa: BLE001
        raise CancelMarkError("patch", exc) from exc


def pending_pod_issue(pod: Any) -> PodIssue | None:
    """Why a ``Pending`` pod is not running: its ``PodScheduled=False`` condition, else a
    container (init or regular) waiting for a reason in :data:`CONTAINER_WAITING_REASONS`.
    ``None`` for any other pod (running, finished, or Pending for an ordinary reason such as
    ``ContainerCreating``)."""
    status = getattr(pod, "status", None)
    if getattr(status, "phase", None) != "Pending":
        return None
    conditions = getattr(status, "conditions", None) or []
    for c in conditions:
        if getattr(c, "type", None) == "PodScheduled" and getattr(c, "status", None) == "False":
            text = getattr(c, "message", None) or getattr(c, "reason", None)
            return PodIssue("Unschedulable", str(text) if text else "the pod cannot be scheduled")
    scheduler = getattr(getattr(pod, "spec", None), "scheduler_name", None)
    if (isinstance(scheduler, str) and scheduler not in ("", DEFAULT_SCHEDULER)
            and not any(getattr(c, "type", None) == "PodScheduled" for c in conditions)):
        # m-2: no scheduler has looked at it -- one a schedulerName override names that nothing
        # serves leaves it here with no condition at all. Not definitive: we cannot see whether
        # that scheduler exists, and one being restarted comes back.
        return PodIssue(NOT_PICKED_UP, f"no scheduler has picked the pod up yet: is "
                        f"schedulerName {scheduler!r} served on this cluster? "
                        "(LAB_OCP_POD_OVERRIDES)")
    for cs in [*(getattr(status, "init_container_statuses", None) or []),
               *(getattr(status, "container_statuses", None) or [])]:
        waiting = getattr(getattr(cs, "state", None), "waiting", None)
        reason = getattr(waiting, "reason", None)
        if reason in CONTAINER_WAITING_REASONS:
            return PodIssue(str(reason), str(getattr(waiting, "message", None) or reason))
    return None


#: The segment pod's main container (:func:`lab.openshift.objects.segment_job`).
RUN_CONTAINER = "run"
#: The scheduler a pod with no ``schedulerName`` gets.
DEFAULT_SCHEDULER = "default-scheduler"
#: :attr:`PodIssue.reason` of a Pending pod no scheduler has looked at (``schedulerName``).
NOT_PICKED_UP = "NotPickedUp"


def pod_termination(pod: Any) -> tuple[str | None, int | None]:
    """``(reason, exit code)`` of how a pod's ``run`` container last terminated -- its current
    ``state.terminated``, else ``lastState.terminated`` -- else ``(pod status reason, None)`` (a
    pod ended by its deadline reads ``DeadlineExceeded``); ``(None, None)`` when nothing says."""
    status = getattr(pod, "status", None)
    statuses = list(getattr(status, "container_statuses", None) or [])
    main = next((c for c in statuses if getattr(c, "name", None) == RUN_CONTAINER),
                statuses[0] if statuses else None)
    for state in (getattr(main, "state", None), getattr(main, "last_state", None)):
        term = getattr(state, "terminated", None)
        if term is not None:
            reason = getattr(term, "reason", None)
            code = getattr(term, "exit_code", None)
            return (str(reason) if reason else None,
                    code if isinstance(code, int) and not isinstance(code, bool) else None)
    reason = getattr(status, "reason", None)
    return (str(reason) if isinstance(reason, str) and reason else None), None


def record_from_log(text: str, segment: int) -> dict[str, Any] | None:
    """The last whole record of ``segment`` in a pod log: a line carrying
    :data:`~lab.openshift.wrapper.RECORD_LOG_PREFIX` followed by a JSON object whose ``segment``
    is that number. The prefix is looked for anywhere in the line (an entrypoint's last output
    may lack a newline); a torn or foreign line is skipped."""
    found: dict[str, Any] | None = None
    for line in text.splitlines():
        at = line.rfind(RECORD_LOG_PREFIX)
        if at < 0:
            continue
        try:
            obj = json.loads(line[at + len(RECORD_LOG_PREFIX):])
        except ValueError:
            continue
        if isinstance(obj, dict) and type(obj.get("segment")) is int and obj["segment"] == segment:
            found = obj
    return found


def _created(obj: Any) -> datetime:
    value = getattr(getattr(obj, "metadata", None), "creation_timestamp", None)
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.min.replace(tzinfo=UTC)


def _log_text(reply: Any) -> str:
    """A pod log read with ``_preload_content=False`` (the raw response, so the client never
    tries to parse it as JSON) -> its text."""
    try:
        data = getattr(reply, "data", reply)
        return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
    finally:
        release = getattr(reply, "release_conn", None)
        if callable(release):
            release()


def _event_time(ev: Any) -> datetime:
    """When an Event last happened: ``lastTimestamp``, else ``eventTime`` (events.k8s.io), else
    its first or creation time; the earliest possible time when it carries none."""
    meta = getattr(ev, "metadata", None)
    for value in (getattr(ev, "last_timestamp", None), getattr(ev, "event_time", None),
                  getattr(ev, "first_timestamp", None), getattr(meta, "creation_timestamp", None)):
        if isinstance(value, datetime):
            return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.min.replace(tzinfo=UTC)


def recent_scale_up(events: Any, now: datetime, *,
                    within_s: float = SCALE_UP_RECENT_S) -> bool:
    """Whether ``events`` (a namespace's) hold a ``TriggeredScaleUp`` from the last
    ``within_s`` before ``now`` (I-1). Errs towards ``True`` -- that only keeps a job waiting:
    an Event that carries no time, or one from "the future" (the API server's clock ahead of
    ours), counts."""
    horizon = now - timedelta(seconds=within_s)
    for ev in events or []:
        if getattr(ev, "reason", None) != SCALE_UP_EVENT:
            continue
        when = _event_time(ev)
        if when == datetime.min.replace(tzinfo=UTC) or when >= horizon:
            return True
    return False


def newest_failed_create(events: Any) -> PodIssue | None:
    """The newest ``FailedCreate`` Event among ``events``."""
    failed = [e for e in events or [] if getattr(e, "reason", None) == "FailedCreate"]
    if not failed:
        return None
    newest = max(failed, key=_event_time)
    return PodIssue("FailedCreate", str(getattr(newest, "message", None) or "FailedCreate"))


# ---------------------------------------------------------------- the controller, seen by setup
#
# What ``lab openshift setup`` reads while it waits for the controller to answer (F18): enough to
# say *why* it is not ready -- and to stop waiting the moment the cluster says it never will.
# Read-only calls only, each bounded; a read that fails is a field left unknown, never an error.

#: The controller's Deployment, the selector of its pods, and the shared volume's claim
#: (:func:`lab.openshift.objects.namespace_objects`).
CONTROLLER_DEPLOYMENT = "lab-controller"
CONTROLLER_PODS = "app=lab-controller"
DATA_CLAIM = "lab-data"
#: ``_request_timeout`` of setup's reads: shorter than :data:`API_TIMEOUT`, since setup re-reads
#: every few seconds against its own deadline.
VIEW_TIMEOUT = (5, 10)
#: At most this many of a waiting pod's Events are read (one pod has a handful).
POD_EVENTS_LIMIT = 100


@dataclass(frozen=True)
class Termination:
    """How a container instance ended: its reason (``Error``, ``OOMKilled``...), exit code and
    ``finishedAt`` (``None``: not said) -- so setup can tell a crash from before its apply."""

    reason: str | None
    exit_code: int | None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class ControllerView:
    """The controller as the cluster shows it, in plain values (``None``: not said, or the read
    failed -- named in ``unreadable``).

    ``pod`` is the newest *current* controller pod: not being deleted, and made from the
    template setup just applied (its :data:`~lab.openshift.objects.CONFIG_HASH_ANNOTATION`), so
    a crash-looping pod of the previous template on its way out is never the news. The container
    fields are its controller container's; ``deployment_observed`` says the Deployment
    controller has acted on the applied spec (only then is its ``replica_failure`` -- the
    ``ReplicaFailure`` condition: pods cannot be created -- about it), and
    ``replica_failure_at`` is when that condition was last set (a condition set before setup's
    apply may be stale: it stays until the ReplicaSet retries). ``mount_failure`` is the newest
    ``FailedMount``/``FailedAttachVolume`` Event's message of a current pod still ``Pending``
    (its volumes cannot be mounted: it waits in ``ContainerCreating``)."""

    deployment_observed: bool = False
    replica_failure: str | None = None
    replica_failure_at: datetime | None = None
    pod: str | None = None
    pod_phase: str | None = None
    unschedulable: str | None = None
    ready: bool = False
    restarts: int = 0
    waiting: tuple[str, str] | None = None  # (reason, message)
    running: bool = False
    terminated: Termination | None = None  # the current state
    last_terminated: Termination | None = None  # the previous instance
    pvc_phase: str | None = None
    pvc_failure: str | None = None  # the newest ProvisioningFailed Event's message
    mount_failure: str | None = None
    unreadable: tuple[str, ...] = ()


def _termination(state: Any) -> Termination | None:
    term = getattr(state, "terminated", None)
    if term is None:
        return None
    reason = getattr(term, "reason", None)
    code = getattr(term, "exit_code", None)
    finished = getattr(term, "finished_at", None)
    return Termination(str(reason) if reason else None,
                       code if isinstance(code, int) and not isinstance(code, bool) else None,
                       _aware(finished) if isinstance(finished, datetime) else None)


def _observed(deployment: Any) -> bool:
    """Whether the Deployment controller has acted on the Deployment's current spec."""
    generation = getattr(getattr(deployment, "metadata", None), "generation", None)
    seen = getattr(getattr(deployment, "status", None), "observed_generation", None)
    if not isinstance(generation, int) or not isinstance(seen, int):
        return False
    return seen >= generation


def _replica_failure(deployment: Any) -> tuple[str | None, datetime | None]:
    """The ``ReplicaFailure=True`` condition's message and when it was last set (its
    ``lastUpdateTime``, else ``lastTransitionTime``; ``None`` when it says neither)."""
    for c in getattr(getattr(deployment, "status", None), "conditions", None) or []:
        if getattr(c, "type", None) == "ReplicaFailure" and getattr(c, "status", None) == "True":
            text = getattr(c, "message", None) or getattr(c, "reason", None)
            at = None
            for value in (getattr(c, "last_update_time", None),
                          getattr(c, "last_transition_time", None)):
                if isinstance(value, datetime):
                    at = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
                    break
            return (str(text) if text else "ReplicaFailure"), at
    return None, None


#: A pod's Events that say its volumes cannot be mounted (it then waits in ``ContainerCreating``).
MOUNT_FAILURES = frozenset({"FailedMount", "FailedAttachVolume"})


def _newest_mount_failure(events: Any, uid: str | None) -> str | None:
    """The newest ``FailedMount``/``FailedAttachVolume`` Event's message -- of the pod ``uid``
    when known."""
    found = [e for e in events or [] if getattr(e, "reason", None) in MOUNT_FAILURES
             and (uid is None or getattr(getattr(e, "involved_object", None), "uid", None)
                  in (None, uid))]
    if not found:
        return None
    newest = max(found, key=_event_time)
    return str(getattr(newest, "message", None) or getattr(newest, "reason", None))


def _not_started(pod: Any) -> bool:
    """A pod still ``Pending`` with no container running: what a volume that cannot be mounted
    leaves (``ContainerCreating``). Only then are its Events read."""
    status = getattr(pod, "status", None)
    if getattr(status, "phase", None) != "Pending":
        return False
    return not any(getattr(getattr(c, "state", None), "running", None) is not None
                   for c in getattr(status, "container_statuses", None) or [])


def _current_pod(pods: Any, template_hash: str | None) -> Any:
    """The newest pod not being deleted and (with ``template_hash``) made from that template."""
    current = []
    for p in pods or []:
        meta = getattr(p, "metadata", None)
        if getattr(meta, "deletion_timestamp", None) is not None:
            continue
        annotations = getattr(meta, "annotations", None) or {}
        if template_hash is not None and annotations.get(CONFIG_HASH_ANNOTATION) != template_hash:
            continue
        current.append(p)
    return max(current, key=_created) if current else None


def _newest_provisioning_failure(events: Any, uid: str | None) -> str | None:
    """The newest ``ProvisioningFailed`` Event's message -- of the claim ``uid`` when known (an
    earlier claim of the same name has other Events)."""
    found = [e for e in events or [] if getattr(e, "reason", None) == "ProvisioningFailed"
             and (uid is None or getattr(getattr(e, "involved_object", None), "uid", None)
                  in (None, uid))]
    if not found:
        return None
    newest = max(found, key=_event_time)
    return str(getattr(newest, "message", None) or "ProvisioningFailed")


def controller_view_from(deployment: Any, pods: Any, pvc: Any, pvc_events: Any, *,
                         template_hash: str | None,
                         unreadable: tuple[str, ...] = (),
                         pod_events: Any = None) -> ControllerView:
    """Read the client's objects (by attribute, defensively: any field may be ``None``) into a
    :class:`ControllerView`. ``deployment``/``pvc`` are ``None`` when they could not be read;
    ``pod_events`` are the current pod's Events (read only while it has not started)."""
    pvc_status = getattr(pvc, "status", None)
    pvc_phase = getattr(pvc_status, "phase", None)
    pvc_uid = getattr(getattr(pvc, "metadata", None), "uid", None)
    replica_failure, replica_failure_at = _replica_failure(deployment)
    fields: dict[str, Any] = {
        "deployment_observed": _observed(deployment),
        "replica_failure": replica_failure,
        "replica_failure_at": replica_failure_at,
        "pvc_phase": str(pvc_phase) if pvc_phase else None,
        "pvc_failure": (None if pvc is None or pvc_phase == "Bound"
                        else _newest_provisioning_failure(pvc_events,
                                                          str(pvc_uid) if pvc_uid else None)),
        "unreadable": unreadable,
    }
    pod = _current_pod(pods, template_hash)
    if pod is None:
        return ControllerView(**fields)
    status = getattr(pod, "status", None)
    phase = getattr(status, "phase", None)
    unschedulable = None
    for c in getattr(status, "conditions", None) or []:
        if getattr(c, "type", None) == "PodScheduled" and getattr(c, "status", None) == "False":
            text = getattr(c, "message", None) or getattr(c, "reason", None)
            unschedulable = str(text) if text else "the pod cannot be scheduled"
    statuses = list(getattr(status, "container_statuses", None) or [])
    main = next((c for c in statuses if getattr(c, "name", None) == CONTROLLER_CONTAINER),
                statuses[0] if statuses else None)
    state = getattr(main, "state", None)
    waiting = getattr(state, "waiting", None)
    reason = getattr(waiting, "reason", None)
    restarts = getattr(main, "restart_count", None)
    pod_uid = getattr(getattr(pod, "metadata", None), "uid", None)
    mount_failure = (_newest_mount_failure(pod_events, str(pod_uid) if pod_uid else None)
                     if _not_started(pod) else None)
    return ControllerView(
        **fields,
        mount_failure=mount_failure,
        pod=str(getattr(getattr(pod, "metadata", None), "name", None) or "") or None,
        pod_phase=str(phase) if phase else None,
        unschedulable=unschedulable,
        ready=getattr(main, "ready", None) is True,
        restarts=restarts if isinstance(restarts, int) and not isinstance(restarts, bool) else 0,
        waiting=(str(reason), str(getattr(waiting, "message", None) or ""))
        if waiting is not None and reason else None,
        running=getattr(state, "running", None) is not None,
        terminated=_termination(state),
        last_terminated=_termination(getattr(main, "last_state", None)),
    )


# ---------------------------------------------------------------- the real client


def api_client(*, context: str | None = None, in_cluster: bool = False) -> Any:
    """A ``kubernetes.client.ApiClient``: the pod's ServiceAccount, or a kubeconfig context.

    In-cluster, the API server is **never reached through a proxy** (F14). The client reads
    ``HTTPS_PROXY``/``NO_PROXY`` from the environment, which is where a cluster that needs an
    egress proxy for PyPI puts it (``LAB_OCP_HTTPS_PROXY``). But the in-cluster host is
    ``https://$KUBERNETES_SERVICE_HOST:port``, a service *IP* that no ``NO_PROXY`` entry such as
    ``.svc`` matches, so every call would go to the egress proxy, which typically cannot reach a
    cluster-internal address: every call "no answer", no job ever started. The configuration is
    therefore built here (never the process-wide default) and its ``proxy`` set to ``None`` before
    the client (and its connection pool) is made from it. That one field means the same in
    kubernetes 36 and 37: 36 reads the environment once into a plain attribute, 37 into a
    property whose setter also stops it re-reading the environment when the host is set again (as
    its token refresh does). Matching the host against ``no_proxy`` instead would depend on two
    different matchers (36 uses ``requests``', 37 its own). The controller's own egress -- the
    ``uv tool install`` its container command runs -- still uses the proxy. A kubeconfig context
    (the laptop) keeps whatever proxy its environment or its ``proxy-url`` sets."""
    from kubernetes import client, config

    if in_cluster:
        cfg = client.Configuration()
        config.load_incluster_config(client_configuration=cfg)
        cfg.proxy = None  # the API server is in the cluster: never via the egress proxy
        return client.ApiClient(cfg)
    return config.new_client_from_config(context=context)


def real_kube_ops(namespace: str, *, in_cluster: bool, context: str | None = None) -> KubeOps:
    return _RealKubeOps(api_client(context=context, in_cluster=in_cluster), namespace)


def real_kube_ops_from(api: Any, namespace: str) -> KubeOps:
    """Ops over an ApiClient the caller already built (``lab doctor`` reuses its connection)."""
    return _RealKubeOps(api, namespace)


class _RealKubeOps:
    def __init__(self, api: Any, namespace: str) -> None:
        self.api = api
        self.ns = namespace

    def _batch(self) -> Any:
        from kubernetes import client

        return client.BatchV1Api(self.api)

    def _core(self) -> Any:
        from kubernetes import client

        return client.CoreV1Api(self.api)

    def list_lab_jobs(self) -> list[KJob]:
        try:
            resp = self._batch().list_namespaced_job(self.ns, label_selector=LAB_SELECTOR,
                                                     _request_timeout=API_TIMEOUT)
        except Exception as exc:
            raise kube_error(exc) from exc
        return [k for k in (kjob_from(j) for j in resp.items) if k is not None]

    def create_job(self, manifest: dict[str, Any]) -> None:
        try:
            self._batch().create_namespaced_job(self.ns, body=manifest,
                                                _request_timeout=API_TIMEOUT)
        except Exception as exc:
            raise kube_error(exc) from exc

    def delete_job(self, name: str) -> None:
        try:
            self._batch().delete_namespaced_job(name, self.ns, propagation_policy="Foreground",
                                                _request_timeout=API_TIMEOUT)
        except Exception as exc:
            raise kube_error(exc) from exc

    def pods_for(self, job_name: str) -> list[KPod]:
        try:
            resp = self._core().list_namespaced_pod(self.ns, label_selector=f"job-name={job_name}",
                                                    _request_timeout=API_TIMEOUT)
        except Exception as exc:
            raise kube_error(exc) from exc
        return [
            KPod(str(p.metadata.name), pod_phase(getattr(p.status, "phase", None)),
                 *pod_termination(p))
            for p in resp.items
        ]

    def read_configmap(self, name: str) -> dict[str, str] | None:
        try:
            cm = self._core().read_namespaced_config_map(name, self.ns,
                                                         _request_timeout=API_TIMEOUT)
        except Exception as exc:
            err = kube_error(exc)
            if err.status == 404:
                return None
            raise err from exc
        return {str(k): str(v) for k, v in (cm.data or {}).items()}

    def emit_event(self, job_name: str, reason: str, message: str, *,
                   uid: str | None = None) -> None:
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        involved = {"apiVersion": "batch/v1", "kind": "Job", "name": job_name, "namespace": self.ns}
        if uid:
            involved["uid"] = uid
        body = {
            "apiVersion": "v1",
            "kind": "Event",
            "metadata": {
                "generateName": f"{job_name}.",
                "namespace": self.ns,
                "labels": dict(MANAGED_BY),
            },
            "involvedObject": involved,
            "reason": reason,
            "message": message[:1024],
            "type": "Warning",
            "firstTimestamp": stamp,
            "lastTimestamp": stamp,
            "count": 1,
            "source": {"component": "lab-controller"},
        }
        try:
            self._core().create_namespaced_event(self.ns, body, _request_timeout=API_TIMEOUT)
        except Exception as exc:
            raise kube_error(exc) from exc

    def mark_cancelled(self, job_id: str, value: str) -> None:
        write_cancel_mark(self._core(), self.ns, job_id, value)

    def pod_issue(self, job_name: str) -> PodIssue | None:
        try:
            core = self._core()
            pods = core.list_namespaced_pod(self.ns, label_selector=f"job-name={job_name}",
                                            _request_timeout=API_TIMEOUT).items
            if pods:
                found = next(((p, i) for p in pods if (i := pending_pod_issue(p))), None)
                if found is None:
                    return None
                _pod, issue = found
                if issue.never_fits is not None and issue.reason == "Unschedulable":
                    # Every node refuses it as it is -- unless the autoscaler is adding one that
                    # will (a GPU pool scaled to zero). It says so on the pod that triggered it,
                    # not on one that rides that scale-up (I-1): any in the namespace counts.
                    # Unreadable: unknown, which is never definitive. Nodes are not read (the
                    # controller's Role is namespaced): a visible node that is NotReady or
                    # cordoned already reads as a passing condition in the scheduler's message.
                    try:
                        reply = core.list_namespaced_event(
                            self.ns, field_selector=f"reason={SCALE_UP_EVENT}",
                            limit=SCALE_UP_EVENTS_LIMIT, _request_timeout=API_TIMEOUT)
                    except Exception:  # noqa: BLE001
                        return issue._replace(scale_up=None)
                    more = getattr(getattr(reply, "metadata", None), "_continue", None)
                    if more or recent_scale_up(reply.items, datetime.now(UTC)):
                        issue = issue._replace(scale_up=True)
                return issue
            events = core.list_namespaced_event(
                self.ns,
                field_selector=f"involvedObject.kind=Job,involvedObject.name={job_name}",
                _request_timeout=API_TIMEOUT,
            ).items
            return newest_failed_create(events)
        except Exception:  # noqa: BLE001 — a diagnostic never breaks the caller
            return None

    def segment_record_from_log(self, job_name: str, segment: int) -> dict[str, Any] | None:
        try:
            core = self._core()
            pods = core.list_namespaced_pod(self.ns, label_selector=f"job-name={job_name}",
                                            _request_timeout=POD_LOG_TIMEOUT_S).items
            found = None
            for pod in sorted(pods, key=_created):  # the newest pod's record wins
                reply = core.read_namespaced_pod_log(
                    pod.metadata.name, self.ns, tail_lines=POD_LOG_TAIL_LINES,
                    _preload_content=False, _request_timeout=POD_LOG_TIMEOUT_S,
                )
                found = record_from_log(_log_text(reply), segment) or found
            return found
        except Exception:  # noqa: BLE001 — a fallback that can't answer is "no record"
            return None


# ---------------------------------------------------------------- the operator's calls
#
# What ``lab openshift setup`` / ``window set`` need from the API, in plain values. Everything
# is namespaced: nothing here needs cluster-admin, and listing StorageClasses (cluster-scoped)
# is allowed to be forbidden.


class AdminOps(Protocol):
    def create(self, obj: dict[str, Any]) -> bool:
        """Create ``obj``; ``False`` (not an error) when it already exists."""
        ...

    def exists(self, kind: str, name: str) -> bool | None:
        """Whether the namespaced ``kind``/``name`` exists; ``None`` when that cannot be read.
        Never raises. Setup asks after a refused create: quota admission runs before the
        AlreadyExists check, so creating an object that is there can answer 403, not 409."""
        ...

    def patch(self, obj: dict[str, Any]) -> None: ...

    def replace(self, obj: dict[str, Any]) -> None:
        """Replace ``obj`` wholesale (a merge patch cannot drop list entries or map keys)."""
        ...

    def delete_configmap(self, name: str) -> bool:
        """Delete a ConfigMap; ``False`` when it was already absent."""
        ...

    def read_pvc(self, name: str) -> dict[str, str | None] | None:
        """``{"storage_class", "size"}`` of the claim, ``None`` if absent."""
        ...

    def default_storage_class(self) -> tuple[str, str] | None:
        """``(name, provisioner)`` of the cluster default; ``None`` when there is none. Raises
        :class:`KubeError` when the list cannot be read (403 = forbidden)."""
        ...

    def read_configmap(self, name: str) -> dict[str, str] | None: ...

    def cluster_class_exists(self, kind: str, name: str) -> bool | None:
        """Whether the cluster-scoped ``PriorityClass``/``RuntimeClass`` ``name`` exists (m-2);
        ``None`` when that cannot be read (403: a namespaced operator may not). Never raises."""
        ...

    def apply_configmap(self, name: str, data: dict[str, str]) -> str:
        """Create or patch a ConfigMap; returns ``"created"`` or ``"patched"``."""
        ...

    def controller_view(self, template_hash: str | None) -> ControllerView:
        """The controller's Deployment, its current pod (made from ``template_hash``'s
        template) and the volume's claim, read-only. Never raises: a read that fails leaves its
        fields unknown and is named in ``unreadable``."""
        ...

    def controller_log_tail(self, pod: str, *, lines: int, previous: bool) -> list[str] | None:
        """The last ``lines`` lines of the controller container's log in ``pod`` -- of its
        previous instance with ``previous`` (the one that crashed, once it runs again). ``None``
        when it cannot be read; never raises."""
        ...


# kind -> (api group class, snake-case noun in the client's method names)
_KIND_API: dict[str, tuple[str, str]] = {
    "PersistentVolumeClaim": ("CoreV1Api", "persistent_volume_claim"),
    "ServiceAccount": ("CoreV1Api", "service_account"),
    "Secret": ("CoreV1Api", "secret"),
    "ConfigMap": ("CoreV1Api", "config_map"),
    "Service": ("CoreV1Api", "service"),
    "Role": ("RbacAuthorizationV1Api", "role"),
    "RoleBinding": ("RbacAuthorizationV1Api", "role_binding"),
    "Deployment": ("AppsV1Api", "deployment"),
}


_DEFAULT_CLASS_ANNOTATIONS = (
    "storageclass.kubernetes.io/is-default-class",
    "storageclass.beta.kubernetes.io/is-default-class",  # legacy spelling, still honoured
)


def admin_ops(namespace: str, *, context: str | None = None) -> AdminOps:
    return _RealAdminOps(api_client(context=context), namespace)


class _RealAdminOps:
    def __init__(self, api: Any, namespace: str) -> None:
        self.api = api
        self.ns = namespace

    def _method(self, kind: str, verb: str) -> Any:
        from kubernetes import client

        group, noun = _KIND_API[kind]
        return getattr(getattr(client, group)(self.api), f"{verb}_namespaced_{noun}")

    def create(self, obj: dict[str, Any]) -> bool:
        try:
            self._method(obj["kind"], "create")(self.ns, body=obj)
        except Exception as exc:
            err = kube_error(exc)
            if err.status == 409:
                return False
            raise err from exc
        return True

    def exists(self, kind: str, name: str) -> bool | None:
        try:
            self._method(kind, "read")(name, self.ns)
        except Exception as exc:  # noqa: BLE001 -- unreadable is "unknown", not an answer
            return False if kube_error(exc).status == 404 else None
        return True

    def patch(self, obj: dict[str, Any]) -> None:
        try:
            self._method(obj["kind"], "patch")(obj["metadata"]["name"], self.ns, body=obj)
        except Exception as exc:
            raise kube_error(exc) from exc

    def replace(self, obj: dict[str, Any]) -> None:
        try:
            self._method(obj["kind"], "replace")(obj["metadata"]["name"], self.ns, body=obj)
        except Exception as exc:
            raise kube_error(exc) from exc

    def delete_configmap(self, name: str) -> bool:
        from kubernetes import client

        try:
            client.CoreV1Api(self.api).delete_namespaced_config_map(name, self.ns)
        except Exception as exc:
            err = kube_error(exc)
            if err.status == 404:
                return False
            raise err from exc
        return True

    def read_pvc(self, name: str) -> dict[str, str | None] | None:
        from kubernetes import client

        try:
            pvc = client.CoreV1Api(self.api).read_namespaced_persistent_volume_claim(name, self.ns)
        except Exception as exc:
            err = kube_error(exc)
            if err.status == 404:
                return None
            raise err from exc
        spec = getattr(pvc, "spec", None)
        requests = getattr(getattr(spec, "resources", None), "requests", None) or {}
        size = requests.get("storage")
        return {
            "storage_class": getattr(spec, "storage_class_name", None),
            "size": str(size) if size else None,
        }

    def default_storage_class(self) -> tuple[str, str] | None:
        from kubernetes import client

        try:
            items = client.StorageV1Api(self.api).list_storage_class().items
        except Exception as exc:
            raise kube_error(exc) from exc
        for sc in items:
            meta = sc.metadata
            ann = getattr(meta, "annotations", None) or {}
            if any(ann.get(k) == "true" for k in _DEFAULT_CLASS_ANNOTATIONS):
                return str(meta.name), str(getattr(sc, "provisioner", "") or "")
        return None

    def read_configmap(self, name: str) -> dict[str, str] | None:
        return _RealKubeOps(self.api, self.ns).read_configmap(name)

    def cluster_class_exists(self, kind: str, name: str) -> bool | None:
        from kubernetes import client

        try:
            if kind == "PriorityClass":
                client.SchedulingV1Api(self.api).read_priority_class(
                    name, _request_timeout=VIEW_TIMEOUT)
            elif kind == "RuntimeClass":
                client.NodeV1Api(self.api).read_runtime_class(name, _request_timeout=VIEW_TIMEOUT)
            else:
                return None
        except Exception as exc:  # noqa: BLE001 — best effort: only a 404 is an answer
            return False if getattr(exc, "status", None) == 404 else None
        return True

    def apply_configmap(self, name: str, data: dict[str, str]) -> str:
        obj = {"apiVersion": "v1", "kind": "ConfigMap",
               "metadata": {"name": name, "namespace": self.ns, "labels": dict(MANAGED_BY)},
               "data": data}
        if self.create(obj):
            return "created"
        self.patch(obj)
        return "patched"

    def controller_view(self, template_hash: str | None) -> ControllerView:
        from kubernetes import client

        core, apps = client.CoreV1Api(self.api), client.AppsV1Api(self.api)
        unreadable: list[str] = []

        def read(what: str, call: Any) -> Any:
            try:
                return call()
            except Exception as exc:  # noqa: BLE001 — a diagnostic never raises
                unreadable.append(f"{what} ({kube_error(exc)})")
                return None

        deployment = read(f"Deployment {CONTROLLER_DEPLOYMENT}",
                          lambda: apps.read_namespaced_deployment(
                              CONTROLLER_DEPLOYMENT, self.ns, _request_timeout=VIEW_TIMEOUT))
        pods = read("the controller's pods",
                    lambda: core.list_namespaced_pod(self.ns, label_selector=CONTROLLER_PODS,
                                                     _request_timeout=VIEW_TIMEOUT).items)
        pvc = read(f"PersistentVolumeClaim {DATA_CLAIM}",
                   lambda: core.read_namespaced_persistent_volume_claim(
                       DATA_CLAIM, self.ns, _request_timeout=VIEW_TIMEOUT))
        events = None
        if pvc is not None and getattr(getattr(pvc, "status", None), "phase", None) != "Bound":
            selector = f"involvedObject.kind=PersistentVolumeClaim,involvedObject.name={DATA_CLAIM}"
            events = read(f"the Events of {DATA_CLAIM}",
                          lambda: core.list_namespaced_event(
                              self.ns, field_selector=selector,
                              _request_timeout=VIEW_TIMEOUT).items)
        pod_events = None
        try:
            current = _current_pod(pods, template_hash)
            name = getattr(getattr(current, "metadata", None), "name", None)
            waiting = name if current is not None and _not_started(current) else None
        except Exception:  # noqa: BLE001 — a reply shaped unlike its model: judged below
            waiting = None
        if waiting:
            # A pod stuck in ContainerCreating says why only in its Events (FailedMount).
            on_pod = f"involvedObject.kind=Pod,involvedObject.name={waiting}"
            pod_events = read(f"the Events of pod {waiting}",
                              lambda: core.list_namespaced_event(
                                  self.ns, field_selector=on_pod, limit=POD_EVENTS_LIMIT,
                                  _request_timeout=VIEW_TIMEOUT).items)
        try:
            return controller_view_from(deployment, pods, pvc, events,
                                        template_hash=template_hash,
                                        unreadable=tuple(unreadable), pod_events=pod_events)
        except Exception as exc:  # noqa: BLE001 — a reply shaped unlike its model: unknown
            return ControllerView(unreadable=(*unreadable, f"the replies ({type(exc).__name__})"))

    def controller_log_tail(self, pod: str, *, lines: int, previous: bool) -> list[str] | None:
        from kubernetes import client

        try:
            reply = client.CoreV1Api(self.api).read_namespaced_pod_log(
                pod, self.ns, container=CONTROLLER_CONTAINER, tail_lines=lines,
                previous=previous, _preload_content=False, _request_timeout=POD_LOG_TIMEOUT_S)
            return _log_text(reply).splitlines()[-lines:]
        except Exception:  # noqa: BLE001 — a diagnostic never raises
            return None
