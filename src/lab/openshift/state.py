"""The controller's state on the shared volume: one directory per job, the only source of truth.

Under ``<root>/jobs/<job_id>/``:

* ``code.tar.gz`` -- the bundle (``put_bundle``; immutable once the job exists);
* ``spec.json`` -- the :class:`~lab.openshift.objects.OcpJobSpec` (``put_spec``);
* ``state.json`` -- the :class:`JobRecord`, written only by the controller, always whole
  (temp file + ``os.replace``), so a reader or a restarted controller sees the previous record or
  the next one, never a torn one;
* ``segments.jsonl`` -- one line per segment, appended by the pod wrapper (read-only here);
* ``checkpoint/``, ``run/``, ``logs.txt`` ... -- the pod's, see :mod:`lab.openshift.wrapper`;
* ``code/`` and ``venv/`` -- the extracted bundle and its environment, the job's *workspace*:
  removed by the controller once the job has finished (:meth:`VolumeStore.remove_workspace`).

A job exists for the controller once ``state.json`` does: ``put_spec`` writes it last.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from lab._util import atomic_write_text
from lab.models import GpuRelease, JobState
from lab.openshift.objects import OcpJobSpec
from lab.openshift.wrapper import JOB_ID_RE, RECORDS_FILE
from lab.store import TERMINAL_STATES

#: The job store's own terminal set (one definition: the controller and the laptop must agree).
TERMINAL = TERMINAL_STATES
#: A job's workspace under its directory: the extracted bundle and the venv built from it. The
#: bulk of a job's files (a venv has thousands), and of no use once the job has finished.
WORKSPACE_DIRS = ("venv", "code")


class StoreError(Exception):
    """A request the store refuses (the HTTP layer maps these to status codes)."""


class JobExists(StoreError):
    """The job already has a record: its spec and code are fixed."""


class BundleMissing(StoreError):
    """A spec arrived before its code bundle."""


class JobRecord(BaseModel):
    """What the controller knows about one job, across all of its segments."""

    job_id: str
    state: JobState = JobState.queued
    paused_reason: str | None = None
    end_reason: str | None = None
    exit_code: int | None = None
    segments: int = 0  # segments started; the active (or last) one is number ``segments``
    # The segment Job that may still hold GPUs: its release not confirmed yet, nor its Job seen
    # finished with no pod pending or running (S-1: then let go, its release still unconfirmed).
    active_job: str | None = None
    active_started_at: datetime | None = None
    run_seconds: float = 0.0  # entrypoint time, summed: the run-time budget
    # The wrapper's time in the pod x GPUs, summed from its records: from the run container's start
    # (setup holds the GPUs too) to its end. A wait for quota, scheduling or an image is not in it.
    gpu_seconds: float = 0.0
    ever_saved: bool = False
    unsaved_pauses: int = 0
    last_checkpoint_bytes: int = 0
    started_at: datetime | None = None
    ended_at: datetime | None = None
    gpu_release: list[GpuRelease] = Field(default_factory=list)  # one entry per ended segment
    terminal_at: datetime | None = None  # when the controller recorded the end (GC clock)
    # Controller bookkeeping, so a restarted controller carries on mid-segment.
    ingested_segments: int = 0  # the last segment whose outcome has been applied
    active_close_at: datetime | None = None  # the close of the window the active segment is in
    active_deadline_at: datetime | None = None  # its activeDeadlineSeconds, as a time
    release_started_at: datetime | None = None  # first delete of its Job (saved before the delete)
    # Why the active segment has no running pod, in the cluster's words (a FailedCreate Event:
    # "exceeded quota ..."; an unschedulable pod: "Insufficient nvidia.com/gpu"). ``None`` once
    # it runs or the segment ends. Shown by ``lab status``; never acted on.
    waiting_reason: str | None = None
    # A *definitive* waiting reason (``CreateContainerConfigError``) is acted on once it has been
    # seen on enough consecutive ticks: how many, and the tick of the last one -- so a reason
    # persisted before a controller restart (or a gap in the watching) does not count.
    definitive_sightings: int = 0
    definitive_seen_at: datetime | None = None
    # The tick of the *first* of those consecutive sightings: a refusal only for the nodes'
    # labels or taints must last ``NODE_FIT_PATIENCE`` from here before it is believed (I-1).
    definitive_since: datetime | None = None
    # Since when the active segment has been over with no record readable: its outcome waits up
    # to ``RECORD_GRACE_S`` from here for the record to show (an NFS-like volume can hide a fresh
    # file for a minute), then reads the pod log, and only then decides from the Job's end.
    record_wait_since: datetime | None = None
    # ``venv/`` and ``code/`` are gone (removed once the job finished): never walked again, by
    # this controller or a restarted one.
    workspace_cleaned: bool = False


class VolumeStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()  # the HTTP server's threads; one controller per volume

    def job_dir(self, job_id: str) -> Path:
        """``<root>/jobs/<job_id>``; anything but a real job id is refused (it becomes a path)."""
        if not isinstance(job_id, str) or JOB_ID_RE.fullmatch(job_id) is None:
            raise ValueError(f"not a job id: {job_id!r}")
        return self.root / "jobs" / job_id

    # ------------------------------------------------------------------ reads

    def spec(self, job_id: str) -> OcpJobSpec:
        return OcpJobSpec.model_validate_json((self.job_dir(job_id) / "spec.json").read_text())

    def record(self, job_id: str) -> JobRecord:
        return JobRecord.model_validate_json((self.job_dir(job_id) / "state.json").read_text())

    def segments(self, job_id: str) -> list[dict[str, Any]]:
        """The wrapper's segment records, in order. A line that does not parse to an object with
        an integer ``segment`` is skipped: a record torn by a full disk must not hide the ones
        after it (the wrapper starts its record on a fresh line).

        Read fresh each time, after a listing of the job directory: on an NFS-like volume the
        READDIR is what replaces a cached "no such file" for it (best effort, never an error)."""
        d = self.job_dir(job_id)
        try:
            os.listdir(d)
        except OSError:
            pass  # the read below says what is wrong, if anything
        try:
            raw = (d / RECORDS_FILE).read_bytes()
        except FileNotFoundError:
            return []
        out: list[dict[str, Any]] = []
        for line in raw.splitlines():
            try:
                obj = json.loads(line)
            except ValueError:  # JSONDecodeError and UnicodeDecodeError
                continue
            seg = obj.get("segment") if isinstance(obj, dict) else None
            if isinstance(seg, int) and not isinstance(seg, bool):
                out.append(obj)
        return out

    def job_ids(self) -> list[str]:
        """Jobs with a record, sorted. A directory with only a bundle is an upload in progress."""
        try:
            entries = list((self.root / "jobs").iterdir())
        except FileNotFoundError:
            return []
        return sorted(
            p.name for p in entries
            if JOB_ID_RE.fullmatch(p.name) and (p / "state.json").is_file()
        )

    def abandoned_uploads(self, *, older_than: float,
                          known: Iterable[str] = ()) -> list[str]:
        """Job directories holding only an upload -- a ``code.tar.gz`` (or its temp file) but no
        ``spec.json`` and no ``state.json`` -- with nothing in them modified since the epoch
        second ``older_than``: a submit that died between its bundle and its spec (or whose spec
        was refused). No record means no job, so nothing else would ever remove them. ``known``
        (jobs with a record, already listed by the caller) are skipped without a look."""
        try:
            entries = list((self.root / "jobs").iterdir())
        except FileNotFoundError:
            return []
        skip = set(known)
        out: list[str] = []
        for d in entries:
            if d.name in skip or JOB_ID_RE.fullmatch(d.name) is None:
                continue
            if not d.is_dir() or d.is_symlink():
                continue
            try:
                names = os.listdir(d)
                if "state.json" in names or "spec.json" in names:
                    continue
                if not any(n == "code.tar.gz" or n.startswith(".code.tar.gz.") for n in names):
                    continue
                newest = max([d.lstat().st_mtime, *((d / n).lstat().st_mtime for n in names)])
            except OSError:
                continue
            if newest < older_than:
                out.append(d.name)
        return sorted(out)

    def remove_abandoned_upload(self, job_id: str) -> bool:
        """Remove ``job_id``'s upload-only directory; ``False`` (nothing removed) when a spec or
        a record has appeared meanwhile -- checked under the lock ``put_spec`` takes."""
        d = self.job_dir(job_id)
        with self._lock:
            if (d / "spec.json").exists() or (d / "state.json").exists():
                return False
            shutil.rmtree(d)
        return True

    def free_bytes(self) -> int:
        st = os.statvfs(self.root)
        return st.f_bavail * st.f_frsize

    # ------------------------------------------------------------------ writes

    def write_record(self, rec: JobRecord) -> None:
        atomic_write_text(self.job_dir(rec.job_id) / "state.json", rec.model_dump_json(indent=2))

    def put_bundle(self, job_id: str, data: bytes) -> None:
        self.put_bundle_stream(job_id, [data])

    def put_bundle_stream(self, job_id: str, chunks: Iterable[bytes]) -> int:
        """Write the bundle from ``chunks`` without ever holding it whole in memory (the
        controller pod's limit is far below the largest bundle). Temp file, fsync, then
        ``os.replace``; the temp file is removed on any error, including one raised by ``chunks``
        itself (the HTTP layer's size-limit refusal), so no partial ``code.tar.gz`` is left.
        Returns the bytes written."""
        d = self.job_dir(job_id)
        if (d / "state.json").exists():
            raise JobExists(f"job {job_id} already exists; its code cannot change")
        d.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".code.tar.gz.", suffix=".tmp")
        total = 0
        try:
            with os.fdopen(fd, "wb") as f:
                for chunk in chunks:
                    f.write(chunk)
                    total += len(chunk)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o644)
            with self._lock:
                if (d / "state.json").exists():
                    raise JobExists(f"job {job_id} already exists; its code cannot change")
                os.replace(tmp, d / "code.tar.gz")
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return total

    def link_bundle(self, job_id: str, src: Path) -> None:
        """``src`` as the job's bundle: hard-linked (one copy on the volume however many jobs
        share it -- a workload's workers), or copied when the volume refuses a link. Nobody
        writes a bundle once it is in place, so the shared inode never changes under a job.
        Either way it ends 0o644, as every job's bundle (:meth:`put_bundle_stream`)."""
        d = self.job_dir(job_id)
        if (d / "state.json").exists():
            raise JobExists(f"job {job_id} already exists; its code cannot change")
        d.mkdir(parents=True, exist_ok=True)
        dst = d / "code.tar.gz"
        with self._lock:
            if (d / "state.json").exists():
                raise JobExists(f"job {job_id} already exists; its code cannot change")
            try:
                os.link(src, dst)
            except FileExistsError:
                raise JobExists(f"job {job_id} already has a bundle") from None
            except OSError:
                linked = False  # EXDEV, EPERM, an NFS export without links: copy it instead
            else:
                try:
                    os.chmod(dst, 0o644)  # the shared inode: the source's mode was its own
                    linked = True
                except OSError:
                    os.unlink(dst)
                    linked = False
        if not linked:
            with src.open("rb") as f:
                self.put_bundle_stream(job_id, iter(lambda: f.read(1 << 20), b""))

    def put_spec(self, spec: OcpJobSpec) -> None:
        """Accept a job: the spec, then a ``queued`` record (which makes it exist)."""
        d = self.job_dir(spec.job_id)
        with self._lock:
            if (d / "state.json").exists():
                raise JobExists(f"job {spec.job_id} already exists")
            if not (d / "code.tar.gz").is_file():
                raise BundleMissing(f"job {spec.job_id} has no code bundle; upload it first")
            atomic_write_text(d / "spec.json", spec.model_dump_json(indent=2))
            self.write_record(JobRecord(job_id=spec.job_id))

    def remove_checkpoint(self, job_id: str) -> bool:
        """Delete ``checkpoint/``; ``True`` if there was one."""
        path = self.job_dir(job_id) / "checkpoint"
        if not path.exists():
            return False
        shutil.rmtree(path)
        return True

    def remove_workspace(
        self, job_id: str, *, until: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> bool:
        """Delete the job's ``venv/`` and ``code/`` (:data:`WORKSPACE_DIRS`), bottom-up; ``True``
        once both are gone. Only for a *finished* job: a paused one resumes into them.

        On an NFS-like volume every entry is a round trip and a venv has thousands, so this
        stops once ``clock()`` reaches ``until`` and returns ``False``: what is left stays for the
        next call. An entry that vanishes meanwhile is gone, not an error (``lab openshift gc``
        may be removing the same files); a symlink is removed as a link, never followed. Any
        other error raises, and the next call carries on from what is left."""
        d = self.job_dir(job_id)
        return all(_remove_tree(d / name, until, clock) for name in WORKSPACE_DIRS)


def remove_tree(root: Path, *, until: float | None = None,
                clock: Callable[[], float] = time.monotonic) -> bool:
    """Remove ``root`` bottom-up, as :meth:`VolumeStore.remove_workspace` does: ``True`` once it
    is gone (or was never there), ``False`` when ``clock()`` reached ``until`` first -- what is
    left stays for the next call. A vanished entry is gone, not an error; a symlink is removed
    as a link, never followed; any other error raises."""
    return _remove_tree(root, until, clock)


def _remove_tree(root: Path, until: float | None, clock: Callable[[], float]) -> bool:
    """Remove ``root`` bottom-up (see :meth:`VolumeStore.remove_workspace`): ``True`` once it is
    gone, ``False`` when ``clock()`` reached ``until`` first."""
    try:
        if not stat.S_ISDIR(os.lstat(root).st_mode):
            root.unlink()  # a file or a link where the directory was: the name, not its target
            return True
    except FileNotFoundError:
        return True
    # topdown=False lists each directory after its contents; a link to a directory is listed
    # among the directories but not entered (followlinks=False), and removed as a link below.
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            if until is not None and clock() >= until:
                return False
            _gone(os.unlink, os.path.join(dirpath, name))
        for name in dirnames:
            if until is not None and clock() >= until:
                return False
            path = os.path.join(dirpath, name)
            try:
                _gone(os.rmdir, path)
            except NotADirectoryError:
                _gone(os.unlink, path)  # a link to a directory
    _gone(os.rmdir, os.fspath(root))
    return True


def _gone(remove: Callable[[str], None], path: str) -> None:
    try:
        remove(path)
    except FileNotFoundError:
        pass  # removed meanwhile: what we wanted


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
