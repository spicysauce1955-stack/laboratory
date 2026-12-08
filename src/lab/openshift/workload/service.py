"""The single writer of every workload's durable record. Pure Python: no kubernetes, no HTTP.

Every mutation is write-then-apply under that workload's lock: the event is fsynced to the
ledger first, then folded into memory. If the write fails the state is unchanged. If the fold
fails after a durable write (a bug) the workload is marked broken and a reload decides: the disk
is the truth. ``Ledger.load`` truncates a torn tail, so it only runs in :meth:`load_all`, before
a workload is registered.

Running items: workers claim an item under a lease, keep it with heartbeats (in memory only),
and end it with ``complete``, ``fail`` or ``release``. Every one of those checks, before it
writes, that the lease is the item's open lease and its caller's: an event ``apply`` refused
would mark the workload broken. A claim with nothing to hand out long-polls on the workload's
condition, which every committed event wakes. A result is accepted only once ``committed/``
verifies (:mod:`lab.openshift.workload.results`); that check reads the volume outside the lock,
so hashing a large result never stalls the workload's heartbeats, and whatever it decides is
re-checked under the lock before it is written. Lock order: a workload's lock, then the
registry's (``_mark_broken``); never the reverse. The worker-token and worker-registry locks are
leaves.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import itertools
import math
import os
import re
import secrets
import stat
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lab.events.sanitize import MASK, mask_text
from lab.openshift.decide import STORAGE_MARGIN_BYTES
from lab.openshift.state import remove_tree
from lab.openshift.workload import model, results
from lab.openshift.workload.decide import (
    LEASE_TTL_S,
    VERIFY_GRACE_S,
    VERIFY_HARD_CAP_S,
    LeaseView,
    WorkerView,
    WorkloadDecision,
    decide_workload,
)
from lab.openshift.workload.ledger import Ledger, LedgerCorrupt, LedgerError, _fsync_dir
from lab.openshift.workload.model import (
    RECEIPT_KEYS_MAX,
    AppendRefused,
    AppendRequest,
    Attempt,
    Event,
    Item,
    ItemState,
    Receipt,
    WorkloadPhase,
    WorkloadSpec,
    WorkloadState,
)

#: A snapshot is written once at least SNAPSHOT_EVERY events **and** at least
#: max(SNAPSHOT_MIN_BYTES, the last snapshot's size) bytes of ledger were appended since the last
#: one, so writing snapshots costs at most as much as writing the ledger (I-4).
SNAPSHOT_EVERY = 500
SNAPSHOT_MIN_BYTES = 4 << 20
ITEMS_PAGE_MAX = 5000
ITEMS_PAGE_DEFAULT = 500
HEARTBEAT_S = 20.0
#: A claim long-polls at most this long server-side (the spec's ceiling).
CLAIM_WAIT_MAX_S = 30.0
REASON_MAX = 500
#: The file limit of a result, on every path that accepts one (P2-R20; results' own).
RESULT_FILES_MAX = results.RESULT_FILES_MAX
#: P2-R26: a controller tick starts verifications on its own thread for at most this long --
#: expiry, completion and fence-clear checks alike, every workload's together, oldest first
#: within each; past it no hash begins, and the rest wait for the next tick. The controller
#: sets ONE deadline for its whole workload pass (``tick(verify_until=...)``).
VERIFY_BUDGET_S = 5.0
#: I4, P2-R26: no result over this many bytes (a stat walk's sum, nothing read) is hashed on an
#: HTTP thread or on the tick's: the service's background verifier hashes it, one at a time,
#: and the tick acts on the verdict a later tick.
VERIFY_INLINE_MAX_BYTES = 256 << 20
#: I4: final verdicts kept by result (a few hundred bytes each), the oldest dropped first; the
#: background verifier's latest verdict that is not final yet is kept likewise until read.
VERDICTS_KEPT = 4096
#: P2-R26: results waiting for the background verifier, at most (each once). A result that
#: finds the queue full is offered again by a later tick.
VERIFY_QUEUE_MAX = 1024
LEASE_MISMATCH = "lease is not yours or no longer open"
#: P2-R24: a checkpoint on a lease whose result was handed in (``completion_claimed``).
HANDED_IN = "this item's result was already handed in"
#: The files route's one refusal, whatever the reason (:meth:`WorkloadService.result_file`).
NO_SUCH_FILE = "no such file"
SECRET_FILE = ".worker-secret"
TOKEN_FILE = "worker.token"
#: An item's checkpoint, the one before it and an unfinished save (the SDK's names): removed
#: once the item's result is accepted (I2; :meth:`WorkloadService.clean_checkpoints`).
CHECKPOINT_DIRS = ("checkpoint", "checkpoint.prev", "checkpoint.staging")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
#: ``(window_open, window_left_s, min_slice_s)``: what the schedule allows right now.
Window = Callable[[], tuple[bool, float | None, float]]
#: A workload's live worker jobs and why its items wait on them (:class:`model.WorkerCounts`):
#: the controller's view from its last tick (it alone knows the jobs).
WorkersReader = Callable[[str], model.WorkerCounts]


def _checkpoint_due(it: Item) -> bool:
    """Whether ``it``'s checkpoint may be removed: its result is accepted (final) and no worker
    of it can still write -- no lease, and no fence (the fence holds until the worker it names
    is gone)."""
    return (it.state is ItemState.succeeded and it.lease_id is None
            and it.fence_worker is None)


class WorkloadError(Exception):
    """A refusal: ``status`` is the HTTP status. ``broken`` marks the 503 for a workload the
    controller cannot load -- final news, not an outage (a client must not wait it out)."""

    def __init__(self, status: int, message: str, *, broken: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.broken = broken


_VerdictKey = tuple[str, str, int, str]  # workload, item, attempt, result.json's sha256


class _Verdicts:
    """Verifications by result (I4): one result is hashed once, however many completes and
    ticks ask. A final verdict (``visible``) is kept, the oldest of :data:`VERDICTS_KEPT`
    dropped first; one not visible yet is not, since the volume may still show it. While one
    caller verifies a result, another waits for its verdict up to ``wait_s`` -- or, with
    ``None``, does not wait and gets ``None``: the tick leaves it to the caller already on it.

    P2-R26: a result too big to hash on the caller's thread is :meth:`submit`-ted to ONE
    background thread (a daemon, started when the service begins serving, or by the first
    submit): a FIFO of at most :data:`VERIFY_QUEUE_MAX` results, deduplicated by the same
    in-flight Events -- a queued result counts as being verified. Its final verdict is kept as
    above; its latest one that is not final is kept too, until :meth:`known` hands it out once,
    so a tick can act on "still not visible" (the grace) instead of waiting forever."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: OrderedDict[_VerdictKey, results.Verdict] = OrderedDict()
        #: Queued for, or under way in, any thread: who asks meanwhile waits or skips.
        self._running: dict[_VerdictKey, threading.Event] = {}
        #: The background verifier's latest not-final verdicts, until read (:meth:`known`).
        self._latest: OrderedDict[_VerdictKey, results.Verdict] = OrderedDict()
        self._queue: OrderedDict[_VerdictKey, Callable[[], results.Verdict]] = OrderedDict()
        self._wake = threading.Condition(self._lock)
        self._thread: threading.Thread | None = None

    def get(self, key: _VerdictKey, check: Callable[[], results.Verdict], *,
            wait_s: float | None) -> results.Verdict | None:
        deadline = None if wait_s is None else time.monotonic() + wait_s
        while True:
            with self._lock:
                kept = self._kept.get(key)
                if kept is not None:
                    self._kept.move_to_end(key)
                    return kept
                running = self._running.get(key)
                if running is None:
                    running = self._running[key] = threading.Event()
                    break
            left = None if deadline is None else deadline - time.monotonic()
            if left is None or left <= 0 or not running.wait(left):
                return None
            # over: kept now -- or not final, and this caller checks again itself
        verdict: results.Verdict | None = None
        try:
            verdict = check()
            return verdict
        finally:
            with self._lock:
                if verdict is not None and verdict.visible:
                    self._keep(key, verdict)
                self._running.pop(key, None)
            running.set()

    def _keep(self, key: _VerdictKey, verdict: results.Verdict) -> None:
        """Caller holds the lock."""
        self._latest.pop(key, None)
        self._kept[key] = verdict
        while len(self._kept) > VERDICTS_KEPT:
            self._kept.popitem(last=False)

    def known(self, key: _VerdictKey) -> tuple[results.Verdict | None, bool]:
        """What is known of ``key`` without checking anything: ``(verdict, in_progress)``. The
        kept final verdict; else, while a check of it is queued or under way, ``(None, True)``;
        else the background verifier's latest not-final verdict (handed out once: whoever asks
        next checks again)."""
        with self._lock:
            kept = self._kept.get(key)
            if kept is not None:
                self._kept.move_to_end(key)
                return kept, False
            if key in self._running:
                return None, True
            return self._latest.pop(key, None), False

    def submit(self, key: _VerdictKey, check: Callable[[], results.Verdict]) -> bool:
        """Queue ``check`` for the background verifier. True when a verdict is coming (queued
        now, already queued or under way, or kept); False when the queue is full -- offered
        again later. Never blocks, never checks anything."""
        with self._lock:
            if key in self._kept or key in self._running:
                return True
            if len(self._queue) >= VERIFY_QUEUE_MAX:
                return False
            self._running[key] = threading.Event()
            self._queue[key] = check
            self._wake.notify()
            started = self._thread is not None
        if not started:
            self.start()
        return True

    def start(self) -> None:
        """Start the background verifier, once (a daemon: it holds nothing durable)."""
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._serve, name="lab-workload-verifier",
                                            daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            with self._lock:
                while not self._queue:
                    self._wake.wait()
                key, check = self._queue.popitem(last=False)
                done = self._running[key]
            verdict: results.Verdict | None = None
            try:
                verdict = check()
            except Exception as e:  # noqa: BLE001 -- the verifier outlives any one result
                sys.stderr.write(f"lab-controller workloads: verifying {key[0]} {key[1]} "
                                 f"attempt {key[2]} failed: {type(e).__name__}: {e}; a later "
                                 "tick checks it again\n")
            finally:
                with self._lock:
                    if verdict is not None and verdict.visible:
                        self._keep(key, verdict)
                    elif verdict is not None:
                        self._latest[key] = verdict
                        self._latest.move_to_end(key)
                        while len(self._latest) > VERDICTS_KEPT:
                            self._latest.popitem(last=False)
                    self._running.pop(key, None)
                done.set()


class _Entry:
    def __init__(self, ledger: Ledger, state: WorkloadState, *, snapshot_bytes: int = 0,
                 events_since: int = 0, bytes_since: int = 0) -> None:
        self.ledger = ledger
        self.state = state
        self.lock = threading.Lock()
        #: Bound to ``lock``: a claim long-polls on it (``wait`` releases the lock); every
        #: committed event and every tick wakes it.
        self.cond = threading.Condition(self.lock)
        # the snapshot cadence (see SNAPSHOT_EVERY); guarded by ``lock``
        self.snapshot_bytes = snapshot_bytes
        self.events_since = events_since
        self.bytes_since = bytes_since
        #: Each open lease's item key, kept by ``_commit``; guarded by ``lock``. Only an index:
        #: every lookup re-checks the item's own lease.
        self.leases: dict[str, str] = {
            it.lease_id: key for key, it in state.items.items() if it.lease_id is not None}
        #: In memory only, guarded by ``lock``: a lease's last heartbeat (never the ledger --
        #: thousands of items every 20 s would bloat it) and when its completion was claimed. A
        #: restart forgets both and ``started_at`` stands in: that is the restart grace.
        self.seen: dict[str, datetime] = {}
        self.completed: dict[str, datetime] = {}
        #: Item directory name -> key, for the files route (:meth:`WorkloadService.result_file`);
        #: guarded by ``lock``. Built on the first download and extended as items are added
        #: (they only ever are, in order) -- never a hash of every key per request.
        self.item_dirs: dict[str, str] = {}
        self.item_dirs_upto = 0


def _result_data(verdict: results.Verdict) -> dict[str, Any]:
    """What an ``accepted`` event records of a verified result: its digest and file count."""
    return {"result_sha256": verdict.result_sha256, "files": verdict.files}


def _open_attempt(it: Item) -> Attempt | None:
    """The attempt holding ``it``'s open lease (``None``: no lease is open)."""
    if it.lease_id is None:
        return None
    return next((a for a in reversed(it.history) if a.lease_id == it.lease_id), None)


class WorkloadService:
    def __init__(self, root: Path, *,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC),
                 started_at: datetime | None = None,
                 window: Window = lambda: (True, None, 0.0),
                 data_mount: str = "/lab-data",
                 workers_reader: WorkersReader | None = None) -> None:
        self.dir = root / "workloads"
        self._now = now
        #: No lease expires until a full lease period after this: while the controller was
        #: down it could not hear heartbeats (decide's RESTART_GRACE_S). The controller resets
        #: it when it begins serving (:meth:`begin_serving`).
        self.started_at = started_at if started_at is not None else now()
        #: What the schedule allows now; a claim hands out nothing while the window is shut.
        #: Read under a workload's lock, so it must answer at once (a snapshot, never a read).
        #: The controller sets it to its own (``Controller.workload_window``).
        self.window = window
        #: M4: the volume's free bytes as the controller last read them (``None``: unknown,
        #: which never refuses). Below the storage margin a job needs to start, a claim hands
        #: out nothing. Read under a workload's lock: a snapshot, never a read. The controller
        #: sets it to its own (``Controller.workload_free_bytes``).
        self.free_bytes: Callable[[], int | None] = lambda: None
        #: The status's worker counts (``None``: ``running`` is the running items' count and
        #: ``starting`` 0, :func:`model.status_view`).
        #: Called outside every workload lock; the controller sets it (``workload_workers``).
        self.workers_reader = workers_reader
        #: Where job pods mount the volume. Claims answer paths relative to its root.
        self.data_mount = data_mount
        self._reg = threading.Lock()
        self._entries: dict[str, _Entry] = {}
        # A create's request id, scoped by the project store that sent it (runs_dir_hash):
        # another user's identical --request-id never collides with, or names, yours (M-2).
        self._by_request: dict[tuple[str, str], str] = {}
        self.broken: dict[str, str] = {}
        #: Live worker jobs per workload (the controller registers them); a leaf lock.
        self._workers: dict[str, set[str]] = {}
        self._workers_lock = threading.Lock()
        #: Worker jobs per workload that were granted an item at least once (P2-R16), kept past
        #: forget_worker until the controller drops the job (:meth:`drop_worker`). Under
        #: ``_workers_lock``, as is the next.
        self._ever_claimed: dict[str, set[str]] = {}
        #: Per workload, moved by every operation that may let its workers run again: what
        #: clears the controller's block (:meth:`generation`). In memory, as the block is.
        self._generation: dict[str, int] = {}
        #: Per workload, moved by every item-adding append: what makes a blocked workload's
        #: next probe due at once, without clearing the block (:meth:`appends`, P2-R22).
        self._appends: dict[str, int] = {}
        #: Accepted items whose checkpoint is still to be removed, oldest first
        #: (:meth:`clean_checkpoints`, I2). In memory: a restart queues again every accepted
        #: item that ever recorded one. A leaf lock.
        self._checkpoints_due: dict[tuple[str, str], None] = {}
        self._checkpoints_lock = threading.Lock()
        #: Verdicts by result, shared by ``complete`` and the tick (I4).
        self._verdicts = _Verdicts()
        #: The tick's verification budget is measured on this clock (VERIFY_BUDGET_S).
        self.monotonic: Callable[[], float] = time.monotonic
        #: The worker secret once read; a leaf lock.
        self._secret: bytes | None = None
        self._secret_lock = threading.Lock()

    # -- loading ---------------------------------------------------------------------------

    def load_all(self) -> None:
        """Load every workload on the volume. Never raises: this runs before the controller's
        server exists, and an exception here would take every OpenShift job in the namespace
        down with it (I-1). A workload that cannot be loaded, for any reason, is ``broken``; a
        directory that cannot be listed loads nothing and says so on stderr."""
        try:
            if not self.dir.is_dir():
                return
            wdirs = sorted(self.dir.iterdir())
        except Exception as e:  # noqa: BLE001 -- the controller must still start
            sys.stderr.write(f"lab-controller workloads: cannot list {self.dir}: "
                             f"{type(e).__name__}: {e}; no workload is served\n")
            return
        for wdir in wdirs:
            wid = wdir.name
            try:
                if not wdir.is_dir() or not (wdir / "workload.json").exists():
                    continue  # an upload in progress, an orphan, or the worker secret
                ledger = Ledger(wdir)
                state = ledger.load()
            except LedgerError as e:
                self.broken[wid] = str(e)
                continue
            except Exception as e:  # noqa: BLE001 -- one workload never stops the others
                self.broken[wid] = f"{type(e).__name__}: {e}"
                continue
            loaded = ledger.loaded
            with self._reg:
                self._entries[wid] = _Entry(
                    ledger, state, snapshot_bytes=loaded.snapshot_bytes,
                    events_since=loaded.tail_events, bytes_since=loaded.tail_bytes)
                if state.spec.request_id:
                    self._by_request.setdefault(
                        (state.spec.runs_dir_hash, state.spec.request_id), wid)
            # I2: removed before the restart, or not: a removal finds nothing and is done
            self._queue_checkpoints(wid, [k for k, it in state.items.items()
                                          if it.ever_checkpointed and _checkpoint_due(it)])
            try:  # a workload created before tokens existed, or one whose file was lost
                self._write_token_file(wid)
            except Exception as e:  # noqa: BLE001 -- its workers are refused; nothing else is
                why = e.message if isinstance(e, WorkloadError) else f"{type(e).__name__}: {e}"
                sys.stderr.write(f"lab-controller workloads: {wid}: cannot write its "
                                 f"{TOKEN_FILE}: {why}\n")

    def begin_serving(self) -> None:
        """The controller is about to serve: every workload is loaded and every live worker
        registered. The restart grace counts from here, never from construction -- a slow
        :meth:`load_all` (or the controller's worker scan) would otherwise use it up. Which
        live workers already claimed is read back from the items' attempts (once), so one that
        claimed before a restart is never taken for a worker that cannot run (P2-R16)."""
        for wid in self.loaded():
            with self._workers_lock:
                live = set(self._workers.get(wid, ()))
            if not live:
                continue
            try:
                entry = self._entry(wid)
            except WorkloadError:
                continue
            with entry.lock:
                ids = {a.worker_id for it in entry.state.items.values() for a in it.history
                       if a.worker_id in live}
            if ids:
                with self._workers_lock:
                    self._ever_claimed.setdefault(wid, set()).update(ids)
        self._verdicts.start()  # P2-R26: big results are hashed there, never on a tick
        self.started_at = self._now()

    def loaded(self) -> dict[str, WorkloadSpec]:
        """Every workload that is loaded and not broken, with its (immutable) spec: what the
        controller's tick decides for, in id order."""
        with self._reg:
            return {wid: self._entries[wid].state.spec for wid in sorted(self._entries)
                    if wid not in self.broken}

    def worker_of(self, job_id: str) -> str | None:
        """The loaded workload whose state names ``job_id`` as its worker -- an item's open
        lease, or its fence -- or ``None``. Only a registered worker of a workload is granted a
        lease there, so this tells the controller a worker job it cannot read the spec of."""
        for wid in self.loaded():
            try:
                entry = self._entry(wid)
            except WorkloadError:
                continue  # broken meanwhile: nothing it holds is decided on
            with entry.lock:
                for it in entry.state.items.values():
                    att = _open_attempt(it)
                    if it.fence_worker == job_id or (att is not None
                                                     and att.worker_id == job_id):
                        return wid
        return None

    def lease_holders(self) -> dict[str, set[str]]:
        """Per loaded workload, the workers holding an open lease (at most its limit each): the
        index of open leases, never a scan of the items."""
        out: dict[str, set[str]] = {}
        for wid in self.loaded():
            try:
                entry = self._entry(wid)
            except WorkloadError:
                continue
            with entry.lock:
                for lease, key in entry.leases.items():
                    it = entry.state.items.get(key)
                    att = _open_attempt(it) if it is not None and it.lease_id == lease else None
                    if att is not None:
                        out.setdefault(wid, set()).add(att.worker_id)
        return out

    def bundle_path(self, wid: str) -> Path:
        """``workloads/<wid>/code.tar.gz``: the code every worker job of ``wid`` runs."""
        model.check_workload_id(wid)
        return Ledger(self.dir / wid).bundle_path

    # -- lookup ----------------------------------------------------------------------------

    def _entry(self, wid: str) -> _Entry:
        try:
            model.check_workload_id(wid)
        except ValueError as e:
            raise WorkloadError(400, str(e)) from e
        with self._reg:
            reason = self.broken.get(wid)
            entry = self._entries.get(wid)
        if reason is not None:
            raise WorkloadError(503, f"workload {wid} cannot be loaded: {reason}", broken=True)
        if entry is None:
            raise WorkloadError(404, "no such workload")
        return entry

    def _hot_entry(self, wid: str) -> _Entry:
        """The worker hot path's lookup (C-3): ``create`` holds the registry lock across fsyncs,
        so an already-registered workload is read without it. A dict read is atomic in CPython
        and an entry, once registered, is never removed; anything else takes the locked path,
        which raises the right refusal."""
        entry = self._entries.get(wid)
        if entry is None or wid in self.broken:
            return self._entry(wid)
        return entry

    def _check_loaded(self, wid: str) -> None:
        """Caller holds the workload's lock: one marked broken meanwhile serves nothing."""
        reason = self.broken.get(wid)  # an atomic dict read, as in _hot_entry
        if reason is not None:
            raise WorkloadError(503, f"workload {wid} cannot be loaded: {reason}", broken=True)

    def _mark_broken(self, wid: str, reason: str) -> WorkloadError:
        with self._reg:
            self.broken[wid] = reason
        return WorkloadError(503, f"workload {wid} cannot be loaded: {reason}", broken=True)

    def _commit(self, wid: str, entry: _Entry, ev: Event) -> None:
        """Durable first, then in memory. Caller holds the workload's lock."""
        try:
            written = entry.ledger.append(ev)
        except LedgerCorrupt as e:
            raise self._mark_broken(wid, str(e)) from e
        except OSError as e:
            raise WorkloadError(
                503, f"the workload's ledger could not be written: {e.strerror or e}") from e
        try:
            model.apply(entry.state, ev)
        except Exception as e:
            raise self._mark_broken(wid, f"event {ev.seq} could not be applied: {e}") from e
        lease, key = ev.data.get("lease_id"), ev.data.get("key")
        if isinstance(lease, str) and isinstance(key, str):
            it = entry.state.items.get(key)
            if it is not None and it.lease_id == lease:
                entry.leases[lease] = key
            else:  # closed (or never this item's): forget what was kept in memory for it
                entry.leases.pop(lease, None)
                entry.seen.pop(lease, None)
                entry.completed.pop(lease, None)
        if ev.kind in ("accepted", "fence_cleared") and isinstance(key, str):
            it = entry.state.items.get(key)
            if it is not None and _checkpoint_due(it):
                self._queue_checkpoints(wid, [key])
        entry.cond.notify_all()  # anything may have become claimable, or a reason to stop
        entry.events_since += 1
        entry.bytes_since += written
        if (entry.events_since >= SNAPSHOT_EVERY
                and entry.bytes_since >= max(SNAPSHOT_MIN_BYTES, entry.snapshot_bytes)):
            entry.events_since = entry.bytes_since = 0  # a failed one waits as long again
            with contextlib.suppress(OSError):  # a snapshot is only a cache
                entry.snapshot_bytes = entry.ledger.write_snapshot(entry.state)

    # -- create ----------------------------------------------------------------------------

    def put_bundle(self, wid: str, chunks: Iterable[bytes]) -> None:
        try:
            model.check_workload_id(wid)
        except ValueError as e:
            raise WorkloadError(400, str(e)) from e
        ledger = Ledger(self.dir / wid)
        with self._reg:
            if wid in self._entries or wid in self.broken or ledger.spec_path.exists():
                raise WorkloadError(409, f"workload {wid} already exists")
        ledger.wdir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=ledger.wdir, prefix=".bundle.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                for chunk in chunks:
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            with self._reg:  # serialised with create's bundle check
                if wid in self._entries or wid in self.broken or ledger.spec_path.exists():
                    raise WorkloadError(409, f"workload {wid} already exists")
                os.replace(tmp, ledger.bundle_path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
            raise

    def create(self, spec: WorkloadSpec) -> tuple[int, dict[str, Any]]:
        wid = spec.workload_id
        digest = spec.digest()
        with self._reg:
            if wid in self.broken:
                raise WorkloadError(503, f"workload {wid} cannot be loaded: {self.broken[wid]}",
                                    broken=True)
            existing = self._entries.get(wid)
            if existing is not None:
                if existing.state.spec.digest() != digest:
                    raise WorkloadError(
                        409, f"workload {wid} already exists with different content")
                return 200, {"workload_id": wid, "replayed": True}
            other = (self._by_request.get((spec.runs_dir_hash, spec.request_id))
                     if spec.request_id else None)
            if other is not None:
                if self._entries[other].state.spec.digest() != digest:
                    raise WorkloadError(
                        409, f"request_id {spec.request_id!r} was already used by workload "
                        f"{other} with different content")
                return 200, {"workload_id": other, "replayed": True}
            ledger = Ledger(self.dir / wid)
            if not ledger.bundle_path.exists():
                raise WorkloadError(412, "upload the code bundle first")
            ev = Event(seq=1, at=self._now(), kind="created")
            state = WorkloadState(spec=spec)
            try:
                self._write_token_file(wid)
            except OSError as e:
                raise WorkloadError(503, f"the workload's {TOKEN_FILE} could not be written: "
                                         f"{e.strerror or e}") from e
            try:
                ledger.write_spec(spec)
                written = ledger.append(ev)
                model.apply(state, ev)
            except FileExistsError as e:
                raise WorkloadError(409, f"workload {wid} already exists") from e
            except (OSError, LedgerError) as e:
                for p in (ledger.spec_path, ledger.events_path):
                    with contextlib.suppress(OSError):
                        p.unlink()
                why = e.strerror if isinstance(e, OSError) and e.strerror else e
                raise WorkloadError(
                    503, f"the workload's ledger could not be written: {why}") from e
            self._entries[wid] = _Entry(ledger, state, events_since=1, bytes_since=written)
            if spec.request_id:
                self._by_request.setdefault((spec.runs_dir_hash, spec.request_id), wid)
        return 201, {"workload_id": wid, "replayed": False}

    # -- append / seal ---------------------------------------------------------------------

    def append(self, wid: str, req: AppendRequest, *,
               client_digest: str | None) -> tuple[int, Receipt]:
        digest = req.digest()
        if client_digest is not None and client_digest != digest:
            raise WorkloadError(
                400, f"the request's digest is {digest[:12]} but the client sent "
                f"{client_digest[:12]}: the body changed in transit")
        entry = self._entry(wid)
        with entry.lock:
            known = entry.state.requests.get(req.request_id)
            if known is not None:
                if known.digest == digest:
                    return 200, self._stored_receipt(entry, req.request_id, known)
                raise WorkloadError(
                    409, f"request_id {req.request_id!r} was already used with different "
                    f"content (first {known.digest[:12]}, now {digest[:12]})")
            seq = entry.state.last_seq + 1
            at = self._now()
            try:
                plan = model.plan_append(entry.state, req, seq=seq, at=at)
            except AppendRefused as e:
                raise WorkloadError(e.status, e.message) from e
            self._commit(wid, entry, Event(seq=seq, at=at, kind="appended",
                                           data=model.appended_data(plan)))
            if plan.receipt.items_added:  # P2-R22: a probe now, not a cleared block
                with self._workers_lock:
                    self._appends[wid] = self._appends.get(wid, 0) + 1
            return 201, plan.receipt

    @staticmethod
    def _stored_receipt(entry: _Entry, rid: str, ref: model.RequestRef) -> Receipt:
        """The receipt of an accepted request, read back from its ``appended`` event (the state
        keeps only where it is). One that cannot be read is a 503 naming why -- never a receipt
        made up from what the state still knows. Caller holds the workload's lock."""
        def unreadable(why: str) -> WorkloadError:
            return WorkloadError(503, f"the receipt of request_id {rid!r} (ledger event "
                                      f"{ref.seq}) cannot be read: {why}")

        try:
            ev = entry.ledger.read_event(ref.seq)
        except LedgerError as e:
            raise unreadable(str(e)) from e
        if ev is None or ev.kind != "appended":
            raise unreadable("the ledger has no such appended event")
        try:
            receipt = Receipt.model_validate(ev.data["receipt"])
        except Exception as e:  # noqa: BLE001 -- a malformed event is no receipt
            raise unreadable(f"{type(e).__name__}: {e}") from e
        if receipt.request_id != rid or receipt.digest != ref.digest:
            raise unreadable("the event is another request's")
        return receipt.model_copy(update={"replayed": True})

    def seal(self, wid: str) -> tuple[int, dict[str, Any]]:
        entry = self._entry(wid)
        with entry.lock:
            st = entry.state
            if st.phase is model.WorkloadPhase.cancelled:
                raise WorkloadError(409, f"workload {wid} is cancelled")
            already = st.phase is model.WorkloadPhase.sealed
            if not already:
                self._commit(wid, entry, Event(seq=st.last_seq + 1, at=self._now(),
                                               kind="sealed"))
            return 200, {"workload_id": wid, "phase": model.effective_phase(st),
                         "already_sealed": already}

    # -- reads -----------------------------------------------------------------------------

    def status(self, wid: str) -> dict[str, Any]:
        entry = self._entry(wid)
        workers = self.workers_reader(wid) if self.workers_reader is not None else None
        with entry.lock:
            return model.status_view(entry.state, workers=workers)

    @staticmethod
    def _page_args(limit: int, cursor: str | None) -> int:
        """Check a page's ``limit`` and ``cursor``; the cursor's position (0: the start)."""
        if not 1 <= limit <= ITEMS_PAGE_MAX:
            raise WorkloadError(400, f"limit must be between 1 and {ITEMS_PAGE_MAX}")
        if cursor is None:
            return 0
        if not (cursor.isascii() and cursor.isdecimal()):
            raise WorkloadError(400, f"cursor {cursor!r} is not a valid cursor")
        return int(cursor)

    def manifest(self, wid: str, *, limit: int = ITEMS_PAGE_DEFAULT,
                 cursor: str | None = None) -> dict[str, Any]:
        """The manifest's header and one page of its items, in acceptance order; ``next_cursor``
        continues it (``None``: that was the last page). Never the whole set at once: at 1e5
        items that was 27 MiB of JSON through the tunnel from a 512 MiB pod (I-4)."""
        start = self._page_args(limit, cursor)
        entry = self._entry(wid)
        with entry.lock:
            st = entry.state
            page = list(itertools.islice(st.items.values(), start, start + limit))
            end = start + len(page)
            return model.manifest_view(st, page) | {
                "next_cursor": str(end) if page and end < len(st.items) else None}

    def items(self, wid: str, *, states: set[ItemState] | None = None,
              group: str | None = None, limit: int = ITEMS_PAGE_DEFAULT,
              cursor: str | None = None) -> dict[str, Any]:
        start = self._page_args(limit, cursor)
        entry = self._entry(wid)
        with entry.lock:
            st = entry.state
            matching = [(pos, it) for pos, it in enumerate(st.items.values(), start=1)
                        if (states is None or it.state in states)
                        and (group is None or it.group == group)]
            page = [(pos, it) for pos, it in matching if pos > start][:limit]
            more = bool(page) and page[-1][1] is not matching[-1][1]
            return {"items": [model.item_view(st, it) for _, it in page],
                    "next_cursor": str(page[-1][0]) if more else None,
                    "total": len(matching)}

    def result_file(self, wid: str, rel: str) -> Path:
        """The file ``GET /v1/workloads/<wid>/files/<rel>`` serves. ``rel`` is relative to the
        workload's directory, ``items/<item dir>/attempts/<n>/committed/<name>``, and is served
        only from the item's ACCEPTED attempt -- ``<n>`` is its ``accepted_attempt``, never an
        attempt whose outcome merely says so (P2-R11) -- and only as a regular file whose
        resolved path stays inside that ``committed/`` (no ``..``, no absolute path, no link out
        of it, and no link from the workload's folder down to ``committed/`` itself). Anything
        else is the same 404, which never says which rule refused it. The caller streams the
        file; nothing is read here."""
        parts = rel.split("/")
        if ("\x00" in rel or len(parts) < 6 or any(p in ("", ".", "..") for p in parts)
                or parts[0] != "items" or parts[2] != "attempts"
                or parts[4] != results.COMMITTED):
            raise WorkloadError(404, NO_SUCH_FILE)
        entry = self._entry(wid)
        with entry.lock:
            st = entry.state
            if entry.item_dirs_upto < len(st.items):
                for key in itertools.islice(st.items, entry.item_dirs_upto, None):
                    entry.item_dirs[results.item_dir_name(key)] = key
                entry.item_dirs_upto = len(st.items)
            found = entry.item_dirs.get(parts[1])
            item = st.items.get(found) if found is not None else None
            n = item.accepted_attempt if item is not None else None
        if found is None or n is None or parts[3] != str(n):
            raise WorkloadError(404, NO_SUCH_FILE)
        wdir = self.dir / wid
        committed = results.attempt_dir(wdir, found, n) / results.COMMITTED
        try:
            # Resolved, ``committed/`` must be exactly where it is named: a link anywhere from
            # the workload's folder down (``items/``, the item, the attempt, ``committed/``)
            # could serve another attempt's files under the accepted one's URL.
            base = committed.resolve(strict=True)
            exact = base == results.attempt_dir(wdir.resolve(), found, n) / results.COMMITTED
            target = committed.joinpath(*parts[5:]).resolve(strict=True)
            regular = stat.S_ISREG(os.stat(target).st_mode)
        except OSError:
            raise WorkloadError(404, NO_SUCH_FILE) from None
        if not exact or not regular or not target.is_relative_to(base):
            raise WorkloadError(404, NO_SUCH_FILE)
        return target

    def list_workloads(self) -> list[dict[str, Any]]:
        with self._reg:
            entries = dict(self._entries)
            broken = dict(self.broken)
        out: dict[str, dict[str, Any]] = {}
        for wid, entry in entries.items():
            with entry.lock:
                st = entry.state
                out[wid] = {"workload_id": wid, "name": st.spec.name,
                            "phase": model.effective_phase(st),
                            "progress": model.progress(st), "items": model.counts(st)}
        for wid, reason in broken.items():
            out[wid] = {"workload_id": wid, "broken": reason}
        return [out[w] for w in sorted(out)]

    # -- worker credentials ----------------------------------------------------------------

    def _worker_secret(self) -> bytes:
        """The controller's worker secret (``workloads/.worker-secret``, 0o600: only the
        controller reads it), created once. Controllers or threads racing to create it agree:
        the file is linked into place exclusively and a loser reads the winner's."""
        with self._secret_lock:
            if self._secret is None:
                path = self.dir / SECRET_FILE
                try:
                    try:
                        raw = path.read_bytes()
                    except FileNotFoundError:
                        self.dir.mkdir(parents=True, exist_ok=True)
                        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=f"{SECRET_FILE}.",
                                                   suffix=".tmp")  # mode 0o600
                        try:
                            with os.fdopen(fd, "w", encoding="ascii") as f:
                                f.write(secrets.token_hex(32))
                                f.flush()
                                os.fsync(f.fileno())
                            with contextlib.suppress(FileExistsError):
                                os.link(tmp, path)
                        finally:
                            with contextlib.suppress(OSError):
                                os.unlink(tmp)
                        _fsync_dir(self.dir)
                        raw = path.read_bytes()
                except OSError as e:
                    raise WorkloadError(503, "the worker secret cannot be read or created: "
                                             f"{e.strerror or type(e).__name__}") from None
                secret = raw.strip()
                if len(secret) < 32:
                    raise WorkloadError(503, f"the worker secret ({SECRET_FILE}) is too short")
                self._secret = secret
            return self._secret

    def worker_token(self, wid: str) -> str:
        """The credential of ``wid``'s worker routes: HMAC-SHA256 of the workload id under the
        worker secret. It authorises those routes for that workload only, and never appears in
        a log line, an error, an event or a spec (FR-J1)."""
        try:
            model.check_workload_id(wid)
        except ValueError as e:
            raise WorkloadError(400, str(e)) from e
        return hmac.new(self._worker_secret(), wid.encode(), hashlib.sha256).hexdigest()

    def _write_token_file(self, wid: str) -> None:
        """``workloads/<wid>/worker.token``, unless it already holds the token. 0o644: a job pod
        may run as another UID than the controller, and only this namespace's pods mount the
        volume -- the boundary a namespace Secret would have. Atomic: whole or absent."""
        token = self.worker_token(wid)
        wdir = self.dir / wid
        path = wdir / TOKEN_FILE
        with contextlib.suppress(OSError, ValueError):
            if path.read_text(encoding="ascii") == token:
                return
        wdir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=wdir, prefix=f".{TOKEN_FILE}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(token)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        _fsync_dir(wdir)

    def register_worker(self, wid: str, job_id: str) -> None:
        """``job_id`` is a live worker job of ``wid`` (its lease ``worker_id``). In memory: the
        controller registers each worker it starts and, on its own start, every live one."""
        with self._workers_lock:
            self._workers.setdefault(wid, set()).add(job_id)

    def forget_worker(self, wid: str, job_id: str) -> None:
        """``job_id`` ended: its calls are refused from now on. Whether it claimed is kept."""
        with self._workers_lock:
            live = self._workers.get(wid)
            if live is not None:
                live.discard(job_id)
                if not live:
                    del self._workers[wid]

    def drop_worker(self, wid: str, job_id: str) -> None:
        """``job_id`` is gone: forget it, and that it claimed."""
        self.forget_worker(wid, job_id)
        with self._workers_lock:
            claimed = self._ever_claimed.get(wid)
            if claimed is not None:
                claimed.discard(job_id)
                if not claimed:
                    del self._ever_claimed[wid]

    def worker_claimed(self, wid: str, job_id: str) -> bool:
        """Whether ``job_id`` was ever granted an item of ``wid`` (in this process, or before a
        restart by a worker live at :meth:`begin_serving`)."""
        with self._workers_lock:
            return job_id in self._ever_claimed.get(wid, ())

    def generation(self, wid: str) -> int:
        """Moved by ``resume`` and a ``retry`` that requeues -- each may let workers run that
        could not: the controller's block clears when it moves. Never blocks on a workload's
        lock."""
        with self._workers_lock:
            return self._generation.get(wid, 0)

    def _queue_checkpoints(self, wid: str, keys: list[str]) -> None:
        with self._checkpoints_lock:
            for key in keys:
                self._checkpoints_due[(wid, key)] = None

    def clean_checkpoints(self, *, until: float,
                          clock: Callable[[], float] = time.monotonic) -> list[str]:
        """Remove accepted items' checkpoints (I2; the spec: "deleted once its result is
        accepted"): each item's :data:`CHECKPOINT_DIRS`, oldest accepted first, until ``clock()``
        reaches ``until`` -- the rest is carried to the next call. Never under a workload's lock
        (a claim must not wait behind a slow volume): an accepted item is final, and once its
        fence is clear no worker of it can still write there. Best effort: a removal that fails
        is said in the returned errors and retried next call; it never stops the others."""
        with self._checkpoints_lock:
            todo = list(self._checkpoints_due)
        errors: list[str] = []
        for wid, key in todo:
            if clock() >= until:
                break
            idir = self.dir / wid / "items" / results.item_dir_name(key)
            try:
                done = all(remove_tree(idir / name, until=until, clock=clock)
                           for name in CHECKPOINT_DIRS)
            except Exception as e:  # noqa: BLE001 -- best effort: said, retried next call
                errors.append(f"workload {wid}: {key}: removing its checkpoint (its result is "
                              f"accepted) failed, retried next tick: {type(e).__name__}: {e}")
                continue
            if not done:
                break  # the budget ran out inside it: the rest next call
            with self._checkpoints_lock:
                self._checkpoints_due.pop((wid, key), None)
        return errors

    def appends(self, wid: str) -> int:
        """Moved by every ``append`` that adds items. It does not clear the controller's block
        (P2-R22: new items are no fix for workers that can never start, and a stream of them
        must not buy a worker per slot each time); it makes the next probe due at once. Never
        blocks on a workload's lock."""
        with self._workers_lock:
            return self._appends.get(wid, 0)

    def _bump_generation(self, wid: str) -> None:
        with self._workers_lock:
            self._generation[wid] = self._generation.get(wid, 0) + 1

    def check_worker_token(self, wid: str, token: str) -> None:
        """403 unless ``token`` is ``wid``'s worker token: what a worker route checks before it
        reads a body. The message names neither the token nor the caller's text."""
        given = token.encode("utf-8", "replace")
        if not hmac.compare_digest(given, self.worker_token(wid).encode()):
            raise WorkloadError(403, f"not a worker token of workload {wid}")

    def check_worker(self, wid: str, token: str, worker_id: str) -> None:
        """403 unless ``token`` is ``wid``'s worker token and ``worker_id`` a live worker of
        ``wid``. Neither message names the token or the caller's text."""
        self.check_worker_token(wid, token)
        with self._workers_lock:
            live = worker_id in self._workers.get(wid, ())
        if not live:
            raise WorkloadError(403, f"not a live worker of workload {wid}")

    def _reason(self, wid: str, text: str) -> str:
        """Caller text bound for the ledger: cut to a few REASON_MAX first (masking costs time
        with the text's length), the workload's own token and anything that looks like a
        secret masked (FR-J1), then cut to REASON_MAX. Never called under a workload lock."""
        text = text[:REASON_MAX * 4]
        with contextlib.suppress(WorkloadError):
            text = text.replace(self.worker_token(wid), MASK)
        return mask_text(text)[:REASON_MAX]

    # -- the worker operations -------------------------------------------------------------

    def claim(self, wid: str, worker_id: str, *,
              wait_s: float = CLAIM_WAIT_MAX_S) -> dict[str, Any]:
        """Zero or one item for ``worker_id``. While nothing is claimable it long-polls up to
        ``wait_s`` (at most CLAIM_WAIT_MAX_S) on the workload's condition, which releases the
        lock while it waits. ``stop`` ends the worker: the workload is paused, cancelled or
        finished, or this worker's lease expired (P2-R10: it is being cancelled). At the worker
        limit the answer is no item with ``reason: worker_limit``, never a refusal (P2-R2). A
        worker that claims while it holds an item gets that item again: its last reply was
        lost, and a second lease would strand the first."""
        wait = min(max(wait_s, 0.0), CLAIM_WAIT_MAX_S) if math.isfinite(wait_s) else 0.0
        entry = self._hot_entry(wid)
        deadline = time.monotonic() + wait
        with entry.cond:
            while True:
                self._check_loaded(wid)
                got, reason = self._try_claim(wid, entry, worker_id)
                if got is not None:
                    return got
                left = deadline - time.monotonic()
                if left <= 0:
                    return {"item": None, "stop": False, "reason": reason}
                entry.cond.wait(left)

    def _try_claim(self, wid: str, entry: _Entry,
                   worker_id: str) -> tuple[dict[str, Any] | None, str]:
        """A reply, or ``None`` and why there is none yet. Caller holds the lock."""
        st = entry.state
        in_flight = 0
        for lease, key in entry.leases.items():
            it = st.items.get(key)
            att = _open_attempt(it) if it is not None and it.lease_id == lease else None
            if it is None or att is None or att.outcome == "completion_claimed":
                continue  # not open (a stale index entry), or only its verification is left
            if att.worker_id == worker_id:
                entry.seen[lease] = self._now()
                return self._claimed(wid, st, it, att), ""
            in_flight += 1
        stop = self._stop_reason(st, worker_id)
        if stop is not None:
            return {"item": None, "stop": True, "reason": stop}, stop
        window_open, left_s, min_slice_s = self.window()
        if not window_open:
            return None, "window_closed"
        free = self.free_bytes()
        if free is not None and free < STORAGE_MARGIN_BYTES:
            return None, "storage_full"  # M4: what keeps a job from starting keeps items too
        if in_flight >= st.spec.max_workers:
            return None, "worker_limit"
        it = model.claimable(st, window_left_s=left_s, min_slice_s=min_slice_s)
        if it is None:
            return None, "nothing_claimable"
        return self._grant(wid, entry, it, worker_id), ""

    @staticmethod
    def _stop_reason(st: WorkloadState, worker_id: str) -> str | None:
        if any(it.fence_worker == worker_id for it in st.items.values()):
            return "lease_lost"
        if st.phase is WorkloadPhase.cancelled:
            return "cancelled"
        if st.paused:
            return "paused"
        if model.effective_phase(st) == "finished":
            return "finished"
        return None

    def _grant(self, wid: str, entry: _Entry, it: Item, worker_id: str) -> dict[str, Any]:
        """Lease ``it`` to ``worker_id``: its attempt's ``staging/`` and its group folder exist
        before the ``claimed`` event does, so a worker never gets a lease it cannot write."""
        wdir = self.dir / wid
        n = it.attempts + 1
        try:
            (results.attempt_dir(wdir, it.key, n) / results.STAGING).mkdir(
                parents=True, exist_ok=True)
            (wdir / "groups" / results.group_dir_name(it.group)).mkdir(
                parents=True, exist_ok=True)
        except OSError as e:
            raise WorkloadError(
                503, f"the item's directories could not be created: {e.strerror or e}") from e
        lease, at = secrets.token_hex(8), self._now()
        self._commit(wid, entry, Event(
            seq=entry.state.last_seq + 1, at=at, kind="claimed",
            data={"key": it.key, "lease_id": lease, "worker_id": worker_id,
                  "from_checkpoint": it.has_checkpoint}))
        entry.seen[lease] = at
        with self._workers_lock:  # a leaf lock under the workload's
            self._ever_claimed.setdefault(wid, set()).add(worker_id)
        return self._claimed(wid, entry.state, it, it.history[-1])

    @staticmethod
    def _claimed(wid: str, st: WorkloadState, it: Item, att: Attempt) -> dict[str, Any]:
        """The claim reply. Paths are relative to the volume's root (a pod mounts it at
        ``LAB_DATA``)."""
        rel = Path("workloads") / wid
        idir = rel / "items" / results.item_dir_name(it.key)
        return {"item": {
            "key": it.key, "group": it.group, "param_id": it.param_id,
            "params": dict(st.params.get(it.param_id, {})), "attempt": att.n,
            "lease_id": att.lease_id, "lease_ttl_s": LEASE_TTL_S, "heartbeat_s": HEARTBEAT_S,
            "group_dir": (rel / "groups" / results.group_dir_name(it.group)).as_posix(),
            "checkpoint_dir": (idir / "checkpoint").as_posix(),
            "has_checkpoint": it.has_checkpoint,
            "attempt_dir": results.attempt_dir(rel, it.key, att.n).as_posix(),
        }, "stop": False, "reason": None}

    def _lease(self, entry: _Entry, worker_id: str, lease_id: str) -> tuple[Item, Attempt]:
        """The item whose open lease is ``lease_id``, held by ``worker_id``; else 409. Checked
        before anything is written. Caller holds the lock."""
        key = entry.leases.get(lease_id)
        it = entry.state.items.get(key) if key is not None else None
        att = _open_attempt(it) if it is not None and it.lease_id == lease_id else None
        if it is None or att is None or att.worker_id != worker_id:
            raise WorkloadError(409, LEASE_MISMATCH)
        return it, att

    @staticmethod
    def _past(st: WorkloadState, worker_id: str, lease_id: str) -> tuple[Item, Attempt] | None:
        """``worker_id``'s attempt under ``lease_id``, open or not (a resent or late call). A
        scan of every attempt: only the rare paths take it."""
        for it in st.items.values():
            for att in it.history:
                if att.lease_id == lease_id:
                    return (it, att) if att.worker_id == worker_id else None
        return None

    def _open_or_replay(self, entry: _Entry, worker_id: str, lease_id: str,
                        outcome: str) -> tuple[Item, bool]:
        """The open lease's item, or -- for a call resent after its reply was lost -- the item
        whose attempt this caller already ended with ``outcome`` (``True``: nothing to write).
        Never a lease whose completion was claimed: its result is being verified, and ending
        the attempt now would drop a completed result."""
        try:
            it, att = self._lease(entry, worker_id, lease_id)
        except WorkloadError:
            past = self._past(entry.state, worker_id, lease_id)
            if past is None or past[1].outcome != outcome:
                raise
            return past[0], True
        if att.outcome == "completion_claimed":
            raise WorkloadError(409, "complete was already sent for this lease: its result is "
                                     "being verified")
        return it, False

    def heartbeat(self, wid: str, worker_id: str, lease_id: str) -> dict[str, Any]:
        """Keeps the lease -- in memory only, never the ledger -- and says whether to go on:
        ``stop`` once the workload is paused or cancelled, or once the lease's result was
        handed in (P2-R24: its work is done, and P2-R13 no longer counts it toward the cap;
        the verification, not a heartbeat, keeps it from here)."""
        entry = self._hot_entry(wid)
        with entry.lock:
            self._check_loaded(wid)
            _, att = self._lease(entry, worker_id, lease_id)
            if att.outcome == "completion_claimed":
                return {"action": "stop", "lease_ttl_s": LEASE_TTL_S}
            entry.seen[lease_id] = self._now()
            st = entry.state
            stop = st.paused or st.phase is WorkloadPhase.cancelled
            return {"action": "stop" if stop else "continue", "lease_ttl_s": LEASE_TTL_S}

    def checkpoint(self, wid: str, worker_id: str, lease_id: str) -> dict[str, Any]:
        """The worker committed the item's checkpoint (the SDK renames it into place first). A
        409 once the lease's result was handed in (P2-R24): nothing is left to resume."""
        entry = self._hot_entry(wid)
        with entry.lock:
            self._check_loaded(wid)
            it, att = self._lease(entry, worker_id, lease_id)
            if att.outcome == "completion_claimed":
                raise WorkloadError(409, HANDED_IN)
            at = self._now()
            self._commit(wid, entry, Event(seq=entry.state.last_seq + 1, at=at,
                                           kind="checkpointed",
                                           data={"key": it.key, "lease_id": lease_id}))
            entry.seen[lease_id] = at
            return {"has_checkpoint": True}

    def release(self, wid: str, worker_id: str, lease_id: str, *, checkpointed: bool,
                reason: str | None = None) -> dict[str, Any]:
        """The item goes back to the queue without using an attempt (a window close, a pause).
        Released at a window close twice without ever a checkpoint, it fails (the model's
        NO_CHECKPOINT_REASON); a release while the workload is paused or cancelled is not a
        window close and does not count (P2-R15)."""
        why = self._reason(wid, reason) if reason else None  # masked outside the lock
        entry = self._hot_entry(wid)
        with entry.lock:
            self._check_loaded(wid)
            it, replayed = self._open_or_replay(entry, worker_id, lease_id, "released")
            if not replayed:
                st = entry.state
                # "with a checkpoint" only if one was committed: else the release would dodge
                # the no-checkpoint-after-2-windows rule
                data: dict[str, Any] = {
                    "key": it.key, "lease_id": lease_id,
                    "checkpointed": checkpointed and it.has_checkpoint,
                    "window_close": not (st.paused or st.phase is WorkloadPhase.cancelled)}
                if why is not None:
                    data["reason"] = why
                self._commit(wid, entry, Event(seq=st.last_seq + 1, at=self._now(),
                                               kind="released", data=data))
            return {"state": it.state.value, "replayed": replayed}

    def fail(self, wid: str, worker_id: str, lease_id: str, reason: str) -> dict[str, Any]:
        """The attempt failed: the item is requeued, or failed at its attempt limit."""
        why = self._reason(wid, reason)  # masked outside the lock
        entry = self._hot_entry(wid)
        with entry.lock:
            self._check_loaded(wid)
            it, replayed = self._open_or_replay(entry, worker_id, lease_id, "failed")
            if not replayed:
                self._commit(wid, entry, Event(
                    seq=entry.state.last_seq + 1, at=self._now(), kind="attempt_failed",
                    data={"key": it.key, "lease_id": lease_id, "reason": why}))
            return {"state": it.state.value, "replayed": replayed}

    @staticmethod
    def _check_files(files: dict[str, Any]) -> tuple[str, int]:
        """A complete's listing -- ``result.json``'s ``files``, ``{name: {"sha256", "bytes"}}``:
        plain relative names, lowercase hex digests, sizes. Returns what the ledger keeps of it
        (P2-R20): the sha256 of the ``result.json`` bytes it renders to (the commit's own
        function) and its file count. The names are never opened."""
        if len(files) > RESULT_FILES_MAX:
            raise WorkloadError(400, f"a result holds at most {RESULT_FILES_MAX} files; this "
                                     f"one lists {len(files)}")
        for name, entry in files.items():
            if (not isinstance(name, str) or not name or "\x00" in name
                    or name == results.RESULT_JSON
                    or any(part in ("", ".", "..") for part in name.split("/"))):
                raise WorkloadError(400, f"result file name {str(name)[:200]!r} is not a plain "
                                         "relative path inside the result")
            if not isinstance(entry, dict) or set(entry) != {"sha256", "bytes"}:
                raise WorkloadError(400, f"the entry of {name[:200]!r} must be exactly "
                                         '{"sha256": ..., "bytes": ...}, as in result.json')
            digest, size = entry["sha256"], entry["bytes"]
            if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                raise WorkloadError(400, f"the sha256 of {name[:200]!r} is not 64 lowercase "
                                         "hex digits")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                raise WorkloadError(400, f"the size of {name[:200]!r} is not a number of "
                                         "bytes")
        return results.result_digest(files), len(files)

    def _verify(self, wid: str, key: str, n: int, digest: str | None, *,
                wait_s: float | None, start: bool = True) -> results.Verdict | None:
        """Attempt ``n`` of ``key`` verified against ``digest`` (``None``: its own
        ``result.json``) -- once per result (I4): kept by ``(wid, key, n, result.json's
        sha256)``. A verification of it already running is waited for up to ``wait_s``
        (``None``: not at all); ``None`` when it is not over by then. Never under a lock.

        P2-R26: a result over VERIFY_INLINE_MAX_BYTES (a stat walk, nothing read) is never
        hashed here: it goes to the background verifier and this answers ``None`` until its
        verdict is in -- at once, without waiting. ``start`` false (the tick is past its
        deadline): nothing is read at all -- only a verdict already known, else ``None``."""
        adir = results.attempt_dir(self.dir / wid, key, n)
        if not start:
            return None if digest is None else self._verdicts.known((wid, key, n, digest))[0]
        named = digest if digest is not None else results.committed_digest(adir)
        if named is None:  # no result.json to name it by yet: nothing hashed, nothing kept
            try:
                return results.verify_committed(adir, None, max_files=RESULT_FILES_MAX,
                                                max_bytes=VERIFY_INLINE_MAX_BYTES)
            except results.OverBytes:  # it became visible just now, and is big: next time
                return None
        vkey = (wid, key, n, named)
        verdict, in_progress = self._verdicts.known(vkey)
        if verdict is not None or (in_progress and wait_s is None):
            return verdict

        def deferred() -> results.Verdict:
            return results.verify_committed(adir, named, max_files=RESULT_FILES_MAX)

        size = results.committed_bytes(adir)
        if size is not None and size > VERIFY_INLINE_MAX_BYTES:
            self._verdicts.submit(vkey, deferred)
            return None
        try:
            return self._verdicts.get(
                vkey, lambda: results.verify_committed(adir, named, max_files=RESULT_FILES_MAX,
                                                       max_bytes=VERIFY_INLINE_MAX_BYTES),
                wait_s=wait_s)
        except results.OverBytes:  # it grew visible past the stat walk above: hashed there
            self._verdicts.submit(vkey, deferred)
            return None

    def complete(self, wid: str, worker_id: str, lease_id: str,
                 files: dict[str, Any]) -> dict[str, Any]:
        """Records ``completion_claimed`` -- the digest of the ``result.json`` that ``files``
        (its listing) renders to, and the file count; never the list (P2-R20) -- then checks
        ``committed/`` against that digest (outside the lock). Verified: ``accepted``. Visible
        but different: the attempt failed. Not visible yet: pending, and the tick re-checks it
        within VERIFY_GRACE_S. Resent after a lost reply: the same answer. Over
        VERIFY_INLINE_MAX_BYTES (a stat walk, nothing read): handed to the background verifier
        and answered pending at once (P2-R26) -- never hashed at length in this (HTTP) thread.
        Being verified by another complete or the tick right now: that check is waited for, up
        to CLAIM_WAIT_MAX_S, then pending -- one result is hashed once (I4).

        A late complete -- its lease expired, its worker kept running -- is the first verified
        result if nothing was accepted and no other attempt holds the item: it is checked the
        same way and accepted for that lost attempt (P2-R11); not visible or not matching, it
        is pending, for the check when its fence clears. If another attempt was accepted
        first, it is recorded as ``superseded``."""
        digest, count = self._check_files(files)
        entry = self._hot_entry(wid)
        with entry.lock:
            self._check_loaded(wid)
            try:
                it, att = self._lease(entry, worker_id, lease_id)
            except WorkloadError:
                late = self._late_complete(wid, entry, worker_id, lease_id)
                if isinstance(late, dict):
                    return late
                key, n = late
                is_late = True
            else:
                if att.outcome == "completion_claimed":
                    if att.result_sha256 != digest:
                        raise WorkloadError(
                            409, "complete was already sent for this lease with other files")
                else:
                    at = self._now()
                    self._commit(wid, entry, Event(
                        seq=entry.state.last_seq + 1, at=at, kind="completion_claimed",
                        data={"key": it.key, "lease_id": lease_id,
                              "result_sha256": digest, "files": count}))
                    entry.completed[lease_id] = at
                key, n = it.key, att.n
                is_late = False
        verdict = self._verify(wid, key, n, digest, wait_s=CLAIM_WAIT_MAX_S)
        if verdict is None:  # too big to hash here, or still being verified elsewhere: pending
            verdict = results.Verdict(False, False, "being verified")
        final = (self._reason(wid, str(verdict.reason))  # masked outside the lock
                 if verdict.visible and not verdict.ok and not is_late else None)
        with entry.lock:
            self._check_loaded(wid)
            if is_late:
                if verdict.ok:
                    self._accept_lost(wid, entry, key, lease_id, verdict, self._now())
                it = entry.state.items[key]
                if it.accepted_attempt == n:
                    return {"accepted": True, "pending": False, "reason": None}
                if it.accepted_attempt is not None:  # another attempt won meanwhile
                    answer = self._late_complete(wid, entry, worker_id, lease_id)
                    if isinstance(answer, dict):
                        return answer
                return {"accepted": False, "pending": True, "reason": None}
            self._settle(wid, entry, key, lease_id, verdict, self._now(), fail_with=final)
            it = entry.state.items[key]
            if it.accepted_attempt == n:
                return {"accepted": True, "pending": False, "reason": None}
            if it.lease_id == lease_id:
                return {"accepted": False, "pending": True, "reason": None}
            ended = next(a for a in it.history if a.n == n)
            return {"accepted": False, "pending": False, "reason": ended.reason}

    def _late_complete(self, wid: str, entry: _Entry, worker_id: str,
                       lease_id: str) -> dict[str, Any] | tuple[str, int]:
        """A complete for a lease that is no longer open: the answer, or -- for a lost attempt
        that may still win (P2-R11) -- its ``(key, n)`` to verify. Caller holds the lock."""
        past = self._past(entry.state, worker_id, lease_id)
        if past is None:
            raise WorkloadError(409, LEASE_MISMATCH)
        it, att = past
        if att.outcome == "accepted":
            return {"accepted": True, "pending": False, "reason": None}
        if att.outcome == "failed":
            return {"accepted": False, "pending": False, "reason": att.reason}
        if it.accepted_attempt is not None and att.outcome in ("lost", "superseded"):
            if att.outcome == "lost":  # kept for diagnosis, never reported as the result
                self._commit(wid, entry, Event(seq=entry.state.last_seq + 1, at=self._now(),
                                               kind="superseded",
                                               data={"key": it.key, "lease_id": lease_id}))
            return {"accepted": False, "pending": False,
                    "reason": f"superseded: attempt {it.accepted_attempt} was accepted first"}
        if att.outcome == "lost" and it.lease_id is None:
            return it.key, att.n
        # Lost, but another attempt holds the item now: its worker was reported gone (the
        # fence cleared, after the check of this attempt) and yet it still calls.
        raise WorkloadError(409, LEASE_MISMATCH)

    def _accept_lost(self, wid: str, entry: _Entry, key: str, lease_id: str,
                     verdict: results.Verdict, at: datetime) -> None:
        """Accept a lost attempt's verified result, if it may still win: the item has no
        accepted attempt and no open lease, and the attempt is still ``lost`` (P2-R11). Its
        fence is left as it is: the worker that wrote it holds the group until it is gone.
        Caller holds the lock."""
        it = entry.state.items.get(key)
        if it is None or it.accepted_attempt is not None or it.lease_id is not None:
            return
        att = next((a for a in it.history if a.lease_id == lease_id), None)
        if att is None or att.outcome != "lost" or not verdict.ok:
            return
        self._commit(wid, entry, Event(seq=entry.state.last_seq + 1, at=at, kind="accepted",
                                       data={"key": key, "lease_id": lease_id,
                                             **_result_data(verdict)}))

    def _settle(self, wid: str, entry: _Entry, key: str, lease_id: str,
                verdict: results.Verdict, at: datetime, *, fail_with: str | None) -> None:
        """Act on a verification of ``lease_id``'s completed result -- unless it was settled
        meanwhile (a complete and a tick may verify one attempt at once: the first one wins).
        Not ok and ``fail_with`` (already masked) unset: still pending. Caller holds the
        lock."""
        it = entry.state.items.get(key)
        att = _open_attempt(it) if it is not None and it.lease_id == lease_id else None
        if att is None or att.outcome != "completion_claimed":
            return
        if verdict.ok:
            self._commit(wid, entry, Event(seq=entry.state.last_seq + 1, at=at, kind="accepted",
                                           data={"key": key, "lease_id": lease_id}))
        elif fail_with is not None:
            self._commit(wid, entry, Event(
                seq=entry.state.last_seq + 1, at=at, kind="attempt_failed",
                data={"key": key, "lease_id": lease_id, "reason": fail_with}))

    # -- operator controls -----------------------------------------------------------------

    def pause(self, wid: str) -> dict[str, Any]:
        """No new claims; heartbeats answer ``stop``. Idempotent."""
        return self._set_paused(wid, True)

    def resume(self, wid: str) -> dict[str, Any]:
        """Undo a pause. Every resume of a workload that is not cancelled also moves the
        generation -- even one that was not paused (``already``) -- so it clears a block at once
        (P2-R19): pausing first to get that would stop the workers still running."""
        return self._set_paused(wid, False)

    def _set_paused(self, wid: str, paused: bool) -> dict[str, Any]:
        entry = self._entry(wid)
        with entry.lock:
            self._check_loaded(wid)
            st = entry.state
            if st.phase is WorkloadPhase.cancelled:
                raise WorkloadError(409, f"workload {wid} is cancelled")
            already = st.paused == paused
            if not already:
                self._commit(wid, entry, Event(seq=st.last_seq + 1, at=self._now(),
                                               kind="paused" if paused else "resumed"))
            if not paused:  # even when already resumed: it clears a block (P2-R19)
                self._bump_generation(wid)
            return {"workload_id": wid, "phase": model.effective_phase(st),
                    "paused": st.paused, "already": already}

    def cancel(self, wid: str) -> dict[str, Any]:
        """Every queued item becomes ``cancelled`` and the workload takes nothing more. Running
        items run on as under a pause; a result they complete is still accepted."""
        entry = self._entry(wid)
        with entry.lock:
            self._check_loaded(wid)
            st = entry.state
            if model.effective_phase(st) == "finished":
                raise WorkloadError(409, f"workload {wid} is finished")
            already = st.phase is WorkloadPhase.cancelled
            if not already:
                self._commit(wid, entry, Event(seq=st.last_seq + 1, at=self._now(),
                                               kind="cancelled"))
            return {"workload_id": wid, "phase": model.effective_phase(st),
                    "paused": st.paused, "already": already}

    def retry(self, wid: str, keys: list[str] | None) -> dict[str, Any]:
        """Failed items back to the queue with a fresh attempt budget (``None``: every failed
        item). A listed item that is unknown, succeeded or cancelled is a 400 naming it; one
        already queued or running needs nothing, so a resent retry is a no-op."""
        entry = self._entry(wid)
        with entry.lock:
            self._check_loaded(wid)
            st = entry.state
            if st.phase is WorkloadPhase.cancelled:
                raise WorkloadError(409, f"workload {wid} is cancelled: nothing more runs")
            if keys is None:
                todo = [k for k, it in st.items.items() if it.state is ItemState.failed]
            else:
                if not keys:
                    raise WorkloadError(400, "keys names no item (null retries every failed "
                                             "item)")
                todo = []
                for k in dict.fromkeys(keys):
                    found = st.items.get(k)
                    if found is None:
                        raise WorkloadError(400, f"no item {k[:200]!r} in workload {wid}")
                    if found.state in (ItemState.succeeded, ItemState.cancelled):
                        raise WorkloadError(400, f"item {k!r} is {found.state.value}: only "
                                                 "failed items are retried")
                    if found.state is ItemState.failed:
                        todo.append(k)
            if todo:
                self._commit(wid, entry, Event(seq=st.last_seq + 1, at=self._now(),
                                               kind="retried", data={"keys": todo}))
                self._bump_generation(wid)
            return {"workload_id": wid, "retried": todo[:RECEIPT_KEYS_MAX],
                    "retried_count": len(todo),
                    "retried_truncated": len(todo) > RECEIPT_KEYS_MAX, "already": not todo}

    # -- the controller's tick -------------------------------------------------------------

    def tick(self, wid: str, now: datetime, workers: list[WorkerView], *,
             verify_until: float | None = None) -> WorkloadDecision:
        """Decide for ``wid`` and apply what is the service's own: clear fences, re-verify
        completed results, fail those still unverified after the grace (or, still being
        verified, after VERIFY_HARD_CAP_S), expire silent leases. The controller acts on the
        rest (``start_workers``, ``cancel_workers``).

        A silent lease is checked against its attempt's directory first: a ``committed/``
        that verifies against its own ``result.json`` is accepted (the worker died between
        commit and ack), and its group stays fenced until that worker job is gone. Before a
        fence is cleared, the gone worker's last lost attempt is checked the same way -- its
        directory is final now -- and accepted if it verifies and nothing else won (P2-R11).
        The volume is read, and reasons masked, outside the lock -- oldest first, each result
        once (I4), and no check begins once :attr:`monotonic` reaches ``verify_until`` (P2-R26:
        the controller passes one deadline for its whole pass; ``None``: VERIFY_BUDGET_S from
        now); past it only verdicts already known are used, and the rest waits for the next
        tick. A result over VERIFY_INLINE_MAX_BYTES is never hashed here: the background
        verifier does, and a later tick acts on its verdict. Each action then re-checks that
        its lease is still the one decided on -- a heartbeat, complete or release in between
        wins."""
        entry = self._entry(wid)
        todo: list[tuple[LeaseView, int, str | None, datetime | None]] = []
        # key, fenced worker, lost n, its lease, when it was lost
        fences: list[tuple[str, str, int, str, datetime]] = []
        with entry.lock:
            self._check_loaded(wid)
            st = entry.state
            views: list[LeaseView] = []
            sums: dict[str, tuple[int, str | None]] = {}
            for lease, key in entry.leases.items():
                it = st.items.get(key)
                att = _open_attempt(it) if it is not None and it.lease_id == lease else None
                if att is None:
                    continue  # a stale index entry: the item's own lease is the truth
                last_seen = max(att.claimed_at, entry.seen.get(lease, att.claimed_at),
                                self.started_at)
                done = (entry.completed.get(lease, self.started_at)
                        if att.outcome == "completion_claimed" else None)
                views.append(LeaseView(key, lease, att.worker_id, last_seen, done))
                sums[lease] = (att.n, att.result_sha256)
            decision = decide_workload(st, now, workers=workers, leases=views,
                                       started_at=self.started_at,
                                       window_open=self.window()[0])
            for key in decision.clear_fences:
                fit = st.items[key]
                fenced = fit.fence_worker
                if fenced is None:
                    continue
                lost = (None if fit.accepted_attempt is not None or fit.lease_id is not None
                        else next((a for a in reversed(fit.history)
                                   if a.worker_id == fenced and a.outcome == "lost"), None))
                if lost is not None:
                    fences.append((key, fenced, lost.n, lost.lease_id,
                                   lost.ended_at or lost.claimed_at))
                else:
                    self._clear_fence(wid, entry, key, fenced, now)
            by_lease = {v.lease_id: v for v in views}
            for lease in decision.verify:
                todo.append((by_lease[lease], sums[lease][0], sums[lease][1], None))
            for lease in decision.expire:
                todo.append((by_lease[lease], sums[lease][0], None, entry.seen.get(lease)))
        checked: list[tuple[LeaseView, results.Verdict, datetime | None, bool]] = []
        lost_checks: list[tuple[str, str, str, results.Verdict]] = []
        # The volume, read outside the lock: oldest first, and no check begins past the
        # deadline (I4, P2-R26) -- what is left waits for the next tick, which decides it again.
        # A result being verified elsewhere (a complete, the background verifier) is left to it
        # (None), as is one cut by the deadline.
        order = sorted([(v.completion_claimed_at or v.last_seen, 0, i)
                        for i, (v, _, _, _) in enumerate(todo)]
                       + [(lost_at, 1, i) for i, (_, _, _, _, lost_at) in enumerate(fences)])
        until = self.monotonic() + VERIFY_BUDGET_S if verify_until is None else verify_until
        for _, kind, i in order:
            start = self.monotonic() < until
            if kind == 0:
                v, n, expected, seen = todo[i]
                # completed: the digest complete named; expiring: whatever result.json says
                verdict = self._verify(wid, v.key, n, expected, wait_s=None, start=start)
                if verdict is not None:
                    checked.append((v, verdict, seen, v.completion_claimed_at is not None))
            else:
                key, fenced, n, lease, _ = fences[i]
                verdict = self._verify(wid, key, n, None, wait_s=None, start=start)
                if verdict is not None:
                    lost_checks.append((key, fenced, lease, verdict))
        unverified = set(decision.fail_unverified)
        whys = {v.lease_id: self._reason(wid, f"result not found or invalid after "
                                              f"{VERIFY_GRACE_S:g}s: {verdict.reason}")
                for v, verdict, _, completed in checked
                if completed and not verdict.ok and v.lease_id in unverified}
        # P2-R26: still no verdict VERIFY_HARD_CAP_S after its complete -- its check is queued
        # or under way, or never got a turn -- fails all the same, with the plain reason
        late = set(decision.verify_overdue) - {v.lease_id for v, _, _, _ in checked}
        overdue = [v for v, _, _, _ in todo if v.lease_id in late]
        capped = (self._reason(wid, f"result not verified within {VERIFY_HARD_CAP_S:g}s: its "
                                    "check never finished") if overdue else None)
        # an expiring attempt's committed result that is there but refused (over the file
        # limit, a changed file): the plain reason goes with its lease_expired
        refused = {v.lease_id: self._reason(wid, f"{model.LOST_REASON}; its committed result "
                                                 f"was refused: {verdict.reason}")
                   for v, verdict, _, completed in checked
                   if not completed and verdict.visible and not verdict.ok}
        with entry.lock:
            self._check_loaded(wid)
            for v, verdict, seen, completed in checked:
                if completed:
                    self._settle(wid, entry, v.key, v.lease_id, verdict, now,
                                 fail_with=whys.get(v.lease_id))
                else:
                    self._expire(wid, entry, v, verdict, seen, now,
                                 refused=refused.get(v.lease_id))
            for v in overdue:
                self._settle(wid, entry, v.key, v.lease_id,
                             results.Verdict(False, False, capped), now, fail_with=capped)
            for key, fenced, lease, verdict in lost_checks:
                self._accept_lost(wid, entry, key, lease, verdict, now)
                self._clear_fence(wid, entry, key, fenced, now)
            entry.cond.notify_all()  # the window may have changed: waiting claims look again
        return decision

    def _clear_fence(self, wid: str, entry: _Entry, key: str, fenced: str,
                     at: datetime) -> None:
        """Clear ``key``'s fence if ``fenced`` still holds it. Caller holds the lock."""
        it = entry.state.items.get(key)
        if it is None or it.fence_worker != fenced:
            return
        self._commit(wid, entry, Event(seq=entry.state.last_seq + 1, at=at, kind="fence_cleared",
                                       data={"key": key, "worker_id": fenced}))

    def _expire(self, wid: str, entry: _Entry, v: LeaseView, verdict: results.Verdict,
                seen: datetime | None, at: datetime, *, refused: str | None = None) -> None:
        """A silent lease: accepted if its attempt committed a result that verifies, else
        expired (the attempt is lost; ``refused``, already masked: why a committed result there
        was not accepted). Either way the group stays fenced until the worker job is gone.
        Nothing, if the lease was settled, completed or heard from since the decision. Caller
        holds the lock."""
        it = entry.state.items.get(v.key)
        att = _open_attempt(it) if it is not None and it.lease_id == v.lease_id else None
        if (att is None or att.outcome == "completion_claimed"
                or entry.seen.get(v.lease_id) != seen):
            return
        if verdict.ok:
            # One event: the accept and the fence its worker holds until it is gone (P2-R12).
            # No fence can be set already: the item had an open lease, so it was not fenced.
            self._commit(wid, entry, Event(seq=entry.state.last_seq + 1, at=at, kind="accepted",
                                           data={"key": v.key, "lease_id": v.lease_id,
                                                 **_result_data(verdict),
                                                 "fence_worker": att.worker_id}))
        else:
            data: dict[str, Any] = {"key": v.key, "lease_id": v.lease_id,
                                    "worker_id": att.worker_id}
            if refused is not None:
                data["reason"] = refused
            self._commit(wid, entry, Event(seq=entry.state.last_seq + 1, at=at,
                                           kind="lease_expired", data=data))
