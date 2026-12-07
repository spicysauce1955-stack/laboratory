"""One workload's durable record on the controller's shared volume.

Layout under the workload directory: ``workload.json`` (the immutable spec), ``ledger.jsonl``
(append-only events, fsynced per append), ``snapshot.json`` (a cache of the fold; never the source
of truth) and ``code.tar.gz`` (the code bundle). Pure file I/O: no kubernetes.

A controller killed mid-append leaves an *unterminated* last line: that is dropped (and trimmed
by :meth:`Ledger.repair_tail`). A *terminated* line that does not parse is corruption, and the
workload refuses to load rather than silently skipping an event.
"""

from __future__ import annotations

import contextlib
import os
import re
import tempfile
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from lab._util import atomic_write_text
from lab.openshift.workload.model import FORMAT, Event, WorkloadSpec, WorkloadState, apply


class _Scan(NamedTuple):
    events: list[Event]
    last_seq: int  # the last seq in the file (0: none)
    tail_bytes: int  # the size of the lines of ``events``


class Loaded(NamedTuple):
    """What :meth:`Ledger.load` replayed beyond the snapshot it started from (the service's
    snapshot cadence starts from these)."""

    snapshot_bytes: int  # the snapshot's size; 0 when none was used
    tail_events: int
    tail_bytes: int


class LedgerError(Exception):
    """A workload's record cannot be trusted or read; it must not be served half-loaded."""


class LedgerCorrupt(LedgerError):
    """An append failed *and* truncating the file back to where it started failed too: what is
    on disk is unknown (maybe a partial line, maybe a whole unsynced one), so the in-memory state
    can no longer be trusted to match it. Only a reload from the disk decides."""


def _fsync_dir(path: Path) -> None:
    with contextlib.suppress(OSError):  # some filesystems refuse a directory fsync
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class Ledger:
    def __init__(self, wdir: Path) -> None:
        self.wdir = wdir
        self.spec_path = wdir / "workload.json"
        self.events_path = wdir / "ledger.jsonl"
        self.snapshot_path = wdir / "snapshot.json"
        self.bundle_path = wdir / "code.tar.gz"
        self.loaded = Loaded(0, 0, 0)

    def write_spec(self, spec: WorkloadSpec) -> None:
        """Exclusive create: a reader sees no spec or a whole one, never a torn one."""
        self.wdir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.wdir, prefix=".workload.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(spec.model_dump_json())
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o644)
            os.link(tmp, self.spec_path)  # FileExistsError if present
            # create the (empty) event log now, so its directory entry is durable with the spec
            os.close(os.open(self.events_path, os.O_WRONLY | os.O_CREAT, 0o644))
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)
        _fsync_dir(self.wdir)

    def read_spec(self) -> WorkloadSpec:
        try:
            raw = self.spec_path.read_text(encoding="utf-8")
            spec = WorkloadSpec.model_validate_json(raw)
        except (OSError, ValueError, ValidationError) as e:
            raise LedgerError(f"workload.json is unreadable: {e}") from e
        if spec.format > FORMAT:
            raise LedgerError(f"written by a newer lab (format {spec.format})")
        return spec

    def append(self, ev: Event) -> int:
        """Write one whole line and fsync it; returns its size in bytes. An exception means it
        was NOT recorded.

        On any failure after the write began the file is truncated back to where it started, so
        neither a partial line nor a complete-but-unsynced one survives for a retry to duplicate.
        If that truncation fails too, :class:`LedgerCorrupt` (never the bare write error): the
        file's tail is unknown and the caller must stop trusting its in-memory fold.
        """
        line = (ev.model_dump_json() + "\n").encode()
        created = not self.events_path.exists()
        fd = os.open(self.events_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            start = os.fstat(fd).st_size  # a failure before here wrote nothing
            try:
                view = memoryview(line)
                while view:  # os.write may be short, especially on a network volume
                    n = os.write(fd, view)
                    if n <= 0:
                        raise OSError("ledger.jsonl: write made no progress")
                    view = view[n:]
                os.fsync(fd)
            except BaseException as failed:
                try:
                    os.ftruncate(fd, start)
                    os.fsync(fd)
                except Exception as rollback:  # noqa: BLE001 -- reported, never swallowed (M-3)
                    raise LedgerCorrupt(
                        f"ledger.jsonl: a failed append ({failed}) could not be rolled back to "
                        f"byte {start} ({rollback}); the file's tail is unknown") from failed
                raise
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)
        if created:
            _fsync_dir(self.wdir)  # the new file's directory entry must survive a crash
        return len(line)

    def repair_tail(self) -> bool:
        """Truncate an unterminated last line (a write the controller died in)."""
        try:
            with open(self.events_path, "r+b") as f:
                data = f.read()
                if not data or data.endswith(b"\n"):
                    return False
                f.truncate(data.rfind(b"\n") + 1)
                f.flush()
                os.fsync(f.fileno())
                return True
        except FileNotFoundError:
            return False

    def read_events(self, after_seq: int = 0) -> list[Event]:
        return self._scan(after_seq).events

    def read_event(self, seq: int) -> Event | None:
        """Event ``seq`` (``None``: the ledger has none). A linear scan -- it serves a replayed
        request's receipt, which is rare -- that parses only the lines that could be it."""
        needle = re.compile(rb'"seq"\s*:\s*' + str(int(seq)).encode() + rb"\s*[,}]")
        try:
            with open(self.events_path, "rb") as f:
                for n, line in enumerate(f, start=1):
                    if not line.endswith(b"\n"):
                        return None  # an unterminated torn write is no event
                    if needle.search(line) is None:
                        continue
                    try:
                        ev = Event.model_validate_json(line)
                    except Exception as e:  # noqa: BLE001
                        raise LedgerError(f"ledger.jsonl line {n} is unreadable") from e
                    if ev.seq == seq:
                        return ev
        except FileNotFoundError:
            return None
        except OSError as e:
            raise LedgerError(f"ledger.jsonl is unreadable: {e}") from e
        return None

    def _scan(self, after_seq: int) -> _Scan:
        """Every terminated line parsed and checked; the events after ``after_seq`` kept."""
        try:
            data = self.events_path.read_bytes()
        except FileNotFoundError:
            return _Scan([], 0, 0)
        except OSError as e:
            raise LedgerError(f"ledger.jsonl is unreadable: {e}") from e
        lines = data.split(b"\n")
        lines.pop()  # what follows the last newline: empty, or an unterminated torn write
        out: list[Event] = []
        last = tail = 0
        for n, line in enumerate(lines, start=1):
            try:
                ev = Event.model_validate_json(line)
            except Exception as e:  # noqa: BLE001 -- never escape raw: the controller must start
                raise LedgerError(f"ledger.jsonl line {n} is unreadable") from e
            if ev.format > FORMAT:
                raise LedgerError(f"written by a newer lab (format {ev.format})")
            last = ev.seq
            if ev.seq > after_seq:
                out.append(ev)
                tail += len(line) + 1
        return _Scan(out, last, tail)

    def write_snapshot(self, state: WorkloadState) -> int:
        """Replace the snapshot (atomically); returns its size in bytes."""
        data = state.model_dump_json()
        atomic_write_text(self.snapshot_path, data)
        return len(data.encode())

    def _snapshot(self, spec: WorkloadSpec) -> tuple[WorkloadState, int] | None:
        """The snapshot and its size, when it may stand in for a replay of the ledger up to its
        ``last_seq``: readable, this workload's, and not from a newer lab (I-5). A snapshot is
        only a cache."""
        try:
            raw = self.snapshot_path.read_bytes()
            snap = WorkloadState.model_validate_json(raw)
        except (OSError, ValueError, ValidationError):
            return None
        if snap.format > FORMAT or snap.spec != spec:
            return None
        return snap, len(raw)

    def load(self) -> WorkloadState:
        """The workload's state: the snapshot (when usable) plus the ledger after it. What was
        replayed beyond the snapshot is left in :attr:`loaded`."""
        self.repair_tail()
        spec = self.read_spec()
        found = self._snapshot(spec)
        state, snap_bytes = found if found is not None else (WorkloadState(spec=spec), 0)
        scan = self._scan(after_seq=state.last_seq)
        if found is not None and state.last_seq > scan.last_seq:
            # A snapshot ahead of the ledger is not a cache of it: the ledger is the truth.
            state, snap_bytes = WorkloadState(spec=spec), 0
            scan = self._scan(after_seq=0)
        for ev in scan.events:
            try:
                apply(state, ev)
            except Exception as e:  # noqa: BLE001 -- any fold failure: valid JSON, bad event (I-1)
                raise LedgerError(f"ledger.jsonl event {ev.seq} cannot be replayed: "
                                  f"{type(e).__name__}: {e}") from e
        self.loaded = Loaded(snap_bytes, len(scan.events), scan.tail_bytes)
        return state
