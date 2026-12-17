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
