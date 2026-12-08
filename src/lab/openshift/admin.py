"""The operator's commands, free of the CLI and of ``Lab``: ``lab openshift setup``,
``window set|show``, ``controller`` and ``gc``.

Each takes its cluster access as a small object (:class:`lab.openshift.kube.AdminOps`, a
controller client, a clock), so the tests drive them with in-memory fakes. Nothing here prints:
the CLI emits the returned dict. The controller token is generated here and goes into the Secret
and nowhere else.
"""

from __future__ import annotations

import errno
import os
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from lab._util import parse_duration
from lab.core import LabError
from lab.events.sanitize import mask_text
from lab.openshift.kube import AdminOps, ControllerView, KubeError, KubeOps, Termination
from lab.openshift.objects import (
    CA_BUNDLE_KEY,
    CONFIG_HASH_ANNOTATION,
    OcpSettings,
    check_ca_bundle_name,
    namespace_objects,
    parse_checkpoint_ttl_days,
    parse_pod_overrides,
    unusable_message,
    unwritable_message,
)
from lab.openshift.schedule import (
    Schedule,
    next_open,
    open_interval,
    parse_caps,
    parse_ranges,
    schedule_to_configmap,
    short_ranges,
)
from lab.openshift.server import make_server
from lab.openshift.state import TERMINAL, VolumeStore
from lab.store import JobStore

SCHEDULE_CONFIGMAP = "lab-schedule"
MAX_WHEEL_BYTES = 900 * 1024  # a ConfigMap is capped at 1 MiB, base64 inflates by a third
HEALTH_TIMEOUT_S = 300.0

#: Provisioners known to serve ReadWriteMany (the lab's volume is shared by the controller and
#: every job pod). Substring match on the lower-cased provisioner name.
_RWX_PROVISIONERS = ("cephfs", "nfs", "efs.csi", "file.csi.azure", "filestore")

#: Objects a merge patch would corrupt (it never drops a map key or a list entry): replaced.
_REPLACED = {("ConfigMap", "lab-wheel"), ("Deployment", "lab-controller")}

_KEPT_ALWAYS = {("Secret", "lab-controller-token"), ("ConfigMap", "lab-cancel")}


_QUANTITY = re.compile(r"^(\d+(?:\.\d+)?)(Ki|Mi|Gi|Ti|Pi|Ei|k|M|G|T|P|E)?$")
_SUFFIX = {"": 1, "k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12, "P": 10**15, "E": 10**18,
           "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "Pi": 2**50, "Ei": 2**60}


def _bytes(q: str) -> float | None:
    m = _QUANTITY.match(q.strip())
    return float(m[1]) * _SUFFIX[m[2] or ""] if m else None


def _same_quantity(have: str | None, want: str) -> bool:
    """Kubernetes quantities compare by value: ``1Ti`` is ``1024Gi``. An unreadable size is
    not drift (``None`` = the cluster did not say)."""
    if have is None:
        return True
    a, b = _bytes(have), _bytes(want)
    return have == want if a is None or b is None else a == b


def _label(obj: dict[str, Any]) -> str:
    return f"{obj['kind']}/{obj['metadata']['name']}"


# ---------------------------------------------------------------- setup


def _storage_class(api: AdminOps, settings: OcpSettings) -> str:
    """``--storage-class`` / ``LAB_OCP_STORAGE_CLASS``; else the existing ``lab-data`` claim's
    own class (a re-run -- an upgrade -- needs no flag: a claim's class cannot change anyway,
    final2 M12); else the cluster default, when its provisioner is known to be ReadWriteMany."""
    if settings.storage_class:
        return settings.storage_class
    try:
        existing = api.read_pvc("lab-data")
    except KubeError:
        existing = None  # unreadable: decided as for a first setup
    if existing and existing.get("storage_class"):
        return str(existing["storage_class"])
    unreadable: str | None = None
    found: tuple[str, str] | None = None
    try:
        found = api.default_storage_class()
    except KubeError as e:
        unreadable = ("listing StorageClasses is forbidden for this account" if e.status == 403
                      else f"listing StorageClasses failed ({e})")
    if found is not None and any(p in found[1].lower() for p in _RWX_PROVISIONERS):
        return found[0]
    raise LabError(
        (f"Could not discover a default storage class: {unreadable}. " if unreadable else "")
        + 
        "no ReadWriteMany storage class: the lab's volume is shared by the controller and every "
        "job, so it needs one (CephFS, NFS, EFS, Azure Files, Filestore). Name it with "
        "`--storage-class NAME` (or LAB_OCP_STORAGE_CLASS)."
        + (f" The cluster default is {found[0]!r} ({found[1] or 'unknown provisioner'}), which "
           "is not known to support it." if found else "")
    )


def _read_wheel(path: Path) -> tuple[str, bytes]:
    try:
        blob = path.read_bytes()
    except OSError as e:
        raise LabError(f"cannot read --lab-wheel {path}: {e.strerror or type(e).__name__}") from None
    if len(blob) > MAX_WHEEL_BYTES:
        raise LabError(
            f"--lab-wheel {path.name} is {len(blob) // 1024} KiB; a ConfigMap carries at most "
            f"{MAX_WHEEL_BYTES // 1024} KiB. Build a smaller wheel, or release a tag and let the "
            "controller install it from the package index."
        )
    return path.name, blob


# ---------------------------------------------------------------- why the controller is not ready
#
# F18: setup used to wait 5 silent minutes and say "not ready". The first setup on a new cluster
# is where it differs most from any test (an image mirror, the RWX class and its permissions, a
# quota): while waiting, setup reads the controller as the cluster shows it
# (:meth:`AdminOps.controller_view`) and stops at once on a condition waiting cannot fix -- or,
# for one that can clear on its own, once it has lasted PERSIST_S (R10: an alarm that is usually
# wrong teaches people to ignore it).

#: How many of the controller's last log lines a not-ready setup shows.
SETUP_LOG_TAIL = 20
_LOG_LINE_MAX = 500
_MESSAGE_MAX = 1000
#: Free text is cut to this many times its shown length *before* it is masked (Task 27 M3): a
#: multi-MB log line is never masked whole.
_PRE_MASK_FACTOR = 4
#: Container waiting reasons that mean the controller's image cannot be pulled, or its container
#: created as specified: a wrong image, mirror or pull secret.
CANNOT_START = frozenset({"ImagePullBackOff", "ErrImagePull", "InvalidImageName",
                          "CreateContainerConfigError", "CreateContainerError"})
#: ...of which these also come and go on their own -- a registry blip (``ErrImagePull`` is the
#: kubelet's first, pre-back-off reading of any failed pull), a slow node's CRI-O ("failed to
#: reserve container name"): definitive only once seen for PERSIST_S. The others, and a
#: ``CrashLoopBackOff``, are definitive at once.
TRANSIENT_CANNOT_START = frozenset({"ErrImagePull", "CreateContainerError"})
#: How long a condition that can clear on its own must have been seen before setup calls it
#: definitive: two sightings at least this far apart while it waits, with no gap this long
#: between them (a shorter break -- the kubelet's retry showing ``ContainerCreating``, a read
#: that failed -- does not restart the clock).
PERSIST_S = 60.0
#: A scheduler's "Insufficient cpu/memory/nvidia.com/gpu" can clear on its own (pods finishing, a
#: cluster autoscaler adding a node): one of the conditions held to PERSIST_S.
_INSUFFICIENT = re.compile(r"\bInsufficient \S")
#: A ``ReplicaFailure`` set more than this long before setup's apply (by this machine's clock,
#: compared with the cluster's) is from before it: stale until the ReplicaSet retries. Clock skew
#: beyond it misjudges (Task 28 m3, documented, not fixed): a laptop *ahead* of the cluster reads a
#: fresh failure as stale -- a delay: setup waits to its deadline and names it there; a laptop
#: *behind* by more than the condition's age reads a stale one as fresh -- the false alarm this
#: exists to avoid. Keep the laptop's clock synchronised (NTP).
_CLOCK_SKEW_S = 10.0
_MOUNT_HINT = ("claim lab-data must be a ReadWriteMany volume this node can mount -- an NFS "
               "export may refuse it: `oc describe pod {pod}`, `oc describe pvc lab-data`")
_IMAGE_HINT = ("check LAB_OCP_IMAGE (a mirror of it, if the cluster pulls from one) and that the "
               "namespace's pull secret can pull it, then re-run `lab openshift setup`")
_STORAGE_HINT = ("`--storage-class` must name a ReadWriteMany class; a claim's class cannot "
                 "change, so a lab-data claim made with the wrong one must be deleted first")
#: A Pending pod waits for its claim to bind (a passing state while it is provisioned): the claim's
#: own Events decide, never this message.
_WAITS_FOR_CLAIM = "unbound immediate persistentvolumeclaims"


@dataclass(frozen=True)
class _Finding:
    reason: str
    message: str
    exit_code: int | None = None
    log: bool = False  # show the log tail
    #: Can clear on its own: definitive only once the same ``persist`` key has been seen on two
    #: sightings at least PERSIST_S apart (``""``: definitive at once).
    persist: str = ""
    #: The log tail is the *previous* container instance's (the one that crashed; the current
    #: one is starting again), falling back to the current one's.
    previous_log: bool = False


def _nonzero(t: Termination | None) -> bool:
    return t is not None and t.exit_code not in (None, 0)


def _describe_termination(t: Termination) -> str:
    code = "exit code unknown" if t.exit_code is None else f"exit {t.exit_code}"
    return f"{t.reason}, {code}" if t.reason else code


def container_state(view: ControllerView | None) -> str | None:
    """The controller container's state in a few words (``waiting: ImagePullBackOff``,
    ``running, not ready``, ``terminated (Error, exit 1)``), with its last termination and
    restarts; ``None`` with no current pod."""
    if view is None or view.pod is None:
        return None
    if view.waiting is not None:
        now = f"waiting: {view.waiting[0]}"
    elif view.running:
        now = "running, ready" if view.ready else "running, not ready"
    elif view.terminated is not None:
        now = f"terminated ({_describe_termination(view.terminated)})"
    else:
        now = "not created yet"
    if view.last_terminated is not None:
        now += f"; last terminated ({_describe_termination(view.last_terminated)})"
    if view.restarts:
        now += f"; {view.restarts} restart{'s' if view.restarts != 1 else ''}"
    return now


def _crash(view: ControllerView, applied_at: datetime | None = None) -> _Finding | None:
    """A container that keeps exiting: ``CrashLoopBackOff``, or a non-zero exit seen more than
    once (it ended non-zero and has restarted since, or ended non-zero after two restarts).

    A Ready container is never one (Task 27 review I1): a pod's restart count and last
    termination last its whole life, so a long-lived controller restarted twice last week read
    as a crash loop on any one failed health poll (a tunnel blip), and setup exited 5 with a
    stale log while the controller was fine. One that is running but not Ready after two or more
    non-zero exits is one that runs a while, then crashes -- ``uv tool install`` against an index
    it cannot reach (Task 28 review I2) -- and is caught running at most polls: a crash loop once
    seen on two sightings :data:`PERSIST_S` apart, its log tail the *previous* instance's (the
    current one has just started again). Unless that last crash ended before this setup's
    ``applied_at`` (m-6): a long-lived pod that crashed last week and is merely not Ready now
    (``/healthz`` 503 while a tick stalls) is not running-then-crashing, and its previous log is
    a week old."""
    if view.ready:
        return None
    if view.running:
        last = view.last_terminated
        if last is None or last.exit_code in (None, 0) or view.restarts < 2:
            return None  # running after one crash: perhaps a blip, waited for
        if last.finished_at is not None and not _fresh(last.finished_at, applied_at):
            return None  # crash history from before this apply: not this setup's news
        why = f" ({last.reason})" if last.reason not in (None, "Error") else ""
        return _Finding(
            "crash_loop", f"the controller runs, then exits: exit code "
            f"{'unknown' if last.exit_code is None else last.exit_code}{why}, {view.restarts} "
            "restarts; the last lines of its previous run's log say why",
            exit_code=last.exit_code, log=True, persist=f"crash_loop:{view.pod}",
            previous_log=True)
    looping = view.waiting is not None and view.waiting[0] == "CrashLoopBackOff"
    again = ((_nonzero(view.terminated) and view.restarts >= 1)
             or (_nonzero(view.last_terminated) and view.restarts >= 2))
    if not (looping or again):
        return None
    last = view.terminated or view.last_terminated
    code = last.exit_code if last is not None else None
    why = f" ({last.reason})" if last is not None and last.reason not in (None, "Error") else ""
    message = (f"the controller keeps exiting: exit code "
               f"{'unknown' if code is None else code}{why}, {view.restarts} "
               f"restart{'s' if view.restarts != 1 else ''}; the last lines of its log say why")
    # Not running (above): the kubelet serves the last terminated instance's log as the current
    # one, so the log tail is the crash's.
    return _Finding("crash_loop", message, exit_code=code, log=True)


def _fresh(at: datetime | None, applied_at: datetime | None) -> bool:
    """Whether a condition set ``at`` (the cluster's clock) is from this setup's apply on."""
    if applied_at is None:
        return True  # nothing to compare with: judged as before
    return at is not None and at >= applied_at - timedelta(seconds=_CLOCK_SKEW_S)


def controller_finding(view: ControllerView, *,
                       applied_at: datetime | None = None) -> _Finding | None:
    """Why the controller will not come up by waiting; ``None`` while it still may (no pod yet,
    ``ContainerCreating``, ``uv tool install`` running, running but not ready). A finding with
    ``persist`` set can still clear on its own: the caller holds it to :data:`PERSIST_S`.

    ``applied_at`` is when setup applied the objects (UTC): a ``ReplicaFailure`` set before it is
    not judged (a quota fixed since keeps the old condition until the ReplicaSet retries)."""
    if view.pvc_failure is not None and view.pvc_phase != "Bound":
        return _Finding("volume_not_provisioned",
                        f"volume lab-data cannot be provisioned: {view.pvc_failure} "
                        f"({_STORAGE_HINT})")
    if view.pod is None:
        if (view.deployment_observed and view.replica_failure is not None
                and _fresh(view.replica_failure_at, applied_at)):
            return _Finding("pod_not_created", "the controller pod cannot be created: "
                            f"{view.replica_failure} (a namespace quota or a security policy "
                            "refused it)")
        return None
    if view.waiting is not None and view.waiting[0] in CANNOT_START:
        reason, text = view.waiting
        return _Finding("cannot_start", "the controller image cannot be pulled/started: "
                        f"{reason}: {text or reason} ({_IMAGE_HINT})",
                        persist=(f"cannot_start:{view.pod}:{reason}"
                                 if reason in TRANSIENT_CANNOT_START else ""))
    crash = _crash(view, applied_at)
    if crash is not None:
        return crash
    if (view.pod_phase == "Pending" and view.unschedulable is not None
            and not (_WAITS_FOR_CLAIM in view.unschedulable.lower()
                     and view.pvc_phase != "Bound")):
        return _Finding("unschedulable", f"the controller pod cannot be scheduled: "
                        f"{view.unschedulable} (a quota, node selector or taint; "
                        f"`oc describe pod {view.pod}`)",
                        persist=(f"unschedulable:{view.pod}"
                                 if _INSUFFICIENT.search(view.unschedulable) else ""))
    if view.mount_failure is not None and view.pod_phase == "Pending" and not view.running:
        return _Finding("volume_not_mounted", "the controller pod cannot mount its volume: "
                        f"{view.mount_failure} ({_MOUNT_HINT.format(pod=view.pod)})",
                        persist=f"volume_not_mounted:{view.pod}")
    return None


def _stale_replica_failure(view: ControllerView, applied_at: datetime | None) -> str | None:
    if (view.pod is not None or view.replica_failure is None
            or _fresh(view.replica_failure_at, applied_at)):
        return None
    at = view.replica_failure_at
    since = f" (since {at.astimezone(UTC).isoformat()})" if at is not None else ""
    return (f"the Deployment still reports a ReplicaFailure set before this setup{since}, which "
            f"may be stale until its ReplicaSet retries: {view.replica_failure}")


def _timeout_finding(view: ControllerView | None, timeout_s: float,
                     health_error: str | None, *, pending: _Finding | None = None,
                     pending_s: float = 0.0,
                     applied_at: datetime | None = None) -> _Finding:
    if view is None:
        where = "the cluster could not be read"
    elif view.pod is None:
        where = ("no controller pod exists yet" if view.deployment_observed
                 else "no controller pod was found" if view.unreadable
                 else "the Deployment has not acted on the new spec yet")
    else:
        where = (f"pod {view.pod} is {view.pod_phase or 'in an unknown phase'} "
                 f"({container_state(view)})")
    parts = [f"the controller did not become ready within {timeout_s:g} s: {where}"]
    if view is not None and view.pod is not None and view.running and not view.ready:
        parts.append("it may still be starting (`uv tool install` runs first and can take "
                     "minutes on a slow index): `lab doctor --cloud openshift` says when it "
                     "answers")
    if pending is not None:
        parts.append(f"for the last {pending_s:.0f} s (less than the {PERSIST_S:g} s that makes "
                     f"it definitive) the cluster said: {pending.message}")
    stale = _stale_replica_failure(view, applied_at) if view is not None else None
    if stale is not None:
        parts.append(stale)
    if health_error:
        parts.append(f"the last health check said: {health_error}")
    if view is not None and view.unreadable:
        parts.append("could not read: " + "; ".join(view.unreadable))
    last = (view.terminated or view.last_terminated) if view is not None else None
    # Running or restarting after a non-zero exit: the crash's log is the previous instance's --
    # unless that crash ended before this apply (m-6): then the current log is the news.
    prior = view.last_terminated if view is not None else None
    crashed = (view is not None and view.terminated is None and _nonzero(prior)
               and (view.running or view.waiting is not None)
               and not (prior is not None and prior.finished_at is not None
                        and not _fresh(prior.finished_at, applied_at)))
    return _Finding("timeout", "; ".join(parts),
                    exit_code=last.exit_code if last is not None else None,
                    log=view is not None and view.pod is not None, previous_log=crashed)


def _watch(api: AdminOps, template_hash: str | None) -> ControllerView | None:
    try:
        view = api.controller_view(template_hash)
    except Exception:  # noqa: BLE001 — a diagnostic never fails setup
        return None
    return view if isinstance(view, ControllerView) else None


def _problem(api: AdminOps, view: ControllerView | None, finding: _Finding) -> dict[str, Any]:
    """``controller_problem``: the finding, masked (FR-J1), with the log tail when it helps."""
    tail: list[str] = []
    if finding.log and view is not None and view.pod is not None:
        lines: list[str] | None = None
        for previous in ((True, False) if finding.previous_log else (False,)):
            try:
                lines = api.controller_log_tail(view.pod, lines=SETUP_LOG_TAIL,
                                                previous=previous)
            except Exception:  # noqa: BLE001 — a diagnostic never fails setup
                lines = None
            if lines:
                break
        tail = [_masked(str(line), _LOG_LINE_MAX) for line in (lines or [])][-SETUP_LOG_TAIL:]
    state = container_state(view)
    return {
        "reason": finding.reason,
        "message": _masked(finding.message, _MESSAGE_MAX),
        "log_tail": tail,
        "pod_phase": view.pod_phase if view is not None else None,
        # kubelet reason codes only, today; masked anyway (Task 27 M4)
        "container_state": None if state is None else _masked(state, _MESSAGE_MAX),
        "exit_code": finding.exit_code,
    }


def _masked(text: str, cap: int) -> str:
    """``text`` masked (FR-J1) and cut to ``cap`` characters -- cut to a bound first, so a
    multi-MB log line is never masked whole (Task 27 M3). That first cut drops the word it
    splits: half a secret is no longer recognisable as one, and must not survive as text."""
    bound = cap * _PRE_MASK_FACTOR
    if len(text) > bound:
        text = text[:bound]
        cut = max(text.rfind(" "), text.rfind("\t"))
        text = text[:cut] if cut > 0 else ""
    return mask_text(text)[:cap]


def _health_error(exc: BaseException) -> str:
    text = str(exc) if isinstance(exc, LabError) else f"{type(exc).__name__}: {exc}"
    return mask_text(text)[:300]


#: The settings rendered as plain pod env into the controller's Deployment and every segment Job
#: (``UV_DEFAULT_INDEX``/``HTTPS_PROXY`` and their ``LAB_OCP_*`` names; the lab's install spec):
#: readable by anyone who may read those objects in the namespace, so never a credential (m2,
#: final2 I3).
_NO_CREDENTIALS = (("index_url", "LAB_OCP_INDEX_URL"), ("https_proxy", "LAB_OCP_HTTPS_PROXY"),
                   ("lab_spec", "LAB_OCP_LAB_SPEC"))
#: Every URL in a PEP 508 requirement (``name[extra] @ git+https://host/o/r@ref``).
_URLS_IN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+")
#: A query parameter that carries a token or a password (``?token=``, ``&access_token=``, ...).
_TOKEN_QUERY = re.compile(
    r"(?i)[?&;](?:[a-z0-9_.-]*token|password|passwd|pwd|api_?key|secret)=")


def _has_userinfo(url: str) -> bool:
    """Whether ``url``'s authority carries ``user@`` or ``user:password@`` (with or without a
    scheme: a proxy is often written ``user:pw@host:3128``) -- an unencoded ``/``, ``?`` or ``#``
    in the password included. An ``@`` in a path (``/simple/@scope/``) or a git ref
    (``/o/r@v1``) is none."""
    rest = url.split("://", 1)[1] if "://" in url else url
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if "@" in authority:
        return True
    if "@" not in rest:
        return False
    # ``user:pa/ss@host``: the unencoded ``/`` ends the authority early, at ``user:pa`` -- which,
    # unlike ``host:port``, has no port number after its colon.
    host_port = re.sub(r"^\[[^\]]*\]", "", authority)  # an IPv6 literal's colons are no port
    return ":" in host_port and not host_port.rsplit(":", 1)[1].isdigit()


def _credential_in(field: str, value: str) -> str | None:
    """What credential ``value`` carries (for the message; never the value), or ``None``."""
    urls = _URLS_IN.findall(value) if field == "lab_spec" else [value]
    if any(_has_userinfo(u) for u in urls):
        return "user@ or user:password@ in the URL"
    if _TOKEN_QUERY.search(value):
        return "a token or password in the URL's query"
    return None


def _refuse_credentials(settings: OcpSettings) -> None:
    for field, var in _NO_CREDENTIALS:
        value = getattr(settings, field)
        what = _credential_in(field, str(value)) if value else None
        if what is None:
            continue
        # The value itself is never repeated: it is the secret.
        if field == "lab_spec":
            raise LabError(
                f"{var} carries credentials ({what}): setup renders it as plain environment "
                "into the controller's Deployment, where anyone who can read it in the "
                "namespace sees it. For a private lab repo install the controller from a wheel "
                "instead: `lab openshift setup --lab-wheel <wheel>` (`uv build` in the lab's "
                "checkout), with LAB_OCP_LAB_SPEC unset -- see the OpenShift guide, 'Setup'")
        raise LabError(
            f"{var} carries credentials ({what}): setup renders "
            "it as plain environment into the controller's Deployment and every job's pod, "
            "where anyone who can read them in the namespace sees it. Give it a mirror or "
            "proxy the cluster reaches without credentials, and a job that needs credentials "
            "its own index through a Secret (--secret-env) -- see the OpenShift guide, "
            "'Quotas and egress'")


def _check_override_classes(api: AdminOps, overrides: dict[str, Any]) -> None:
    """m-2: a ``priorityClassName``/``runtimeClassName`` override naming a class that does not
    exist would have every segment pod refused by admission. Best effort and read-only: refused
    only when the cluster says it is absent (404); one that cannot be read (403: the classes are
    cluster-scoped) is not judged."""
    for key, kind in (("priorityClassName", "PriorityClass"), ("runtimeClassName", "RuntimeClass")):
        name = overrides.get(key)
        if not name:
            continue
        try:
            exists = api.cluster_class_exists(kind, name)
        except Exception:  # noqa: BLE001 — never raises by contract; a breach is "not judged"
            exists = None
        if exists is False:
            raise LabError(
                f"LAB_OCP_POD_OVERRIDES: {key} {name!r} names a {kind} that does not exist on "
                f"this cluster (`oc get {kind.lower()}`): admission would refuse every segment "
                "pod -- see the OpenShift guide, 'Pod overrides'")


def _check_ca_bundle(api: AdminOps, settings: OcpSettings) -> None:
    """``LAB_OCP_CA_BUNDLE_CONFIGMAP``, when set, must name a ConfigMap of this namespace that
    holds ``ca-bundle.crt``: every pod mounts it, and one that is missing leaves the controller
    and every segment pod waiting in ``ContainerCreating``. Refused only when the cluster says
    so; a ConfigMap that cannot be read is not judged."""
    name = settings.ca_bundle_configmap
    try:
        check_ca_bundle_name(name)
    except ValueError as e:
        raise LabError(str(e)) from None
    if not name:
        return
    try:
        data = api.read_configmap(name)
    except KubeError:
        return
    hint = ("on OpenShift: `oc create configmap {n}` then `oc label configmap {n} "
            "config.openshift.io/inject-trusted-cabundle=true` (the cluster fills in its whole "
            "trust bundle) -- see the OpenShift guide, 'Quotas and egress'").format(n=name)
    if data is None:
        raise LabError(f"LAB_OCP_CA_BUNDLE_CONFIGMAP names ConfigMap {name!r}, which does not "
                       f"exist in namespace {settings.namespace}: {hint}")
    if not (data.get(CA_BUNDLE_KEY) or "").strip():
        raise LabError(f"ConfigMap {name!r} (LAB_OCP_CA_BUNDLE_CONFIGMAP) has no "
                       f"{CA_BUNDLE_KEY} (yet: the injection fills it in seconds): {hint}")


def _template_hash(objects: list[dict[str, Any]]) -> str | None:
    for obj in objects:
        if obj["kind"] == "Deployment":
            value = obj["spec"]["template"]["metadata"].get("annotations", {}).get(
                CONFIG_HASH_ANNOTATION)
            return str(value) if value else None
    return None


def setup(
    api: AdminOps,
    settings: OcpSettings,
    *,
    size: str = "200Gi",
    lab_wheel: Path | None = None,
    health: Callable[[], Any] | None = None,
    health_timeout_s: float = HEALTH_TIMEOUT_S,
    poll_s: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """Create or update the namespace's objects; idempotent.

    Created if absent; on a conflict the mutable kinds are patched. Never replaced: the token
    Secret (a re-run keeps the token) and ``lab-cancel`` (live cancel marks). Never patched: the
    PVC (its spec is immutable; a mismatch is reported). ``lab-schedule`` is not touched.
    ``health`` is polled up to ``health_timeout_s`` for the controller's ``/healthz``; meanwhile
    the controller is watched (:meth:`AdminOps.controller_view`) and the wait ends early on a
    condition waiting cannot fix (:func:`controller_finding`; one that can clear on its own once
    it has lasted :data:`PERSIST_S`; ``wall`` dates the apply, so a condition the cluster set
    before it is not judged). ``controller_problem`` says why
    it is not ready -- ``reason``, ``message``, ``log_tail``, ``pod_phase``,
    ``container_state``, ``exit_code`` -- or is ``None`` when it is. What was applied stays
    applied either way: setup is re-runnable.

    ``settings`` is what the controller will use too (its Deployment carries them, F17): a value
    the controller could not use is refused here, before anything is applied -- and so is an
    index or proxy URL carrying credentials, which would be readable in every pod's spec.
    """
    try:
        parse_checkpoint_ttl_days(settings.checkpoint_ttl_days)
    except ValueError as e:
        raise LabError(f"{e}: unset it, or give the days a finished job's checkpoints stay on "
                       "the volume") from None
    try:
        overrides = parse_pod_overrides(settings.pod_overrides)
    except ValueError as e:
        raise LabError(f"{e} -- see the OpenShift guide, 'Pod overrides'") from None
    _check_override_classes(api, overrides)
    _check_ca_bundle(api, settings)
    _refuse_credentials(settings)
    storage_class = _storage_class(api, settings)
    s = settings.model_copy(update={"storage_class": storage_class, "volume_size": size})
    wheel = _read_wheel(lab_wheel) if lab_wheel is not None else None
    if wheel is not None and not (os.environ.get("LAB_OCP_LAB_SPEC") or "").strip():
        s = s.model_copy(update={
            "lab_spec": f"laboratory[openshift] @ file:///lab-wheel/{wheel[0]}"})
    wrapper = resources.files("lab.openshift").joinpath("wrapper.py").read_text()
    objects = namespace_objects(
        s, token=secrets.token_urlsafe(32), wrapper_source=wrapper, lab_wheel=wheel
    )

    applied: list[str] = []
    kept: list[str] = []
    warnings: list[str] = []
    applied_at = wall().astimezone(UTC).replace(microsecond=0)  # the cluster stamps whole seconds
    for obj in objects:
        label = _label(obj)
        kind, name = obj["kind"], obj["metadata"]["name"]
        try:
            created = api.create(obj)
        except KubeError as exc:
            # Quota admission runs before the AlreadyExists check, so creating an object that is
            # there can answer 403 where 409 is expected. Only a proven-present object is kept;
            # a 403 on an absent (or unreadable) one is real (RBAC, a quota that refuses it).
            if exc.status != 403 or api.exists(kind, name) is not True:
                raise
            created = False
        if created:
            applied.append(label)
            continue
        if (kind, name) in _KEPT_ALWAYS:
            kept.append(label)
        elif kind == "PersistentVolumeClaim":
            kept.append(label)
            have = api.read_pvc(name) or {}
            if (have.get("storage_class") not in (None, storage_class)
                    or not _same_quantity(have.get("size"), size)):
                warnings.append(
                    f"{label} exists with storage class {have.get('storage_class')!r} and size "
                    f"{have.get('size')!r}, not {storage_class!r}/{size!r}; a claim's spec is "
                    "immutable, so it was left alone."
                )
        elif (kind, name) in _REPLACED:
            api.replace(obj)
            applied.append(label)
        else:
            api.patch(obj)
            applied.append(label)
    removed: list[str] = []
    if wheel is None and api.delete_configmap("lab-wheel"):
        removed.append("ConfigMap/lab-wheel")  # the Deployment above no longer mounts it

    ready = "not ready"
    problem: dict[str, Any] | None
    if health is None:
        problem = _problem(api, None, _Finding("not_checked", "setup did not wait for the "
                                               "controller (no health check)"))
    else:
        template = _template_hash(objects)
        deadline = clock() + health_timeout_s
        last_error: str | None = None
        # a `persist` key -> (when first seen, when last seen). A break shorter than PERSIST_S
        # does not restart its clock (Task 28 m4: a state alternating with ContainerCreating
        # between the kubelet's retries never lasted a whole unbroken minute); a longer one does.
        seen: dict[str, tuple[float, float]] = {}
        while True:
            try:
                health()
                ready, problem = "ready", None
                break
            except Exception as exc:  # noqa: BLE001 — not answering yet; the cluster says why
                last_error = _health_error(exc)
            view = _watch(api, template)
            finding = (controller_finding(view, applied_at=applied_at) if view is not None
                       else None)
            now = clock()
            pending: _Finding | None = None
            if finding is not None and finding.persist:
                # One that can clear on its own: definitive once seen on two sightings at least
                # PERSIST_S apart, with no gap of PERSIST_S or more between them.
                first, last = seen.get(finding.persist, (now, now))
                if now - last >= PERSIST_S:
                    first = now  # gone for a minute or more: this is a new sighting
                seen[finding.persist] = (first, now)
                if now - first < PERSIST_S:
                    pending, finding = finding, None
            if finding is None and now >= deadline:
                finding = _timeout_finding(
                    view, health_timeout_s, last_error, pending=pending,
                    pending_s=now - seen[pending.persist][0] if pending is not None else 0.0,
                    applied_at=applied_at)
            if finding is not None:
                problem = _problem(api, view, finding)
                break
            sleep(poll_s)
    out: dict[str, Any] = {"applied": applied, "kept": kept, "controller": ready,
                           "controller_problem": problem, "namespace": settings.namespace}
    if removed:
        out["removed"] = removed
    if warnings:
        out["warnings"] = warnings
    return out


# ---------------------------------------------------------------- windows


def _report(sched: Schedule, now: datetime) -> dict[str, Any]:
    iv = open_interval(sched, now)
    if iv is not None:
        nxt_open = next_open(sched, iv.close_at)
        next_close: datetime | None = iv.close_at
    else:
        nxt_open = next_open(sched, now)
        nxt_iv = open_interval(sched, nxt_open) if nxt_open else None
        next_close = nxt_iv.close_at if nxt_iv else None
    return {
        "schedule": sched.model_dump(mode="json"),
        "open_now": iv is not None,
        "next_open": nxt_open.astimezone(UTC).isoformat() if nxt_open else None,
        "next_close": next_close.astimezone(UTC).isoformat() if next_close else None,
    }


def set_window(
    api: AdminOps,
    namespace: str,
    *,
    ranges: str,
    tz: str,
    gpus: str | None,
    grace: str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    client: Any | None = None,
) -> dict[str, Any]:
    """Validate and write ConfigMap ``lab-schedule``. ``gpus`` is required: a window with no cap
    would let the controller run nothing, silently.

    With a controller ``client``, also ``segments_past_new_close``: the running segments whose
    close -- fixed in their pod (the wrapper's stop, the Job and pod deadlines) when they started
    -- is later than the new schedule's. Only the controller stops those at the new close (M3).
    ``None`` when the controller cannot say."""
    if not (gpus or "").strip():
        raise LabError("--gpus is required, e.g. --gpus H100=4 (the per-model cap in a window)")
    try:
        grace_s = 600 if grace is None else parse_duration(grace)
        if grace_s is None:
            raise ValueError(f"bad --grace {grace!r}")
        sched = Schedule(tz=tz, ranges=parse_ranges(ranges), gpu_caps=parse_caps(gpus or ""),
                         grace_s=int(grace_s))
    except (ValueError, ValidationError) as e:
        raise LabError(f"invalid window: {_first_line(e)}") from None
    if not sched.ranges:
        raise LabError('no time range given, e.g. "20:00-08:00" or "mon-fri 20:00-08:00"')
    if not sched.gpu_caps:
        raise LabError("--gpus names no GPU model, e.g. --gpus H100=4")
    api.apply_configmap(SCHEDULE_CONFIGMAP, schedule_to_configmap(sched))
    t = now()
    out = _report(sched, t)
    out["namespace"] = namespace
    minimum = sched.min_slice_s // 60
    warnings = [
        f"window range {r} is shorter than the minimum slice of {minimum} min (grace + 10 min): "
        "no job can start in it" for r in short_ranges(sched, t)]
    if warnings:
        out["warnings"] = warnings
    if client is not None:
        out["segments_past_new_close"] = _segments_past(client, sched, t)
    return out


def _segments_past(client: Any, sched: Schedule, t: datetime) -> list[dict[str, str]] | None:
    """Running segments whose fixed close is after ``sched``'s close as of ``t`` (now, when no
    window is open). ``None`` when the controller cannot list them -- or cannot say: a
    controller older than ``active_close_at`` sends it on no row, and "none" then would be a
    false all-clear (final2 M1)."""
    try:
        rows = client.list_jobs()
    except LabError:
        return None
    if rows and not any("active_close_at" in r for r in rows):
        return None
    iv = open_interval(sched, t)
    new_close = iv.close_at if iv is not None else t
    late: list[dict[str, str]] = []
    for r in rows:
        raw = r.get("active_close_at")
        try:
            fixed = datetime.fromisoformat(str(raw)) if raw else None
        except ValueError:
            continue
        if fixed is not None and fixed > new_close:
            late.append({"job_id": str(r.get("job_id")), "segment_close_at": fixed.isoformat(),
                         "new_close_at": new_close.astimezone(UTC).isoformat()})
    return late


def _first_line(e: Exception) -> str:
    if isinstance(e, ValidationError):
        return "; ".join(str(x["msg"]) for x in e.errors())
    return str(e)


def show_window(
    api: AdminOps,
    namespace: str,
    client: Any | None = None,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """The schedule from its ConfigMap, plus ``gpus_in_use`` from the controller when it
    answers (``None`` otherwise: the ConfigMap is the truth, the controller a bonus), and
    ``schedule_error``: why the *controller* cannot read or parse the schedule (F19's
    ``schedule_error``, masked; ``None`` when it can, or does not answer). The controller then
    starts and stops nothing, however good the ConfigMap looks from here (Task 27 M5)."""
    from lab.openshift.schedule import schedule_from_configmap

    data = api.read_configmap(SCHEDULE_CONFIGMAP)
    try:
        sched = schedule_from_configmap(data or {})
    except (ValueError, ValidationError) as e:
        raise LabError(f"ConfigMap {SCHEDULE_CONFIGMAP} is not a valid schedule: "
                       f"{_first_line(e)}") from None
    if sched is None:
        out: dict[str, Any] = {"schedule": None, "open_now": False, "next_open": None,
                               "next_close": None}
    else:
        out = _report(sched, now())
    out["namespace"] = namespace
    reply: dict[str, Any] = {}
    if client is not None:
        try:
            reply = client.schedule() or {}
        except LabError:
            reply = {}
    out["gpus_in_use"] = reply.get("gpus_in_use")
    error = reply.get("schedule_error")
    out["schedule_error"] = _masked(str(error), SCHEDULE_ERROR_SHOWN) if error else None
    return out


#: How much of the controller's ``schedule_error`` ``window show`` repeats (its own cap).
SCHEDULE_ERROR_SHOWN = 300


# ---------------------------------------------------------------- controller


def require_writable(root: Path) -> None:
    """Refuse to start on a volume this process cannot write (F18): a random OpenShift UID on an
    NFS export owned by someone else. The controller writes every job's state there, so it would
    otherwise fail later, on the first job, with a traceback. Raises :class:`LabError` worded by
    :func:`~lab.openshift.objects.unwritable_message`, plus this process's uid/gid, when the
    volume refuses it (``EACCES``/``EPERM``); by :func:`~lab.openshift.objects.unusable_message`
    for any other error (an NFS ``EIO``/``ESTALE``, ``EROFS``), which no ownership fix cures."""
    probe = root / ".lab-write-probe"
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        name = errno.errorcode.get(e.errno) if e.errno is not None else None
        why = f"{name}: {e.strerror}" if name and e.strerror else (
            e.strerror or name or type(e).__name__)
        if e.errno in (errno.EACCES, errno.EPERM):
            raise LabError(f"{unwritable_message(str(root), why)} (uid {os.getuid()}, "
                           f"gid {os.getgid()})") from None
        raise LabError(unusable_message(str(root), why)) from None


def build_controller(
    namespace: str,
    *,
    kube: KubeOps,
    environ: dict[str, str] | None = None,
    port: int = 8080,
    host: str = "",
) -> tuple[Any, Any]:
    """The in-cluster wiring: store on the volume, settings from env, the API server. Refuses
    to start without ``LAB_OCP_TOKEN``, or on a volume it cannot write (:func:`require_writable`).
    Returns ``(controller, server)``."""
    from lab.openshift.controller import Controller
    from lab.openshift.workload.service import WorkloadService

    env = os.environ if environ is None else environ
    token = (env.get("LAB_OCP_TOKEN") or "").strip()
    if not token:
        raise LabError("LAB_OCP_TOKEN is not set: the controller will not serve an API without "
                       "a token (it comes from Secret lab-controller-token)")
    root = Path(env.get("LAB_OCP_DATA") or "/lab-data")
    require_writable(root)
    store = VolumeStore(root)
    workloads = WorkloadService(root)
    workloads.load_all()
    # What setup rendered into the Deployment's env: every segment Job is built with it (F17).
    settings = OcpSettings.from_env(namespace, environ=env)
    controller = Controller(store, kube, settings, workloads=workloads)
    # Each needs the other: the service reads the controller's window and worker counts (both
    # non-blocking snapshots), the controller ticks the service. Wired here, after both exist.
    workloads.window = controller.workload_window
    workloads.workers_reader = controller.workload_workers
    workloads.free_bytes = controller.workload_free_bytes
    # Every live worker registered before anything is served: a worker whose call is refused
    # ends. Then the restart grace starts -- not at construction, which a slow load_all (or
    # this scan) would have eaten into.
    controller.rebuild_workers()
    workloads.begin_serving()

    def schedule() -> Schedule | None:
        from lab.openshift.schedule import schedule_from_configmap

        return schedule_from_configmap(kube.read_configmap(SCHEDULE_CONFIGMAP) or {})

    from lab.openshift.controller import TICK_S

    server = make_server(store, token=token, schedule_reader=schedule, port=port, host=host,
                         last_tick_reader=lambda: controller.last_tick_at,
                         tick_health_reader=lambda: controller.tick_health,
                         tick_stats_reader=controller.tick_stats, settings=settings,
                         tick_interval_s=TICK_S,
                         ca_bundle_reader=lambda: controller.ca_bundle_missing,
                         workloads=workloads)
    return controller, server


# ---------------------------------------------------------------- gc

#: ``gc``'s listing sizes every finished job's files on the volume (an NFS-like one answers a
#: stat at a time), so it gets far longer than an ordinary request's 60 s.
GC_LIST_TIMEOUT_S = 300.0


def _unfetched_reason(store: JobStore, job_id: str) -> str | None:
    """Why this project's ``job_id`` must keep its files on the volume, or ``None`` when its
    outputs are safely on this machine: a terminal local manifest whose outputs were fetched after
    the controller recorded the end (``openshift.outputs_fetched_at``)."""
    try:
        m = store.read_manifest(job_id)
    except FileNotFoundError:
        return ("no manifest for it in this runs/ (another checkout or machine at the same "
                "path?): run gc from the project that submitted it")
    except Exception as e:  # noqa: BLE001 — unreadable: cannot tell fetched from not
        return f"its manifest here cannot be read ({type(e).__name__}); fix it, then gc again"
    if m.status not in TERMINAL:
        return (f"it is {m.status.value} here: run `lab status {job_id}` first (it fetches the "
                "outputs once the job has finished)")
    if m.openshift is None or m.openshift.outputs_fetched_at is None:
        return (f"it is {m.status.value} here but its outputs were not fetched after it finished "
                f"and its pods were gone: run `lab fetch {job_id}` first (once the controller has "
                "confirmed its GPU release)")
    return None


#: gc's ``reason`` for an unattributed job when the controller sends no owner on any row.
OLD_CONTROLLER_OWNERSHIP = ("the controller predates ownership fields: re-run `lab openshift "
                            "setup`")


def gc(
    client: Any,
    *,
    store: JobStore,
    yes: bool,
    is_tty: Callable[[], bool],
    confirm: Callable[[str], bool],
) -> dict[str, Any]:
    """Remove *this job store's* finished jobs' directories from the volume (C1).

    The controller lists every job in the namespace; ``gc`` deletes only those it can prove are
    this store's (their spec's ``runs_dir_hash`` is ``store.home``'s) **and** whose outputs this
    machine has fetched since they finished (:func:`_unfetched_reason`): the volume may hold the
    only copy. Everything else is reported, never deleted -- ``other_projects`` (another hash),
    ``unattributed`` (no hash readable), ``unfetched`` (ours, with the reason and what to run).
    Lists first; deletes only after a confirmation. With no terminal and no ``yes`` it refuses
    (``aborted``) and deletes nothing. The controller itself refuses a job whose segment's GPU
    release is not confirmed (409), reported under ``failed``."""
    from lab.openshift.objects import runs_dir_hash

    mine = runs_dir_hash(store.home)
    terminal = {s.value for s in TERMINAL}
    rows = [r for r in client.list_jobs(sizes=True, timeout=GC_LIST_TIMEOUT_S)
            if r.get("state") in terminal]
    rows.sort(key=lambda r: str(r.get("job_id")))
    ours: list[dict[str, Any]] = []
    seen: dict[str, Any] = {"other_projects": [], "unattributed": [], "unfetched": []}
    # No row carries the key at all: the controller predates ownership fields -- the cause is
    # its version, not the jobs (final2 M2). Safe either way: unattributed is never deleted.
    old_controller = bool(rows) and not any("runs_dir_hash" in r for r in rows)
    for r in rows:
        jid, owner = str(r.get("job_id")), r.get("runs_dir_hash")
        if not owner:
            seen["unattributed"].append(
                {"job_id": jid, "state": r["state"], "reason": OLD_CONTROLLER_OWNERSHIP}
                if old_controller else {"job_id": jid, "state": r["state"]})
        elif owner != mine:
            seen["other_projects"].append({"job_id": jid, "state": r["state"],
                                           "project": r.get("project") or "unknown",
                                           "runs_dir_hash": owner})
        elif (why := _unfetched_reason(store, jid)) is not None:
            seen["unfetched"].append({"job_id": jid, "state": r["state"], "reason": why})
        else:
            ours.append(r)
    listing = [{"job_id": r["job_id"], "state": r["state"], "bytes": r.get("bytes")}
               for r in ours]
    total = sum(int(r.get("bytes") or 0) for r in ours)
    if not ours:
        return {"deleted": [], "failed": [], "freed_bytes": 0, **seen}
    if not yes:
        if not is_tty():
            return {"aborted": True, "reason": "no tty", "would_delete": listing,
                    "bytes": total, **seen}
        if not confirm(f"delete {len(ours)} finished job(s) of this project, {total} bytes?"):
            return {"aborted": True, "reason": "declined", "would_delete": listing,
                    "bytes": total, **seen}
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    freed = 0
    for r in ours:
        try:
            client.delete_job(r["job_id"])
        except LabError as e:
            failed.append({"job_id": r["job_id"], "error": str(e)[:300]})
            continue
        deleted.append(r["job_id"])
        freed += int(r.get("bytes") or 0)
    return {"deleted": deleted, "failed": failed, "freed_bytes": freed, **seen}
