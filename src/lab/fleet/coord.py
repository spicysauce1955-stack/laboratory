"""R2 coordination store for a fleet run: everything lives under ``fleet/<run_id>/``.

Machines get only pre-signed URLs (no long-lived credentials leave the laptop).

``fleet/_watcher/`` is the fleet watcher's own (:mod:`lab.fleet.watch`), **not a run**: no run id
has that shape (they are job ids), and anything that lists ``fleet/`` prefixes must skip it."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from lab import __version__, events
from lab.fleet.model import Assignment, Decision, FleetState, MachineStatus, ResultRecord
from lab.storage import CondRead, ObjectTooLarge, R2Store

#: The most a host-written status or result record is read: a worker's are a few KiB, and a
#: rented box is not trusted to keep them small (final review).
HOST_JSON_MAX_BYTES = 1 << 20

#: The most a task's live outbox is read: it is written by a rented box, so never trusted small.
LIVE_OUTBOX_MAX_BYTES = 6 << 20

#: The fleet watcher's heartbeat: when it last finished a pass, its lab version, its id and what
#: it covers (bucket, providers, Salad org and project). Not a run (see the module docstring).
WATCHER_HEARTBEAT_KEY = "fleet/_watcher/heartbeat.json"


def _what_failed(e: ValueError) -> str:
    """Which fields failed to parse and why, without their values (a box wrote them, and they
    change from one read to the next)."""
    if isinstance(e, ValidationError):
        return "; ".join(f"{'.'.join(str(x) for x in err['loc']) or '(the object)'}: "
                         f"{err['msg']}" for err in e.errors()[:5])
    return type(e).__name__


class FleetStore:
    def __init__(self, r2: R2Store, run_id: str) -> None:
        self.r2 = r2
        self.run_id = run_id
        self.prefix = f"fleet/{run_id}"
        #: Told (machine key, why) when a machine's status is there but does not parse -- the
        #: loop logs it (review M-5); it still reads as no status.
        self.on_malformed_status: Callable[[str, str], None] | None = None

    # -- keys ------------------------------------------------------------------
    def spec_key(self) -> str:
        return f"{self.prefix}/spec.json"

    def state_key(self) -> str:
        return f"{self.prefix}/state.json"

    def decisions_key(self) -> str:
        return f"{self.prefix}/decisions.jsonl"

    def bundle_key(self) -> str:
        return f"{self.prefix}/bundle.tar.gz"

    def loop_heartbeat_key(self) -> str:
        """The loop's heartbeat, which the fleet watcher reads to tell a live loop from a
        silent one: written at the start of every scheduled tick, so before the first rent."""
        return f"{self.prefix}/loop_heartbeat.json"

    def watcher_log_key(self) -> str:
        """What the fleet watcher destroyed of this run (JSONL, one line per destroy, appended
        by the watcher alone); the loop folds it in every scheduled tick."""
        return f"{self.prefix}/watcher_log.jsonl"

    def worker_key(self) -> str:
        return f"{self.prefix}/worker.py"

    def boot_key(self, m: str) -> str:
        """Where a machine that fetches its boot script (Salad, ``lab.fleet.boot``) finds it."""
        return f"{self.prefix}/machines/{m}/boot.sh"

    def assign_key(self, m: str) -> str:
        return f"{self.prefix}/machines/{m}/assignment.json"

    def status_key(self, m: str) -> str:
        return f"{self.prefix}/machines/{m}/status.json"

    def result_tar_key(self, task_id: str, attempt: int) -> str:
        return f"{self.prefix}/results/{task_id}/{attempt}/result.tar.gz"

    def result_json_key(self, task_id: str, attempt: int) -> str:
        return f"{self.prefix}/results/{task_id}/{attempt}/result.json"

    def live_state_key(self) -> str:
        return f"{self.prefix}/live/state.json"

    def live_outbox_key(self, task_id: str, attempt: int) -> str:
        return f"{self.prefix}/live/out/{task_id}/{attempt}.json"

    def live_referee_key(self) -> str:
        return f"{self.prefix}/live/referee.json"

    def live_log_key(self) -> str:
        return f"{self.prefix}/live/log.jsonl"

    def live_log_chunk_key(self, index: int) -> str:
        """The R2 mirror of ``live/log.jsonl`` is chunked (the loop's ``_persist``): chunk
        ``index`` holds a fixed range of its lines; read the chunks in key order."""
        return f"{self.prefix}/live/log/{index:06d}.jsonl"

    # -- pre-signed URLs -------------------------------------------------------
    def presign_get(self, key: str, expires_s: int) -> str:
        return self.r2.presigned_url(key, "get_object", expires_s)

    def presign_put(self, key: str, expires_s: int) -> str:
        return self.r2.presigned_url(key, "put_object", expires_s)

    # -- reads / writes --------------------------------------------------------
    def write_boot(self, m: str, script: str) -> None:
        self.r2.put_text(self.boot_key(m), script)

    def write_assignment(self, m: str, a: Assignment) -> None:
        self.r2.put_text(self.assign_key(m), a.model_dump_json())

    def write_loop_heartbeat(self, at: datetime) -> None:
        """The loop's heartbeat (:meth:`loop_heartbeat_key`): its own time ``at`` (ISO 8601),
        the run and the lab version that wrote it. The watcher reads ``at`` alone."""
        self.r2.put_text(self.loop_heartbeat_key(), json.dumps(
            {"at": at.isoformat(), "run_id": self.run_id, "lab_version": __version__}))

    def append_watcher_log(self, lines: Sequence[Mapping[str, Any]]) -> None:
        """Append JSONL lines to :meth:`watcher_log_key`: read-modify-write (R2 has no append),
        safe because the watcher is its sole writer. A read that fails raises, and nothing is
        written: the log is never overwritten with only this pass's lines."""
        if not lines:
            return
        old = self.r2.get_text(self.watcher_log_key()) or ""
        if old and not old.endswith("\n"):
            old += "\n"
        self.r2.put_text(self.watcher_log_key(),
                         old + "".join(json.dumps(dict(ln)) + "\n" for ln in lines))

    def _host_text(self, key: str, kind: str, **ids: str | int) -> str | None:
        """A host-written object's text, or ``None``: missing, or malformed -- larger than
        :data:`HOST_JSON_MAX_BYTES` or not UTF-8, which is noted as ``kind`` like a record that
        does not parse (a box writes these; R2 or the network failing still raises)."""
        try:
            data = self.r2.get_bytes(key, max_bytes=HOST_JSON_MAX_BYTES)
            return None if data is None else data.decode()
        except (ObjectTooLarge, UnicodeDecodeError) as e:
            events.note(kind, error=str(e)[:200], **ids)
            return None

    def read_status(self, m: str) -> MachineStatus | None:
        text = self._host_text(self.status_key(m), "fleet_status_malformed", machine=m)
        if text is None:
            return None
        try:
            return MachineStatus.model_validate_json(text)
        except ValueError as e:  # pydantic ValidationError is a ValueError
            events.note("fleet_status_malformed", machine=m, error=str(e)[:200])
            if self.on_malformed_status is not None:
                self.on_malformed_status(m, _what_failed(e))
            return None

    def read_result(self, task_id: str, attempt: int) -> ResultRecord | None:
        text = self._host_text(self.result_json_key(task_id, attempt), "fleet_result_malformed",
                               task=task_id, attempt=attempt)
        if text is None:
            return None
        try:
            return ResultRecord.model_validate_json(text)
        except ValueError as e:
            events.note("fleet_result_malformed", task=task_id, attempt=attempt, error=str(e)[:200])
            return None

    def fetch_result_tar(
        self, task_id: str, attempt: int, dest: Path, *, max_bytes: int | None = None
    ) -> Path | None:
        """The result archive streamed to ``dest`` (``None`` if there is none); more than
        ``max_bytes`` raises :class:`lab.storage.ObjectTooLarge`."""
        size = self.r2.get_to_file(self.result_tar_key(task_id, attempt), Path(dest),
                                   max_bytes=max_bytes)
        return None if size is None else Path(dest)

    def write_state(self, s: FleetState) -> None:
        self.r2.put_text(self.state_key(), s.model_dump_json())

    def read_state(self) -> FleetState | None:
        text = self.r2.get_text(self.state_key())
        return None if text is None else FleetState.model_validate_json(text)

    def write_live_state(self, doc: Mapping[str, Any]) -> datetime | None:
        """Publish the live state; returns R2's clock from the PUT response (None if unread)."""
        body = json.dumps(doc, sort_keys=True).encode()
        return self.r2.put_bytes_dated(self.live_state_key(), body)

    def read_outbox(self, task_id: str, attempt: int, etag: str | None) -> CondRead:
        return self.r2.get_if_changed(
            self.live_outbox_key(task_id, attempt), etag, max_bytes=LIVE_OUTBOX_MAX_BYTES
        )

    def write_live_referee(self, text: str) -> None:
        self.r2.put_text(self.live_referee_key(), text)

    def append_decisions(self, ds: list[Decision]) -> None:
        """Append JSONL lines. R2 has no append: read-modify-write, safe because the laptop loop
        is the sole writer of this key."""
        if not ds:
            return
        old = self.r2.get_text(self.decisions_key()) or ""
        if old and not old.endswith("\n"):
            old += "\n"
        self.r2.put_text(self.decisions_key(), old + "".join(d.to_line() + "\n" for d in ds))


Method = Literal["get_object", "put_object"]
