"""The controller's HTTP API: a real server on an ephemeral localhost port, driven with urllib."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from test_openshift_controller import JID, JID2, make_spec

import lab
from lab.openshift import server as server_mod
from lab.openshift.objects import OcpSettings
from lab.openshift.schedule import Schedule, WindowRange
from lab.openshift.server import make_server
from lab.openshift.state import VolumeStore

TOKEN = "s3cret-token-value"
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)  # outside the 20:00-08:00 window


def sched() -> Schedule:
    from datetime import time

    return Schedule(tz="UTC", ranges=[WindowRange(start=time(20), end=time(8))],
                    gpu_caps={"H100": 4})


@dataclass
class Resp:
    status: int
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


@dataclass
class Rig:
    store: VolumeStore
    base: str
    egress_calls: list[str]

    def req(self, method: str, path: str, data: bytes | None = None, *,
            token: str | None = TOKEN, headers: dict[str, str] | None = None) -> Resp:
        h = dict(headers or {})
        if token is not None:
            h["X-Lab-Token"] = token
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return Resp(resp.status, resp.read())
        except urllib.error.HTTPError as e:
            return Resp(e.code, e.read())

    def get(self, path: str, **kw: Any) -> Resp:
        return self.req("GET", path, **kw)

    def put(self, path: str, data: bytes = b"", **kw: Any) -> Resp:
        return self.req("PUT", path, data, **kw)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    store = VolumeStore(tmp_path)
    calls: list[str] = []

    def fetch(url: str, timeout: float) -> int:
        calls.append(url)
        assert timeout == 10
        return 200

    srv = make_server(store, token=TOKEN, schedule_reader=sched, port=0, host="127.0.0.1",
                      last_tick_reader=lambda: NOW, now=lambda: NOW, egress_fetch=fetch,
                      settings=OcpSettings(namespace="ns", index_url="https://idx.example/simple/"))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield Rig(store, f"http://127.0.0.1:{srv.server_address[1]}", calls)
    finally:
        srv.shutdown()
        srv.server_close()


def spec_bytes(jid: str = JID, **kw: Any) -> bytes:
    return make_spec(jid, **kw).model_dump_json().encode()


def accept(rig: Rig, jid: str = JID) -> None:
    assert rig.put(f"/v1/jobs/{jid}/bundle", b"bundle").status == 204
    assert rig.put(f"/v1/jobs/{jid}/spec", spec_bytes(jid)).status == 201


def test_auth_required_except_healthz(rig: Rig) -> None:
    h = rig.get("/healthz", token=None)
    assert h.status == 200
    assert h.json() == {"ok": True, "lab_version": lab.__version__,
                        "last_tick_at": NOW.isoformat()}
    for path in ["/v1/storage", "/v1/schedule", f"/v1/jobs/{JID}", "/v1/probe/egress"]:
        assert rig.get(path, token=None).status == 401
        assert rig.get(path, token="wrong").status == 401
    assert rig.put(f"/v1/jobs/{JID}/bundle", b"x", token=None).status == 401
    assert rig.store.job_ids() == [] and not (rig.store.root / "jobs" / JID).exists()
    assert rig.egress_calls == []


def test_token_never_echoed(rig: Rig) -> None:
    for r in (rig.get("/v1/storage", token="wrong"), rig.get(f"/v1/jobs/{JID}"),
              rig.get("/nope")):
        assert TOKEN.encode() not in r.body and b"wrong" not in r.body
        assert "error" in r.json()


def test_upload_then_spec_creates_queued_record(rig: Rig) -> None:
    accept(rig)
    r = rig.get(f"/v1/jobs/{JID}")
    assert r.status == 200
    d = r.json()
    assert d["job_id"] == JID and d["state"] == "queued"
    assert d["volume_free_bytes"] == rig.store.free_bytes() or d["volume_free_bytes"] > 0
    assert d["next_window_at"] == "2026-12-02T20:00:00+00:00"
    assert (rig.store.job_dir(JID) / "code.tar.gz").read_bytes() == b"bundle"


def test_spec_without_bundle_412_and_duplicate_409(rig: Rig) -> None:
    assert rig.put(f"/v1/jobs/{JID}/spec", spec_bytes()).status == 412
    accept(rig)
    assert rig.put(f"/v1/jobs/{JID}/spec", spec_bytes()).status == 409
    assert rig.put(f"/v1/jobs/{JID}/bundle", b"other").status == 409
    assert (rig.store.job_dir(JID) / "code.tar.gz").read_bytes() == b"bundle"


def test_spec_validation_and_id_mismatch_400(rig: Rig) -> None:
    rig.put(f"/v1/jobs/{JID}/bundle", b"b")
    r = rig.put(f"/v1/jobs/{JID}/spec", spec_bytes(JID2))
    assert r.status == 400 and "error" in r.json()
    assert rig.put(f"/v1/jobs/{JID}/spec", b'{"job_id": "x"}').status == 400
    assert rig.put(f"/v1/jobs/{JID}/spec", b"not json").status == 400
    assert rig.store.job_ids() == []


def test_unknown_job_404_and_bad_job_id_400(rig: Rig) -> None:
    assert rig.get(f"/v1/jobs/{JID}").status == 404
    for bad in ["nope", "..", "20261202-090000-A1B2C3", "%2e%2e"]:
        assert rig.get(f"/v1/jobs/{bad}").status == 400
        assert rig.put(f"/v1/jobs/{bad}/bundle", b"x").status == 400
    assert rig.get(f"/v1/jobs/{JID}/logs").status == 404


def test_put_without_content_length_411(rig: Rig) -> None:
    import http.client

    host, port = rig.base.removeprefix("http://").split(":")
    c = http.client.HTTPConnection(host, int(port), timeout=10)
    c.putrequest("PUT", f"/v1/jobs/{JID}/bundle")
    c.putheader("X-Lab-Token", TOKEN)
    c.endheaders()
    assert c.getresponse().status == 411
    c.close()


def test_bundle_size_limit_413(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_mod, "MAX_BUNDLE_BYTES", 16)
    assert rig.put(f"/v1/jobs/{JID}/bundle", b"x" * 17).status == 413
    assert not (rig.store.job_dir(JID) / "code.tar.gz").exists()
    assert rig.put(f"/v1/jobs/{JID}/bundle", b"x" * 16).status == 204


def run_files(rig: Rig) -> Path:
    accept(rig)
    d = rig.store.job_dir(JID)
    (d / "run").mkdir()
    (d / "run" / "a.txt").write_bytes(b"hello")
    (d / "run" / "sub").mkdir()
    (d / "run" / "sub" / "b.csv").write_bytes(b"1,2\n")
    (d / "checkpoint").mkdir()
    (d / "checkpoint" / "ck.pt").write_bytes(b"ckpt")
    return d


def test_file_paths_cannot_escape_job_dir(rig: Rig) -> None:
    d = run_files(rig)
    accept(rig, JID2)
    (rig.store.job_dir(JID2) / "run").mkdir()
    (rig.store.job_dir(JID2) / "run" / "a").write_text("other users result")
    outside = rig.store.root / "secret.txt"
    outside.write_text("controller file")
    (d / "run" / "link").symlink_to(outside)
    (d / "run" / "dirlink").symlink_to(rig.store.root)
    for p in ["../x", "%2e%2e/x", "/etc/passwd", "run/../../other/run/a",
              f"run/../../{JID2}/run/a", f"run/%2e%2e/%2e%2e/{JID2}/run/a",
              "run/%2e%2e%2f%2e%2e%2fsecret.txt", "run/link", "run/dirlink/secret.txt",
              "state.json", "spec.json", "code.tar.gz", "run/./a.txt", "run//a.txt",
              "run/a.txt%00", "run\\..\\state.json"]:
        r = rig.get(f"/v1/jobs/{JID}/files/{p}")
        assert r.status in (400, 404), p
        assert b"other users" not in r.body and b"controller file" not in r.body, p
    ok = rig.get(f"/v1/jobs/{JID}/files/run/a.txt")
    assert ok.status == 200 and ok.body == b"hello"
    assert rig.get(f"/v1/jobs/{JID}/files/run/sub/b.csv").body == b"1,2\n"
    assert rig.get(f"/v1/jobs/{JID}/files/checkpoint/ck.pt").body == b"ckpt"
    assert rig.get(f"/v1/jobs/{JID}/files/run/sub").status in (400, 404)


def test_files_exclude_checkpoints_by_default(rig: Rig) -> None:
    d = run_files(rig)
    (d / "run" / "link").symlink_to(rig.store.root / "jobs" / JID / "state.json")  # inside job
    (d / "run" / "evil").symlink_to("/etc/hostname")
    listing = rig.get(f"/v1/jobs/{JID}/files").json()
    assert sorted(f["path"] for f in listing) == ["run/a.txt", "run/sub/b.csv"]
    a = next(f for f in listing if f["path"] == "run/a.txt")
    assert a["bytes"] == 5 and a["sha256"] == hashlib.sha256(b"hello").hexdigest()
    with_ck = rig.get(f"/v1/jobs/{JID}/files?include_checkpoints=1").json()
    assert "checkpoint/ck.pt" in {f["path"] for f in with_ck}
    assert not any(f["path"] == "run/evil" for f in with_ck)


def test_logs_tail_and_metrics_since_step(rig: Rig) -> None:
    d = run_files(rig)
    assert rig.get(f"/v1/jobs/{JID}/logs").json() == {"lines": []}
    (d / "logs.txt").write_text("".join(f"line{i}\n" for i in range(10)))
    assert rig.get(f"/v1/jobs/{JID}/logs?tail=3").json()["lines"] == ["line7", "line8", "line9"]
    assert rig.get(f"/v1/jobs/{JID}/logs?tail=x").status == 400
    rows = [{"name": "loss", "value": 1.0 - i / 10, "step": i} for i in range(5)]
    rows += [{"name": "acc", "value": i / 10, "step": i} for i in range(5)]
    (d / "run" / "metrics.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    pts = rig.get(f"/v1/jobs/{JID}/metrics?since_step=2&names=loss").json()["points"]
    assert [p["step"] for p in pts] == [3, 4] and {p["name"] for p in pts} == {"loss"}
    assert len(rig.get(f"/v1/jobs/{JID}/metrics").json()["points"]) == 10


def test_symlinked_logs_do_not_escape(rig: Rig) -> None:
    d = run_files(rig)
    outside = rig.store.root / "secret.txt"
    outside.write_text("controller file\n")
    (d / "logs.txt").symlink_to(outside)
    assert rig.get(f"/v1/jobs/{JID}/logs").json() == {"lines": []}


def test_schedule_gpus_in_use_and_storage(rig: Rig) -> None:
    accept(rig)
    accept(rig, JID2)
    rec = rig.store.record(JID)
    rec.active_job = "lab-x"  # Pending counts: active_job set, whatever the pod is doing
    rig.store.write_record(rec)
    d = rig.get("/v1/schedule").json()
    assert d["gpus_in_use"] == {"H100": 1}
    assert d["schedule"]["gpu_caps"] == {"H100": 4}
    assert d["open"] is None and d["next_open"] == "2026-12-02T20:00:00+00:00"
    s = rig.get("/v1/storage").json()
    assert s["free_bytes"] > 0 and s["total_bytes"] >= s["free_bytes"]


def test_egress_probe_uses_configured_index(rig: Rig) -> None:
    r = rig.get("/v1/probe/egress").json()
    assert r["index"] is True and rig.egress_calls == ["https://idx.example/simple/"]


def test_egress_probe_failure_is_a_result(tmp_path: Path) -> None:
    def boom(url: str, timeout: float) -> int:
        raise OSError("no route")

    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=lambda: None, port=0,
                      host="127.0.0.1", egress_fetch=boom)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = Rig(VolumeStore(tmp_path), f"http://127.0.0.1:{srv.server_address[1]}", [])
        d = r.get("/v1/probe/egress").json()
        assert d["index"] is False and "pypi.org" in d["detail"] and "no route" in d["detail"]
        assert r.get("/v1/schedule").json() == {"schedule": None}
        assert r.get("/healthz", token=None).json()["last_tick_at"] is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_empty_token_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        make_server(VolumeStore(tmp_path), token="", schedule_reader=lambda: None, port=0)


def test_request_log_omits_headers(rig: Rig, capfd: pytest.CaptureFixture[str]) -> None:
    rig.get("/v1/storage")
    err = capfd.readouterr().err
    assert "GET /v1/storage" in err and TOKEN not in err


def test_large_bundle_streams_intact(rig: Rig) -> None:
    data = os.urandom(3 * server_mod.CHUNK + 12345)
    assert rig.put(f"/v1/jobs/{JID}/bundle", data).status == 204
    got = (rig.store.job_dir(JID) / "code.tar.gz").read_bytes()
    assert hashlib.sha256(got).digest() == hashlib.sha256(data).digest()
    assert [p.name for p in rig.store.job_dir(JID).iterdir()] == ["code.tar.gz"]


def test_overlimit_bundle_leaves_nothing_behind(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_mod, "MAX_BUNDLE_BYTES", 100)
    assert rig.put(f"/v1/jobs/{JID}/bundle", b"x" * 101).status == 413
    d = rig.store.job_dir(JID)
    assert not d.exists() or list(d.iterdir()) == []


def test_midstream_overrun_removes_tmp(tmp_path: Path) -> None:
    store = VolumeStore(tmp_path)

    def chunks() -> Iterator[bytes]:
        yield b"a" * 10
        raise RuntimeError("limit hit")

    with pytest.raises(RuntimeError):
        store.put_bundle_stream(JID, chunks())
    assert list(store.job_dir(JID).iterdir()) == []


def test_failed_write_keeps_previous_bundle_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = VolumeStore(tmp_path)

    def boom(_fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError):
        store.put_bundle(JID, b"data")
    assert list(store.job_dir(JID).iterdir()) == []
    assert store.put_bundle_stream is not None
