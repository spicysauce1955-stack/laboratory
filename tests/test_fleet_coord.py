from datetime import datetime, timezone

import pytest
from fakes.fake_s3 import FakeS3

from lab.fleet.coord import FleetStore
from lab.fleet.model import Assignment, Decision, FleetState, MachineStatus
from lab.storage import R2Store

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def make():
    fake = FakeS3()
    return FleetStore(R2Store("https://x.test", "bkt", client=fake), "run1"), fake


def test_fleetstore_keys_are_under_run_prefix():
    fs, _ = make()
    keys = [
        fs.spec_key(), fs.state_key(), fs.decisions_key(), fs.bundle_key(), fs.worker_key(),
        fs.assign_key("m01"), fs.status_key("m01"), fs.result_tar_key("t1", 2),
        fs.result_json_key("t1", 2),
    ]
    assert all(k.startswith("fleet/run1/") for k in keys)
    assert len(set(keys)) == len(keys)


def test_read_status_malformed_is_none():
    fs, fake = make()
    assert fs.read_status("m01") is None
    fake.blobs[fs.status_key("m01")] = b"{not json"
    assert fs.read_status("m01") is None
    fake.blobs[fs.status_key("m01")] = b'{"machine_key": "m01"}'
    assert fs.read_status("m01") is None
    st = MachineStatus(
        machine_key="m01", seq_seen=3, phase="idle", task_id=None, attempt=None,
        cycles_done=None, rate_cps=None, last_log_line=None, heartbeat_at=NOW, error=None,
    )
    fake.blobs[fs.status_key("m01")] = st.model_dump_json().encode()
    assert fs.read_status("m01") == st


def test_host_written_records_that_are_not_utf8_or_too_large_are_malformed(monkeypatch):
    """Final review minor 9: a status or result a box wrote that is not UTF-8 raised out of the
    read (a decode error, read as a failed store read), and one of any size was read whole into
    memory. Both are malformed now: ``None`` plus a note; and only up to
    ``HOST_JSON_MAX_BYTES`` is ever read."""
    import lab.fleet.coord as coord_mod

    notes: list[tuple[str, dict]] = []
    monkeypatch.setattr(coord_mod.events, "note", lambda kind, **f: notes.append((kind, f)))
    fs, fake = make()
    st = MachineStatus(
        machine_key="m01", seq_seen=3, phase="idle", task_id=None, attempt=None,
        cycles_done=None, rate_cps=None, last_log_line=None, heartbeat_at=NOW, error=None,
    )
    fake.blobs[fs.status_key("m01")] = b"\xff\xfe" + st.model_dump_json().encode()
    assert fs.read_status("m01") is None
    fake.blobs[fs.result_json_key("t1", 1)] = b"\x80not utf-8"
    assert fs.read_result("t1", 1) is None
    assert [k for k, _ in notes] == ["fleet_status_malformed", "fleet_result_malformed"]
    assert notes[0][1]["machine"] == "m01" and notes[1][1]["task"] == "t1"
    # over the cap: refused without reading it whole (the read stops a chunk past the cap)
    reads: list[int] = []
    big = b" " * (4 * coord_mod.HOST_JSON_MAX_BYTES) + st.model_dump_json().encode()
    fake.blobs[fs.status_key("m01")] = big
    real_get = fake.get_object

    def get_object(Bucket, Key):
        out = real_get(Bucket=Bucket, Key=Key)
        body = out["Body"]

        def read(n=-1):
            data = body.__class__.read(body, n)
            reads.append(len(data))
            return data

        out["Body"] = type("B", (), {"read": staticmethod(read)})()
        return out

    monkeypatch.setattr(fake, "get_object", get_object)
    assert fs.read_status("m01") is None
    assert notes[-1][0] == "fleet_status_malformed" and "larger than" in notes[-1][1]["error"]
    assert sum(reads) <= coord_mod.HOST_JSON_MAX_BYTES + (1 << 16) < len(big)
    # at the cap, and a well-formed record: read as before
    fake.blobs[fs.status_key("m01")] = st.model_dump_json().encode()
    assert fs.read_status("m01") == st


def test_presign_put_then_fake_put_roundtrip(tmp_path):
    fs, fake = make()
    key = fs.result_json_key("t1", 1)
    url = fs.presign_put(key, 3600)
    fake.put_url(url, b'{"x": 1}')
    assert fake.blobs[key] == b'{"x": 1}'
    assert fake.fetch_url(fs.presign_get(key, 60)) == b'{"x": 1}'
    tar_key = fs.result_tar_key("t1", 1)
    assert fs.fetch_result_tar("t1", 1, tmp_path / "r.tgz") is None
    fake.put_url(fs.presign_put(tar_key, 60), b"TAR")
    assert fs.fetch_result_tar("t1", 1, tmp_path / "r.tgz") == tmp_path / "r.tgz"
    assert (tmp_path / "r.tgz").read_bytes() == b"TAR"


def test_presign_rejects_over_seven_days():
    fs, _ = make()
    with pytest.raises(ValueError):
        fs.presign_get("k", 604801)


def test_state_assignment_decisions_roundtrip():
    fs, fake = make()
    assert fs.read_state() is None
    st = FleetState(spec_digest="d", machines={}, tasks={}, next_machine_index=1,
                    stopped_reason=None)
    fs.write_state(st)
    assert fs.read_state() == st
    a = Assignment(
        seq=1, action="idle", task=None, attempt=None, result_tar_put_url=None,
        result_json_put_url=None, bundle_url="u", command="c", uv_project=".",
        cycles_metric=None, task_timeout_s=None, loop_heartbeat_at=NOW, deadline_at=NOW,
    )
    fs.write_assignment("m01", a)
    assert Assignment.model_validate_json(fake.blobs[fs.assign_key("m01")]) == a
    d1 = Decision(at=NOW, kind="skip", target=None, reason="r", numbers={})
    fs.append_decisions([d1])
    fs.append_decisions([d1, d1])
    lines = fake.blobs[fs.decisions_key()].decode().splitlines()
    assert len(lines) == 3
    assert fs.read_result("t1", 1) is None


def test_live_keys_and_outbox_read():
    fs, fake = make()
    assert fs.live_state_key() == "fleet/run1/live/state.json"
    assert fs.live_outbox_key("t0001", 2) == "fleet/run1/live/out/t0001/2.json"
    assert fs.live_referee_key() == "fleet/run1/live/referee.json"
    assert fs.live_log_key() == "fleet/run1/live/log.jsonl"
    assert fs.live_log_chunk_key(0) == "fleet/run1/live/log/000000.jsonl"
    assert fs.live_log_chunk_key(12) == "fleet/run1/live/log/000012.jsonl"
    assert fs.read_outbox("t0001", 2, None).status == "missing"
    fs.r2.put_bytes(fs.live_outbox_key("t0001", 2), b"{}")
    first = fs.read_outbox("t0001", 2, None)
    assert (first.status, first.data) == ("changed", b"{}") and first.etag
    assert fs.read_outbox("t0001", 2, first.etag).status == "unchanged"


def test_write_live_state_sorted_json_and_server_time():
    fake = FakeS3(now=lambda: 1_800_000_000.0)
    fs = FleetStore(R2Store("https://x.test", "bkt", client=fake), "run1")
    at = fs.write_live_state({"b": 1, "a": 2})
    assert at == datetime(2027, 1, 15, 8, 0, tzinfo=timezone.utc)
    assert fake.blobs[fs.live_state_key()] == b'{"a": 2, "b": 1}'


def test_live_referee_and_no_whole_log_append():
    fs, fake = make()
    fs.write_live_referee("ref")
    assert fake.blobs[fs.live_referee_key()] == b"ref"
    # the live log is mirrored as chunks (live_log_chunk_key); a whole-file read-modify-write
    # append would bring back the traffic the chunks remove (review, fix round 2)
    assert not hasattr(fs, "append_live_log")
