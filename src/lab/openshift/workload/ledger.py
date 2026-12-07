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
import tempfile
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from lab._util import atomic_write_text
from lab.openshift.workload.model import FORMAT, Event, WorkloadSpec, WorkloadState, apply


class _Scan(NamedTuple):
    events: list[Event]
    last_seq: int  # the last seq in the file (0: none)


class LedgerError(Exception):
    """A workload's record cannot be trusted or read; it must not be served half-loaded."""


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

    def append(self, ev: Event) -> None:
        """Write one whole line and fsync it; an exception means it was NOT recorded.

        On any failure after the write began the file is truncated back to where it started, so
        neither a partial line nor a complete-but-unsynced one survives for a retry to duplicate.
        """
        line = (ev.model_dump_json() + "\n").encode()
        created = not self.events_path.exists()
        start: int | None = None
        try:
            fd = os.open(self.events_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                start = os.fstat(fd).st_size
                view = memoryview(line)
                while view:  # os.write may be short, especially on a network volume
                    n = os.write(fd, view)
                    if n <= 0:
                        raise OSError("ledger.jsonl: write made no progress")
                    view = view[n:]
                os.fsync(fd)
            finally:
                os.close(fd)
            if created:
                _fsync_dir(self.wdir)  # the new file's directory entry must survive a crash
        except BaseException:
            with contextlib.suppress(Exception):
                if start is not None:
                    with open(self.events_path, "r+b") as f:
                        f.truncate(start)
                        os.fsync(f.fileno())
                else:
                    self.repair_tail()
            raise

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

    def _scan(self, after_seq: int) -> _Scan:
        """Every terminated line parsed and checked; the events after ``after_seq`` kept."""
        try:
            data = self.events_path.read_bytes()
        except FileNotFoundError:
            return _Scan([], 0)
        except OSError as e:
            raise LedgerError(f"ledger.jsonl is unreadable: {e}") from e
        lines = data.split(b"\n")
        lines.pop()  # what follows the last newline: empty, or an unterminated torn write
        out: list[Event] = []
        last = 0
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
        return _Scan(out, last)

    def write_snapshot(self, state: WorkloadState) -> None:
        atomic_write_text(self.snapshot_path, state.model_dump_json())

    def _snapshot(self, spec: WorkloadSpec) -> WorkloadState | None:
        """The snapshot, when it may stand in for a replay of the ledger up to its ``last_seq``:
        readable, this workload's, and not from a newer lab (I-5). A snapshot is only a cache."""
        try:
            snap = WorkloadState.model_validate_json(self.snapshot_path.read_text("utf-8"))
        except (OSError, ValueError, ValidationError):
            return None
        if snap.format > FORMAT or snap.spec != spec:
            return None
        return snap

    def load(self) -> WorkloadState:
        self.repair_tail()
        spec = self.read_spec()
        snap = self._snapshot(spec)
        state = snap if snap is not None else WorkloadState(spec=spec)
        scan = self._scan(after_seq=state.last_seq)
        if snap is not None and snap.last_seq > scan.last_seq:
            # A snapshot ahead of the ledger is not a cache of it: the ledger is the truth.
            state = WorkloadState(spec=spec)
            scan = self._scan(after_seq=0)
        for ev in scan.events:
            try:
                apply(state, ev)
            except Exception as e:  # noqa: BLE001 -- any fold failure: valid JSON, bad event (I-1)
                raise LedgerError(f"ledger.jsonl event {ev.seq} cannot be replayed: "
                                  f"{type(e).__name__}: {e}") from e
        return state
