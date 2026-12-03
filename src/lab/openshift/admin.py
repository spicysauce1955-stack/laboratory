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
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from lab._util import parse_duration
from lab.core import LabError
from lab.openshift.kube import AdminOps, KubeError, KubeOps
from lab.openshift.objects import (
    OcpSettings,
    namespace_objects,
    parse_checkpoint_ttl_days,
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
    if settings.storage_class:
        return settings.storage_class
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
) -> dict[str, Any]:
    """Create or update the namespace's objects; idempotent.

    Created if absent; on a conflict the mutable kinds are patched. Never replaced: the token
    Secret (a re-run keeps the token) and ``lab-cancel`` (live cancel marks). Never patched: the
    PVC (its spec is immutable; a mismatch is reported). ``lab-schedule`` is not touched.
    ``health`` is polled up to ``health_timeout_s`` for the controller's ``/healthz``.

    ``settings`` is what the controller will use too (its Deployment carries them, F17): a value
    the controller could not use is refused here, before anything is applied.
    """
    try:
        parse_checkpoint_ttl_days(settings.checkpoint_ttl_days)
    except ValueError as e:
        raise LabError(f"{e}: unset it, or give the days a finished job's checkpoints stay on "
                       "the volume") from None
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
    for obj in objects:
        label = _label(obj)
        if api.create(obj):
            applied.append(label)
            continue
        kind, name = obj["kind"], obj["metadata"]["name"]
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
    if health is not None:
        deadline = clock() + health_timeout_s
        while True:
            try:
                health()
                ready = "ready"
                break
            except LabError:
                pass
            except Exception:  # noqa: BLE001 — the pod is still coming up
                pass
            if clock() >= deadline:
                break
            sleep(poll_s)
    out: dict[str, Any] = {"applied": applied, "kept": kept, "controller": ready,
                           "namespace": settings.namespace}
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
    window is open). ``None`` when the controller cannot list them."""
    try:
        rows = client.list_jobs()
    except LabError:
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
    answers (``None`` otherwise: the ConfigMap is the truth, the controller a bonus)."""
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
    in_use: Any = None
    if client is not None:
        try:
            in_use = (client.schedule() or {}).get("gpus_in_use")
        except LabError:
            in_use = None
    out["gpus_in_use"] = in_use
    return out


# ---------------------------------------------------------------- controller


def require_writable(root: Path) -> None:
    """Refuse to start on a volume this process cannot write (F18): a random OpenShift UID on an
    NFS export owned by someone else. The controller writes every job's state there, so it would
    otherwise fail later, on the first job, with a traceback. Raises :class:`LabError` worded by
    :func:`~lab.openshift.objects.unwritable_message`, plus this process's uid/gid."""
    probe = root / ".lab-write-probe"
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        name = errno.errorcode.get(e.errno) if e.errno is not None else None
        why = f"{name}: {e.strerror}" if name and e.strerror else (
            e.strerror or name or type(e).__name__)
        raise LabError(f"{unwritable_message(str(root), why)} (uid {os.getuid()}, "
                       f"gid {os.getgid()})") from None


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

    env = os.environ if environ is None else environ
    token = (env.get("LAB_OCP_TOKEN") or "").strip()
    if not token:
        raise LabError("LAB_OCP_TOKEN is not set: the controller will not serve an API without "
                       "a token (it comes from Secret lab-controller-token)")
    root = Path(env.get("LAB_OCP_DATA") or "/lab-data")
    require_writable(root)
    store = VolumeStore(root)
    # What setup rendered into the Deployment's env: every segment Job is built with it (F17).
    settings = OcpSettings.from_env(namespace, environ=env)
    controller = Controller(store, kube, settings)

    def schedule() -> Schedule | None:
        from lab.openshift.schedule import schedule_from_configmap

        return schedule_from_configmap(kube.read_configmap(SCHEDULE_CONFIGMAP) or {})

    from lab.openshift.controller import TICK_S

    server = make_server(store, token=token, schedule_reader=schedule, port=port, host=host,
                         last_tick_reader=lambda: controller.last_tick_at,
                         tick_health_reader=lambda: controller.tick_health, settings=settings,
                         tick_interval_s=TICK_S)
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
    for r in rows:
        jid, owner = str(r.get("job_id")), r.get("runs_dir_hash")
        if not owner:
            seen["unattributed"].append({"job_id": jid, "state": r["state"]})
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
