"""The single writer of every workload's durable record. Pure Python: no kubernetes, no HTTP.

Every mutation is write-then-apply under that workload's lock: the event is fsynced to the
ledger first, then folded into memory. If the write fails the state is unchanged. If the fold
fails after a durable write (a bug) the workload is marked broken and a reload decides: the disk
is the truth. ``Ledger.load`` truncates a torn tail, so it only runs in :meth:`load_all`, before
a workload is registered.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lab.openshift.workload import model
from lab.openshift.workload.ledger import Ledger, LedgerCorrupt, LedgerError
from lab.openshift.workload.model import (
    AppendRefused,
    AppendRequest,
    Event,
    ItemState,
    Receipt,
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


class WorkloadError(Exception):
    """A refusal: ``status`` is the HTTP status. ``broken`` marks the 503 for a workload the
    controller cannot load -- final news, not an outage (a client must not wait it out)."""

    def __init__(self, status: int, message: str, *, broken: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.broken = broken


class _Entry:
    def __init__(self, ledger: Ledger, state: WorkloadState, *, snapshot_bytes: int = 0,
                 events_since: int = 0, bytes_since: int = 0) -> None:
        self.ledger = ledger
        self.state = state
        self.lock = threading.Lock()
        # the snapshot cadence (see SNAPSHOT_EVERY); guarded by ``lock``
        self.snapshot_bytes = snapshot_bytes
        self.events_since = events_since
        self.bytes_since = bytes_since


class WorkloadService:
    def __init__(self, root: Path, *,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.dir = root / "workloads"
        self._now = now
        self._reg = threading.Lock()
        self._entries: dict[str, _Entry] = {}
        # A create's request id, scoped by the project store that sent it (runs_dir_hash):
        # another user's identical --request-id never collides with, or names, yours (M-2).
        self._by_request: dict[tuple[str, str], str] = {}
        self.broken: dict[str, str] = {}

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
                    continue  # an upload in progress, or an orphan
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
        with entry.lock:
            return model.status_view(entry.state)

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
