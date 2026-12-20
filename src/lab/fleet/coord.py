"""R2 coordination store for a fleet run: everything lives under ``fleet/<run_id>/``.

Machines get only pre-signed URLs (no long-lived credentials leave the laptop)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from lab import events
from lab.fleet.model import Assignment, Decision, FleetState, MachineStatus, ResultRecord
from lab.storage import ObjectTooLarge, R2Store

#: The most a host-written status or result record is read: a worker's are a few KiB, and a
#: rented box is not trusted to keep them small (final review).
HOST_JSON_MAX_BYTES = 1 << 20


class FleetStore:
    def __init__(self, r2: R2Store, run_id: str) -> None:
        self.r2 = r2
        self.run_id = run_id
        self.prefix = f"fleet/{run_id}"

    # -- keys ------------------------------------------------------------------
    def spec_key(self) -> str:
        return f"{self.prefix}/spec.json"

    def state_key(self) -> str:
        return f"{self.prefix}/state.json"

    def decisions_key(self) -> str:
        return f"{self.prefix}/decisions.jsonl"

    def bundle_key(self) -> str:
        return f"{self.prefix}/bundle.tar.gz"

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
