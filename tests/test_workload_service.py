"""WorkloadService: idempotent create/append, seal, paged reads, durability."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lab.openshift.workload import service as svc
from lab.openshift.workload.model import AppendRequest, ItemsEntry, ParamSet
from lab.openshift.workload.service import WorkloadError, WorkloadService
from test_workload_model import WID, spec

WID2 = "w-20261207-120001-def456"


def make(root: Path) -> WorkloadService:
    return WorkloadService(root, now=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC))


def started(root: Path, wid: str = WID, **kw: Any) -> WorkloadService:
    s = make(root)
    s.put_bundle(wid, [b"bundle"])
    assert s.create(spec(workload_id=wid, **kw))[0] == 201
    return s


def req(rid: str, groups: list[str], pid: str = "p") -> AppendRequest:
    return AppendRequest(request_id=rid, params=[ParamSet(id=pid, values={"a": 1})],
                         items=[ItemsEntry(group=g, params=[pid]) for g in groups])


def code(fn: Any) -> int:
    with pytest.raises(WorkloadError) as ei:
        fn()
    return int(ei.value.status)


def test_create_requires_bundle_then_is_idempotent(tmp_path: Path) -> None:
    s = make(tmp_path)
    assert code(lambda: s.create(spec(request_id="r1"))) == 412
    s.put_bundle(WID, [b"ab", b"cd"])
    assert (tmp_path / "workloads" / WID / "code.tar.gz").read_bytes() == b"abcd"
    assert s.create(spec(request_id="r1")) == (201, {"workload_id": WID, "replayed": False})
    assert s.create(spec(request_id="r1")) == (200, {"workload_id": WID, "replayed": True})
    assert code(lambda: s.create(spec(request_id="r1", max_workers=9))) == 409
    assert code(lambda: s.put_bundle(WID, [b"x"])) == 409
    assert s.create(spec(workload_id=WID2, request_id="r1")) == (
        200, {"workload_id": WID, "replayed": True})
    assert code(lambda: s.create(spec(workload_id=WID2, request_id="r1", max_workers=9))) == 409


def test_append_replay_conflict_and_digest_check(tmp_path: Path) -> None:
    s = started(tmp_path)
    r = req("a1", ["g1", "g2"])
    st, rc = s.append(WID, r, client_digest=r.digest())
    assert st == 201 and rc.items_added == 2 and not rc.replayed
    st2, rc2 = s.append(WID, r, client_digest=None)
    assert st2 == 200 and rc2.replayed
    assert rc2.model_dump(exclude={"replayed"}) == rc.model_dump(exclude={"replayed"})
    other = req("a1", ["g3"])
    with pytest.raises(WorkloadError) as ei:
        s.append(WID, other, client_digest=None)
    assert ei.value.status == 409
    assert r.digest()[:12] in ei.value.message and other.digest()[:12] in ei.value.message
    assert code(lambda: s.append(WID, req("a2", ["g1"]), client_digest="0" * 64)) == 400
    assert code(lambda: s.append(WID2, r, client_digest=None)) == 404


def test_replay_after_reload_returns_original_receipt(tmp_path: Path) -> None:
    s = started(tmp_path)
    r = req("a1", ["g1", "g2"])
    _, rc = s.append(WID, r, client_digest=None)
    s2 = make(tmp_path)
    s2.load_all()
    st, rc2 = s2.append(WID, r, client_digest=None)
    assert st == 200 and rc2.replayed
    assert rc2.model_dump(exclude={"replayed"}) == rc.model_dump(exclude={"replayed"})
    assert s2.status(WID)["items"]["accepted"] == 2


def test_concurrent_overlapping_appends_never_duplicate(tmp_path: Path) -> None:
    for round_ in range(5):
        root = tmp_path / f"r{round_}"
        s = started(root)
        groups = [f"g{i}" for i in range(50)]
        barrier = threading.Barrier(8)
        receipts: list[Any] = []
        errors: list[BaseException] = []

        def worker(n: int, s: WorkloadService = s, barrier: threading.Barrier = barrier,
                   receipts: list[Any] = receipts, errors: list[BaseException] = errors,
                   groups: list[str] = groups) -> None:
            try:
                barrier.wait()
                receipts.append(s.append(WID, req(f"c{n}", groups), client_digest=None)[1])
            except BaseException as e:  # noqa: BLE001
                errors.append(e)

        ts = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        assert not errors
        assert s.status(WID)["items"]["accepted"] == 50
        assert sum(r.items_added for r in receipts) == 50
        assert all(r.items_added + r.items_already_present == 50 for r in receipts)


def test_snapshot_written_every_n_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc, "SNAPSHOT_EVERY", 3)
    monkeypatch.setattr(svc, "SNAPSHOT_MIN_BYTES", 0)
    s = started(tmp_path)
    for i in range(6):
        s.append(WID, req(f"a{i}", [f"g{i}"]), client_digest=None)
    import json
    snap = tmp_path / "workloads" / WID / "snapshot.json"
    assert json.loads(snap.read_text())["last_seq"] == 6
    s2 = make(tmp_path)
    s2.load_all()
    assert s2.manifest(WID) == s.manifest(WID)
    assert s2.status(WID) == s.status(WID)


def test_items_paging_and_filters(tmp_path: Path) -> None:
    s = started(tmp_path)
    s.append(WID, req("a1", [f"{g}{i}" for i in range(6) for g in "ab"]), client_digest=None)
    seen: list[str] = []
    cursor = None
    while True:
        page = s.items(WID, limit=5, cursor=cursor)
        assert page["total"] == 12
        seen += [i["key"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [f"{g}{i}/p" for i in range(6) for g in "ab"]
    got = s.items(WID, group="a0")
    assert [i["key"] for i in got["items"]] == ["a0/p"] and got["total"] == 1
    assert s.items(WID, states={model_state()})["total"] == 12
    assert code(lambda: s.items(WID, limit=0)) == 400
    assert code(lambda: s.items(WID, cursor="x")) == 400


def model_state() -> Any:
    from lab.openshift.workload.model import ItemState
    return ItemState.queued


def test_one_broken_workload_does_not_block_others(tmp_path: Path) -> None:
    s = started(tmp_path)
    s.put_bundle(WID2, [b"b"])
    s.create(spec(workload_id=WID2))
    for i in range(2):
        s.append(WID2, req(f"a{i}", [f"g{i}"]), client_digest=None)
    (tmp_path / "workloads" / "w-20261207-120002-000000").mkdir()  # an upload in progress
    led = tmp_path / "workloads" / WID2 / "ledger.jsonl"
    lines = led.read_text().splitlines()
    lines[1] = "{not json"
    led.write_text("\n".join(lines) + "\n")
    s2 = make(tmp_path)
    s2.load_all()
    assert s2.status(WID)["phase"] == "open"
    listing = s2.list_workloads()
    assert [w["workload_id"] for w in listing] == [WID, WID2]
    assert "broken" in listing[1] and "items" in listing[0]
    assert code(lambda: s2.status(WID2)) == 503
    assert code(lambda: s2.status("w-20261207-120009-aaaaaa")) == 404


def test_seal_then_append_refused(tmp_path: Path) -> None:
    s = started(tmp_path)
    assert s.seal(WID)[1]["already_sealed"] is False
    assert s.seal(WID) == (200, {"workload_id": WID, "phase": "finished",
                                 "already_sealed": True})
    with pytest.raises(WorkloadError) as ei:
        s.append(WID, req("a1", ["g"]), client_digest=None)
    assert ei.value.status == 409 and "sealed" in ei.value.message


def test_failed_ledger_write_leaves_state_unchanged(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    s = started(tmp_path)

    def boom(self: Any, ev: Any) -> None:
        raise OSError(28, "No space left on device")
    monkeypatch.setattr("lab.openshift.workload.ledger.Ledger.append", boom)
    assert code(lambda: s.append(WID, req("a1", ["g"]), client_digest=None)) == 503
    monkeypatch.undo()
    assert s.status(WID)["items"]["accepted"] == 0
    assert s.append(WID, req("a1", ["g"]), client_digest=None)[0] == 201


def test_second_bundle_before_create_replaces_first(tmp_path: Path) -> None:
    s = make(tmp_path)
    s.put_bundle(WID, [b"one"])
    s.put_bundle(WID, [b"two"])
    assert (tmp_path / "workloads" / WID / "code.tar.gz").read_bytes() == b"two"


def test_slow_upload_cannot_replace_a_created_workloads_code(tmp_path: Path) -> None:
    s = make(tmp_path)
    started_evt, release = threading.Event(), threading.Event()

    def slow() -> Any:
        yield b"slow-"
        started_evt.set()
        release.wait(10)
        yield b"upload"

    result: list[BaseException] = []

    def first() -> None:
        try:
            s.put_bundle(WID, slow())
        except BaseException as e:  # noqa: BLE001
            result.append(e)

    t = threading.Thread(target=first)
    t.start()
    assert started_evt.wait(10)
    s.put_bundle(WID, [b"created-with"])
    assert s.create(spec())[0] == 201
    release.set()
    t.join()
    assert len(result) == 1 and isinstance(result[0], WorkloadError)
    assert result[0].status == 409
    wdir = tmp_path / "workloads" / WID
    assert (wdir / "code.tar.gz").read_bytes() == b"created-with"
    assert not [p for p in wdir.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.parametrize("mangle", ["no_receipt", "items_not_a_list"])
def test_a_malformed_event_breaks_only_its_workload(tmp_path: Path, mangle: str) -> None:
    """I-1: an event that is valid JSON but not a valid event must not stop load_all (and with
    it the controller): that workload is broken, every other one loads."""
    import json

    s = started(tmp_path)
    s.put_bundle(WID2, [b"b"])
    s.create(spec(workload_id=WID2))
    s.append(WID, req("a0", ["g0"]), client_digest=None)
    s.append(WID2, req("a0", ["g0"]), client_digest=None)
    led = tmp_path / "workloads" / WID2 / "ledger.jsonl"
    rows = [json.loads(x) for x in led.read_text().splitlines()]
    if mangle == "no_receipt":
        del rows[1]["data"]["receipt"]
    else:
        rows[1]["data"]["items"] = 5
    led.write_text("".join(json.dumps(r) + "\n" for r in rows))
    s2 = make(tmp_path)
    s2.load_all()
    assert s2.status(WID)["items"]["accepted"] == 1
    assert "event 2" in s2.broken[WID2]
    assert code(lambda: s2.status(WID2)) == 503


def test_load_all_survives_an_unlistable_directory(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    started(tmp_path)

    def boom(self: Path) -> Any:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "iterdir", boom)
    s2 = make(tmp_path)
    s2.load_all()  # never raises: the controller must still start
    assert s2.list_workloads() == []
    err = capsys.readouterr()
    assert err.out == "" and "Permission denied" in err.err


def test_load_all_survives_any_exception_from_one_workload(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = started(tmp_path)
    s.put_bundle(WID2, [b"b"])
    s.create(spec(workload_id=WID2))
    from lab.openshift.workload.ledger import Ledger

    real = Ledger.load

    def flaky(self: Ledger) -> Any:
        if self.wdir.name == WID2:
            raise RuntimeError("something unforeseen")
        return real(self)

    monkeypatch.setattr(Ledger, "load", flaky)
    s2 = make(tmp_path)
    s2.load_all()
    assert s2.status(WID)["workload_id"] == WID
    assert "something unforeseen" in s2.broken[WID2]


def test_snapshot_needs_the_byte_floor_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """I-4: SNAPSHOT_EVERY events are not enough: at least SNAPSHOT_MIN_BYTES of ledger must
    have been appended since the last snapshot."""
    monkeypatch.setattr(svc, "SNAPSHOT_EVERY", 1)
    monkeypatch.setattr(svc, "SNAPSHOT_MIN_BYTES", 10 << 20)
    s = started(tmp_path)
    for i in range(20):
        s.append(WID, req(f"a{i}", [f"g{i}"]), client_digest=None)
    assert not (tmp_path / "workloads" / WID / "snapshot.json").exists()


def test_snapshot_bytes_never_outrun_ledger_bytes(tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """I-4: after the first, a snapshot is written only once at least its predecessor's size of
    ledger has been appended since -- snapshot writing costs at most as much as ledger writing."""
    from lab.openshift.workload.ledger import Ledger

    monkeypatch.setattr(svc, "SNAPSHOT_EVERY", 1)
    monkeypatch.setattr(svc, "SNAPSHOT_MIN_BYTES", 0)
    writes: list[tuple[int, int]] = []  # (ledger size when written, snapshot size)
    real = Ledger.write_snapshot

    def spy(self: Ledger, state: Any) -> int:
        n = real(self, state)
        writes.append((self.events_path.stat().st_size, n))
        return n

    monkeypatch.setattr(Ledger, "write_snapshot", spy)
    s = started(tmp_path)
    for i in range(60):
        s.append(WID, req(f"a{i}", [f"g{i}"]), client_digest=None)
    assert 2 <= len(writes) < 30
    for (size0, snap0), (size1, _) in zip(writes, writes[1:]):
        assert size1 - size0 >= snap0
    s2 = make(tmp_path)
    s2.load_all()
    assert s2.manifest(WID) == s.manifest(WID)


def test_replay_reads_the_receipt_back_from_the_ledger(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    from lab.openshift.workload.ledger import Ledger, LedgerError

    s = started(tmp_path)
    r = req("a1", ["g1", "g2"])
    _, rc = s.append(WID, r, client_digest=None)
    s.append(WID, req("a2", ["g3"], pid="q"), client_digest=None)
    seen: list[int] = []
    real = Ledger.read_event

    def spy(self: Ledger, seq: int) -> Any:
        seen.append(seq)
        return real(self, seq)

    monkeypatch.setattr(Ledger, "read_event", spy)
    st, again = s.append(WID, r, client_digest=None)
    assert st == 200 and again.replayed and seen == [rc.seq]
    assert again.model_dump(exclude={"replayed"}) == rc.model_dump(exclude={"replayed"})

    # an event that cannot be read is a 503 naming why, never a fabricated receipt
    monkeypatch.setattr(Ledger, "read_event", lambda self, seq: None)
    with pytest.raises(WorkloadError) as ei:
        s.append(WID, r, client_digest=None)
    assert ei.value.status == 503 and "a1" in ei.value.message

    def unreadable(self: Ledger, seq: int) -> Any:
        raise LedgerError("ledger.jsonl is unreadable: EIO")

    monkeypatch.setattr(Ledger, "read_event", unreadable)
    with pytest.raises(WorkloadError) as ei:
        s.append(WID, r, client_digest=None)
    assert ei.value.status == 503 and "EIO" in ei.value.message
    assert s.status(WID)["items"]["accepted"] == 3  # nothing was added by any of it


def test_manifest_is_paged(tmp_path: Path) -> None:
    s = started(tmp_path)
    s.append(WID, req("a1", [f"g{i}" for i in range(5)]), client_digest=None)
    first = s.manifest(WID, limit=2)
    assert first["item_count"] == 5 and first["workload_id"] == WID
    assert [i["key"] for i in first["items"]] == ["g0/p", "g1/p"]
    assert first["items"][0]["params"] == {"a": 1}
    keys = [i["key"] for i in first["items"]]
    cursor = first["next_cursor"]
    while cursor is not None:
        page = s.manifest(WID, limit=2, cursor=cursor)
        keys += [i["key"] for i in page["items"]]
        cursor = page["next_cursor"]
    assert keys == [f"g{i}/p" for i in range(5)]
    whole = s.manifest(WID)
    assert whole["next_cursor"] is None and len(whole["items"]) == 5
    assert code(lambda: s.manifest(WID, limit=0)) == 400
    assert code(lambda: s.manifest(WID, limit=svc.ITEMS_PAGE_MAX + 1)) == 400
    assert code(lambda: s.manifest(WID, cursor="x")) == 400


def test_receipt_cursor_pages_exactly_the_items_it_added(tmp_path: Path) -> None:
    """M-1: ``items(cursor=r.items_cursor, limit=r.items_added)`` is this append's new items."""
    s = started(tmp_path)
    _, first = s.append(WID, req("a1", ["g1", "g2"]), client_digest=None)
    assert first.items_cursor == "0"
    _, rc = s.append(WID, req("a2", ["g2", "g3", "g4"]), client_digest=None)
    assert rc.items_cursor == "2" and rc.items_added == 2
    page = s.items(WID, cursor=rc.items_cursor, limit=rc.items_added)
    assert [i["key"] for i in page["items"]] == rc.added == ["g3/p", "g4/p"]
    s.append(WID, req("a3", ["g5"]), client_digest=None)
    _, again = s.append(WID, req("a2", ["g2", "g3", "g4"]), client_digest=None)
    assert again.replayed and again.items_cursor == "2"


def test_create_request_ids_are_scoped_per_project_store(tmp_path: Path) -> None:
    """M-2: another user's identical --request-id never collides with (or names) yours."""
    wid3 = "w-20261207-120002-aaa111"
    s = make(tmp_path)
    for w in (WID, WID2, wid3):
        s.put_bundle(w, [b"b"])
    assert s.create(spec(request_id="r1", runs_dir_hash="a" * 16))[0] == 201
    assert s.create(spec(workload_id=WID2, request_id="r1", runs_dir_hash="b" * 16)) == (
        201, {"workload_id": WID2, "replayed": False})
    s2 = make(tmp_path)
    s2.load_all()
    assert s2.create(spec(workload_id=wid3, request_id="r1", runs_dir_hash="b" * 16)) == (
        200, {"workload_id": WID2, "replayed": True})


def test_a_failed_rollback_marks_the_workload_broken(tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """M-3: an append whose truncate-back also failed leaves the ledger in an unknown state:
    the workload is broken (503, broken) until a reload decides from the disk."""
    import os

    s = started(tmp_path)
    real = os.write

    def half_then_boom(fd: int, b: Any) -> int:
        real(fd, bytes(b)[: len(b) // 2])
        raise OSError(28, "No space left on device")

    def no_truncate(fd: int, n: int) -> None:
        raise OSError(5, "I/O error")

    monkeypatch.setattr(os, "write", half_then_boom)
    monkeypatch.setattr(os, "ftruncate", no_truncate)
    with pytest.raises(WorkloadError) as ei:
        s.append(WID, req("a1", ["g"]), client_digest=None)
    monkeypatch.undo()
    assert ei.value.status == 503 and ei.value.broken
    with pytest.raises(WorkloadError) as ei2:
        s.status(WID)
    assert ei2.value.status == 503 and ei2.value.broken


def test_views_are_json_native_with_iso_timestamps(tmp_path: Path) -> None:
    """M-4: one timestamp format on the wire -- the receipts' -- and nothing left to the
    server's ``default=str`` (which wrote ``2026-12-07 12:00:00+00:00``)."""
    import json

    s = started(tmp_path)
    _, rc = s.append(WID, req("a1", ["g"]), client_digest=None)
    s.seal(WID)
    st = s.status(WID)
    assert st["created_at"] == st["sealed_at"] == rc.model_dump(mode="json")["accepted_at"]
    assert st["created_at"] == "2026-12-07T12:00:00Z"
    for view in (st, s.items(WID), s.manifest(WID), s.list_workloads()):
        json.dumps(view)  # no default=: every value is JSON-native
