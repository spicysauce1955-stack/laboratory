"""The workload ledger on the volume: fsynced events, snapshots, torn-tail repair."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lab.models import CodeRef
from lab.openshift.gpus import GpuChoice
from lab.openshift.workload.ledger import Ledger, LedgerError
from lab.openshift.workload.model import (
    AppendRequest,
    Event,
    ItemsEntry,
    ParamSet,
    WorkloadSpec,
    WorkloadState,
    appended_data,
    apply,
    plan_append,
)

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
WID = "w-20261207-120000-abc123"


def make_spec() -> WorkloadSpec:
    return WorkloadSpec(
        workload_id=WID, runs_dir_hash="abc", command="uv run x", gpu=GpuChoice("CPU", (), 0),
        max_workers=2, code=CodeRef(git_commit="a" * 40), lab_version="0.14.0", created_at=NOW)


def make_events(n: int) -> list[Event]:
    """Event 1 is 'created'; events 2..n each append one new item."""
    state = WorkloadState(spec=make_spec())
    evs = [Event(seq=1, at=NOW, kind="created")]
    apply(state, evs[0])
    for seq in range(2, n + 1):
        req = AppendRequest(
            request_id=f"r{seq}", params=[ParamSet(id=f"p{seq}", values={"a": seq})],
            items=[ItemsEntry(group="g", params=[f"p{seq}"])])
        plan = plan_append(state, req, seq=seq, at=NOW)
        ev = Event(seq=seq, at=NOW, kind="appended", data=appended_data(plan))
        apply(state, ev)
        evs.append(ev)
    return evs


def new_ledger(tmp_path: Path) -> Ledger:
    led = Ledger(tmp_path / WID)
    led.wdir.mkdir(parents=True)
    led.write_spec(make_spec())
    return led


def test_events_roundtrip_and_fsync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    led = new_ledger(tmp_path)
    calls: list[int] = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(fd), real(fd))[1])
    evs = make_events(3)
    for ev in evs:
        led.append(ev)
    assert len(calls) == 3
    assert led.read_events() == evs
    assert led.read_events(after_seq=2) == evs[2:]


def test_torn_tail_is_dropped_on_load(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    evs = make_events(3)
    led.append(evs[0])
    led.append(evs[1])
    with open(led.events_path, "ab") as f:
        f.write(b'{"seq": 3, "at"')
    assert led.read_events() == evs[:2]
    assert led.load().last_seq == 2
    raw = led.events_path.read_bytes()
    assert raw.endswith(b"\n") and raw.count(b"\n") == 2
    led.append(evs[2])
    assert led.load().last_seq == 3


def test_repair_tail_reports_truncation(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    assert led.repair_tail() is False  # no file yet
    led.append(make_events(1)[0])
    assert led.repair_tail() is False
    with open(led.events_path, "ab") as f:
        f.write(b"{partial")
    assert led.repair_tail() is True
    assert led.repair_tail() is False


def test_corrupt_middle_line_refuses_to_load(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    evs = make_events(3)
    led.append(evs[0])
    with open(led.events_path, "ab") as f:
        f.write(b"this is not json\n")
    led.append(evs[2])
    with pytest.raises(LedgerError, match="line 2"):
        led.load()


def test_snapshot_then_replay(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    evs = make_events(5)
    state = WorkloadState(spec=make_spec())
    for ev in evs[:3]:
        led.append(ev)
        apply(state, ev)
    led.write_snapshot(state)
    for ev in evs[3:]:
        led.append(ev)
    full = WorkloadState(spec=make_spec())
    for ev in evs:
        apply(full, ev)
    loaded = led.load()
    assert loaded.model_dump() == full.model_dump()
    led.snapshot_path.write_text("garbage{")
    assert led.load().model_dump() == full.model_dump()


def test_snapshot_of_another_workload_is_ignored(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    evs = make_events(3)
    for ev in evs:
        led.append(ev)
    other = make_spec().model_copy(update={"workload_id": "w-20261207-120000-fffff0"})
    led.write_snapshot(WorkloadState(spec=other, last_seq=2))
    assert led.load().last_seq == 3


def test_newer_format_is_refused(tmp_path: Path) -> None:
    led = Ledger(tmp_path / WID)
    led.wdir.mkdir(parents=True)
    data: dict[str, Any] = make_spec().model_dump(mode="json")
    data["format"] = 2
    import json
    led.spec_path.write_text(json.dumps(data))
    with pytest.raises(LedgerError, match="newer lab"):
        led.read_spec()


def test_unreadable_spec_and_bad_events_are_ledger_errors(tmp_path: Path) -> None:
    led = Ledger(tmp_path / WID)
    led.wdir.mkdir(parents=True)
    with pytest.raises(LedgerError):
        led.read_spec()
    led.spec_path.write_text("{nope")
    with pytest.raises(LedgerError):
        led.read_spec()
    led = new_ledger(tmp_path / "b")
    evs = make_events(3)
    led.append(evs[0])
    led.append(evs[2])  # seq gap
    with pytest.raises(LedgerError):
        led.load()


def test_write_spec_is_exclusive(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    with pytest.raises(FileExistsError):
        led.write_spec(make_spec())
    assert led.read_spec().workload_id == WID


def test_short_write_is_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    led = new_ledger(tmp_path)
    real = os.write
    monkeypatch.setattr(os, "write", lambda fd, b: real(fd, bytes(b)[: max(1, len(b) // 2)]))
    evs = make_events(2)
    for ev in evs:
        led.append(ev)
    monkeypatch.undo()
    assert led.read_events() == evs


def test_failed_write_is_repaired_and_raised(tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    led = new_ledger(tmp_path)
    evs = make_events(3)
    led.append(evs[0])
    real = os.write

    def half_then_boom(fd: int, b: Any) -> int:
        real(fd, bytes(b)[: len(b) // 2])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "write", half_then_boom)
    with pytest.raises(OSError):
        led.append(evs[1])
    monkeypatch.undo()
    assert led.events_path.read_bytes().endswith(b"\n")
    led.append(evs[1])
    assert led.load().last_seq == 2


def test_new_log_directory_entry_is_fsynced(tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    led = Ledger(tmp_path / WID)
    led.write_spec(make_spec())
    assert led.events_path.exists()  # created durably with the spec
    led.events_path.unlink()  # a log that is missing at the first append is also made durable
    dir_syncs: list[int] = []
    real = os.fsync

    def counting(fd: int) -> None:
        if os.path.isdir(f"/proc/self/fd/{fd}"):
            dir_syncs.append(fd)
        real(fd)

    monkeypatch.setattr(os, "fsync", counting)
    led.append(make_events(1)[0])
    assert len(dir_syncs) == 1


def test_failed_fsync_truncates_the_complete_line(tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    led = new_ledger(tmp_path)
    evs = make_events(3)
    led.append(evs[0])
    real = os.fsync
    calls = {"n": 0}

    def fail_first(fd: int) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(5, "I/O error")
        real(fd)

    monkeypatch.setattr(os, "fsync", fail_first)
    with pytest.raises(OSError):
        led.append(evs[1])
    monkeypatch.undo()
    assert led.read_events() == evs[:1]
    led.append(evs[1])  # the retry must not duplicate the seq
    state = led.load()
    assert state.last_seq == 2
    assert [e.seq for e in led.read_events()] == [1, 2]


def test_zero_byte_write_raises_instead_of_spinning(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    led = new_ledger(tmp_path)
    evs = make_events(2)
    led.append(evs[0])
    monkeypatch.setattr(os, "write", lambda fd, b: 0)
    with pytest.raises(OSError, match="no progress"):
        led.append(evs[1])
    monkeypatch.undo()
    assert led.read_events() == evs[:1]


@pytest.mark.parametrize("mangle", ["no_receipt", "items_not_a_list", "data_not_a_dict"])
def test_a_malformed_but_valid_json_event_is_a_ledger_error(tmp_path: Path, mangle: str) -> None:
    """Valid JSON that is not a valid event (a KeyError / TypeError in the fold) must surface as
    LedgerError naming the event, never escape as a raw exception (I-1)."""
    import json

    led = new_ledger(tmp_path)
    for ev in make_events(3):
        led.append(ev)
    rows = [json.loads(x) for x in led.events_path.read_text().splitlines()]
    if mangle == "no_receipt":
        del rows[1]["data"]["receipt"]
    elif mangle == "items_not_a_list":
        rows[1]["data"]["items"] = 5
    else:
        rows[1]["data"] = {"receipt": 5}
    led.events_path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(LedgerError, match="event 2"):
        led.load()


def _full(evs: list[Event]) -> WorkloadState:
    state = WorkloadState(spec=make_spec())
    for ev in evs:
        apply(state, ev)
    return state


def test_snapshot_from_a_newer_format_is_ignored(tmp_path: Path) -> None:
    """I-5: a rolled-back controller must not load a newer snapshot (dropping what it does not
    know) and persist the loss: it replays the ledger instead."""
    import json

    from lab.openshift.workload.model import FORMAT

    led = new_ledger(tmp_path)
    evs = make_events(4)
    for ev in evs:
        led.append(ev)
    snap = json.loads(_full(evs[:3]).model_dump_json())
    snap["format"] = FORMAT + 1
    snap["items"] = {}  # what a newer lab might have reshaped: never trusted
    led.snapshot_path.write_text(json.dumps(snap))
    assert led.load().model_dump() == _full(evs).model_dump()


def test_snapshot_ahead_of_the_ledger_is_ignored(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    evs = make_events(4)
    for ev in evs[:2]:
        led.append(ev)
    led.write_snapshot(_full(evs))  # claims seq 4; the ledger holds 2
    loaded = led.load()
    assert loaded.last_seq == 2
    assert loaded.model_dump() == _full(evs[:2]).model_dump()


def test_read_event_finds_one_event_by_seq(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    evs = make_events(4)
    for ev in evs:
        led.append(ev)
    assert led.read_event(3) == evs[2]
    assert led.read_event(1) == evs[0]
    assert led.read_event(9) is None
    with open(led.events_path, "ab") as f:
        f.write(b'{"format":1,"seq":5,"at"')  # a torn tail is no event
    assert led.read_event(5) is None


def test_append_and_snapshot_report_their_bytes(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    ev = make_events(1)[0]
    assert led.append(ev) == len(ev.model_dump_json()) + 1
    state = WorkloadState(spec=make_spec())
    apply(state, ev)
    assert led.write_snapshot(state) == led.snapshot_path.stat().st_size


def test_a_failed_rollback_is_ledger_corrupt(tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """M-3: a failed append whose truncate-back also fails must not be silent."""
    from lab.openshift.workload.ledger import LedgerCorrupt

    led = new_ledger(tmp_path)
    evs = make_events(2)
    led.append(evs[0])
    real = os.write

    def half_then_boom(fd: int, b: Any) -> int:
        real(fd, bytes(b)[: len(b) // 2])
        raise OSError(28, "No space left on device")

    def no_truncate(fd: int, n: int) -> None:
        raise OSError(5, "I/O error")

    monkeypatch.setattr(os, "write", half_then_boom)
    monkeypatch.setattr(os, "ftruncate", no_truncate)
    with pytest.raises(LedgerCorrupt, match="rolled back") as ei:
        led.append(evs[1])
    assert isinstance(ei.value, LedgerError)
    assert isinstance(ei.value.__cause__, OSError)
