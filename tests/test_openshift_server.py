"""The controller's HTTP API: a real server on an ephemeral localhost port, driven with urllib."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import socket
import ssl
import time
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from test_openshift_controller import JID, JID2, make_spec

import lab
from lab.models import GpuRelease, JobState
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


#: A developer's proxy settings would send the localhost requests below (the rig's own, and the
#: real ``_http_reach``) through their proxy: every test here runs without them.
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy",
              "all_proxy", "no_proxy")


@pytest.fixture(autouse=True)
def _no_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    # An indeterminate probe is asked again EGRESS_RETRY_DELAY_S later: no real wait in a test.
    monkeypatch.setattr(server_mod, "EGRESS_RETRY_DELAY_S", 0.0)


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
    #: The lock-host probe (E1): what each host's root answers (a status, or an exception it
    #: raises), and the URLs asked. Never the network: an unlisted host is a test bug.
    host_answers: dict[str, Any] = field(default_factory=dict)
    host_calls: list[str] = field(default_factory=list)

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
        assert timeout == server_mod.EGRESS_TIMEOUT_S
        return 200

    answers: dict[str, Any] = {}
    host_calls: list[str] = []

    def reach(url: str, timeout: float) -> int:
        host_calls.append(url)
        assert timeout == server_mod.HOST_PROBE_TIMEOUT_S
        answer = answers[url]
        if isinstance(answer, list):  # one answer per attempt
            answer = answer.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    srv = make_server(store, token=TOKEN, schedule_reader=sched, port=0, host="127.0.0.1",
                      last_tick_reader=lambda: NOW, now=lambda: NOW, egress_fetch=fetch,
                      host_fetch=reach,
                      settings=OcpSettings(namespace="ns", index_url="https://idx.example/simple/"))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield Rig(store, f"http://127.0.0.1:{srv.server_address[1]}", calls, answers, host_calls)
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
                        "last_tick_at": NOW.isoformat(), "consecutive_failed_ticks": 0,
                        "last_tick_error": None}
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


def test_healthz_requests_not_logged(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    """The readiness probe hits /healthz every few seconds; a line each buried the real log."""
    capsys.readouterr()
    for _ in range(3):
        assert rig.get("/healthz", token=None).status == 200
    assert rig.get("/healthz?probe=1", token=None).status == 200
    assert "healthz" not in capsys.readouterr().err
    assert rig.get("/v1/schedule").status == 200
    assert rig.get("/v1/storage", token="wrong").status == 401
    err = capsys.readouterr().err
    assert '"GET /v1/schedule HTTP/1.1" 200' in err
    assert '"GET /v1/storage HTTP/1.1" 401' in err  # refusals still log
    assert TOKEN not in err and "wrong" not in err


def test_upload_then_spec_creates_queued_record(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rig.store, "free_bytes", lambda: 123456789)
    accept(rig)
    r = rig.get(f"/v1/jobs/{JID}")
    assert r.status == 200
    d = r.json()
    assert d["job_id"] == JID and d["state"] == "queued"
    assert d["volume_free_bytes"] == 123456789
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


def test_egress_probe_without_hosts_answers_as_it_always_did(rig: Rig) -> None:
    """An older laptop asks no hosts: the reply is the old one plus additive fields (which it
    ignores), no ``hosts``, no host asked."""
    assert rig.get("/v1/probe/egress").json() == {
        "index": True, "detail": "https://idx.example/simple/: HTTP 200",
        "definitive": True, "kind": "reached", "attempts": 1}
    assert rig.host_calls == []


def test_egress_probe_asks_each_lock_host_once_and_says_which_answered(rig: Rig) -> None:
    """E1: the hosts a job's uv.lock downloads from, asked from inside the cluster. Any answer
    is the host reached (a mirror's root may be a 404); no answer -- a proxy refusing the
    tunnel, DNS -- is unreachable, with why. The index probe is unchanged beside it."""
    rig.host_answers.update({
        "https://files.pythonhosted.org/": urllib.error.URLError(
            OSError("Tunnel connection failed: 403 Forbidden")),
        "https://pypi.mirror.invalid/": 404,
        "http://pypi.mirror.invalid:8080/": 200,
    })
    q = ("host=https://files.pythonhosted.org&host=https://PYPI.mirror.invalid/"
         "&host=https://pypi.mirror.invalid&host=http://pypi.mirror.invalid:8080")
    r = rig.get(f"/v1/probe/egress?{q}")
    assert r.status == 200
    body = r.json()
    assert (body["index"], body["detail"]) == (True, "https://idx.example/simple/: HTTP 200")
    reached = {"definitive": True, "kind": "reached", "attempts": 1}
    assert body["hosts"] == [
        {"host": "https://files.pythonhosted.org", "reachable": False,
         "detail": "URLError: <urlopen error Tunnel connection failed: 403 Forbidden>",
         "definitive": True, "kind": "proxy_refused", "attempts": 1},
        {"host": "https://pypi.mirror.invalid", "reachable": True, "detail": "HTTP 404",
         **reached},
        {"host": "http://pypi.mirror.invalid:8080", "reachable": True, "detail": "HTTP 200",
         **reached},
    ]
    assert sorted(rig.host_calls) == sorted(rig.host_answers)  # each root once, deduplicated
    assert rig.egress_calls == ["https://idx.example/simple/"]


def test_a_host_probes_failure_is_masked(rig: Rig) -> None:
    secret = "ghp_" + "A1b2C3d4" * 5
    rig.host_answers["https://git.mirror.invalid/"] = OSError(
        f"refused for https://bob:{secret}@git.mirror.invalid/ token={secret}")
    body = rig.get("/v1/probe/egress?host=https://git.mirror.invalid").body
    assert secret.encode() not in body and json.loads(body)["hosts"][0]["reachable"] is False


@pytest.mark.parametrize("host", [
    "ftp://mirror.invalid", "https://bob:pw@mirror.invalid", "https://bob@mirror.invalid",
    "https://mirror.invalid/simple", "https://mirror.invalid/?a=1", "mirror.invalid",
    "https://mirror.invalid:99999", "file:///etc/passwd",
])
def test_egress_probe_asks_only_a_hosts_root(rig: Rig, host: str) -> None:
    """The controller fetches nothing a caller names but a host's root: anything else is 400."""
    from urllib.parse import quote

    r = rig.get(f"/v1/probe/egress?host={quote(host, safe='')}")
    assert r.status == 400 and "invalid host" in r.json()["error"]
    assert rig.host_calls == [] and rig.egress_calls == []


def test_egress_probe_refuses_more_than_ten_hosts(rig: Rig) -> None:
    q = "&".join(f"host=https://h{i}.mirror.invalid" for i in range(11))
    r = rig.get(f"/v1/probe/egress?{q}")
    assert r.status == 400 and "at most 10 hosts" in r.json()["error"]
    assert rig.host_calls == []


def test_http_reach_counts_any_answer_as_the_host_reached() -> None:
    """The real probe against a local server: a 401 is an answer; a closed port is not."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:  # noqa: N802
            seen.append(self.command)
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        assert server_mod._http_reach(f"http://127.0.0.1:{port}/", 5.0) == 401
        assert seen == ["HEAD"]
    finally:
        srv.shutdown()
        srv.server_close()
    with socket.socket() as sock:  # bound, never listening: refused, and no one can take it
        sock.bind(("127.0.0.1", 0))
        closed = sock.getsockname()[1]
        with pytest.raises(OSError) as err:
            server_mod._http_reach(f"http://127.0.0.1:{closed}/", 5.0)
    assert server_mod.probe_failure(err.value) == (True, "refused")


def _local_server(status: int, headers: dict[str, str] | None = None) -> Any:
    """A localhost server answering every HEAD/GET with ``status`` (and ``headers``)."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            self.send_response(status)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_HEAD = _answer  # noqa: N815
        do_GET = _answer  # noqa: N815

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_http_reach_does_not_follow_a_redirect() -> None:
    """Item 2: any HTTP answer from the host itself is the host reached -- a 301 pointing at
    somewhere unreachable used to be judged by its target (``Connection refused``)."""
    with socket.socket() as dead:  # the redirect's target: refused
        dead.bind(("127.0.0.1", 0))
        target = f"http://127.0.0.1:{dead.getsockname()[1]}/sso"
        srv = _local_server(301, {"Location": target})
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/"
            assert server_mod._http_reach(url, 5.0) == 301
            assert server_mod._http_get_status(url, 5.0) == 301  # the index probe: not followed
        finally:
            srv.shutdown()
            srv.server_close()


def test_http_probes_ignore_a_proxy_only_when_the_environment_has_none(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The probe goes through the pod's proxy settings, read when it runs (the controller's own
    proxy is the cluster's egress path) -- so a test's localhost probe must clear them, as the
    autouse fixture does: with a dead proxy set, the same localhost request fails."""
    srv = _local_server(204)
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/"
        assert server_mod._http_reach(url, 5.0) == 204
        with socket.socket() as dead:
            dead.bind(("127.0.0.1", 0))
            monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{dead.getsockname()[1]}")
            with pytest.raises(OSError):
                server_mod._http_reach(url, 5.0)
    finally:
        srv.shutdown()
        srv.server_close()


def _gai(code: int) -> socket.gaierror:
    return socket.gaierror(code, "name resolution")


@pytest.mark.parametrize(("exc", "want"), [
    (urllib.error.URLError(_gai(socket.EAI_NONAME)), (True, "dns")),
    (urllib.error.URLError(_gai(getattr(socket, "EAI_NODATA", socket.EAI_NONAME))),
     (True, "dns")),
    (urllib.error.URLError(_gai(socket.EAI_AGAIN)), (False, "dns_temporary")),
    (urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
     (True, "refused")),
    (ConnectionRefusedError(111, "Connection refused"), (True, "refused")),
    (urllib.error.URLError(OSError("Tunnel connection failed: 403 Forbidden")),
     (True, "proxy_refused")),
    (urllib.error.URLError(OSError("Tunnel connection failed: 407 Proxy Authentication "
                                   "Required")), (True, "proxy_refused")),
    (urllib.error.URLError(OSError("Tunnel connection failed: 502 Bad Gateway")),
     (False, "proxy_error")),
    (urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed")),
     (True, "tls")),
    (urllib.error.URLError(ssl.SSLError(1, "unexpected eof")), (False, "tls_error")),
    (TimeoutError("timed out"), (False, "timeout")),
    (urllib.error.URLError(TimeoutError("timed out")), (False, "timeout")),
    (socket.timeout("timed out"), (False, "timeout")),
    (ConnectionResetError(104, "reset"), (False, "reset")),
    (http.client.RemoteDisconnected("closed"), (False, "reset")),
    (urllib.error.URLError(OSError(113, "No route to host")), (False, "unreachable")),
    (urllib.error.URLError(OSError(101, "Network is unreachable")), (False, "unreachable")),
    (urllib.error.URLError("unknown url type"), (False, "unclassified")),
    (ValueError("odd"), (False, "unclassified")),
])
def test_probe_failures_are_classified(exc: BaseException, want: tuple[bool, str]) -> None:
    """Item 1: definitive -- NXDOMAIN/no-data (never EAI_AGAIN), refused, the proxy's CONNECT
    refused (403/407), a certificate that does not verify; everything else is not."""
    assert server_mod.probe_failure(exc) == want


@pytest.mark.parametrize(("status", "want"), [
    (200, (True, True, "reached")), (301, (True, True, "reached")),
    (401, (False, True, "http_denied")), (403, (False, True, "http_denied")),
    (404, (False, True, "http_not_found")), (407, (False, True, "proxy_refused")),
    (429, (False, False, "http_error")), (500, (False, False, "http_error")),
    (503, (False, False, "http_error")), (400, (False, False, "http_error")),
])
def test_the_index_probe_judges_its_status(status: int, want: tuple[bool, bool, str]) -> None:
    assert server_mod._index_verdict(status) == want


def test_an_indeterminate_host_is_asked_once_more_and_a_definitive_one_never(rig: Rig) -> None:
    """Item 1: a timeout is asked again (here it then answers: reached, two attempts); one that
    times out twice is reported indeterminate after both; a refusal is never asked twice."""
    refused = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
    timeout = urllib.error.URLError(TimeoutError("timed out"))
    rig.host_answers.update({
        "https://a.mirror.invalid/": [timeout, 200],
        "https://b.mirror.invalid/": [timeout, TimeoutError("timed out")],
        "https://c.mirror.invalid/": [refused],
        "https://d.mirror.invalid/": [urllib.error.HTTPError("u", 407, "Proxy Auth", None, None)],
    })
    q = "&".join(f"host=https://{x}.mirror.invalid" for x in "abcd")
    hosts = {h["host"]: h for h in rig.get(f"/v1/probe/egress?{q}").json()["hosts"]}
    a, b, c, d = (hosts[f"https://{x}.mirror.invalid"] for x in "abcd")
    assert (a["reachable"], a["kind"], a["attempts"]) == (True, "reached", 2)
    assert (b["reachable"], b["definitive"], b["kind"], b["attempts"]) == (
        False, False, "timeout", 2)
    assert (c["reachable"], c["definitive"], c["kind"], c["attempts"]) == (
        False, True, "refused", 1)
    assert (d["reachable"], d["definitive"], d["kind"]) == (False, True, "proxy_refused")
    assert sorted(rig.host_calls) == sorted(["https://a.mirror.invalid/"] * 2
                                            + ["https://b.mirror.invalid/"] * 2
                                            + ["https://c.mirror.invalid/",
                                               "https://d.mirror.invalid/"])


def test_the_retry_waits_and_stays_inside_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second attempt starts EGRESS_RETRY_DELAY_S after the first, with no more time than the
    bound leaves; none at all when less than a second is left."""
    monkeypatch.setattr(server_mod, "EGRESS_RETRY_DELAY_S", 2.0)
    clock = [100.0]
    slept: list[float] = []
    monkeypatch.setattr(server_mod.time, "monotonic", lambda: clock[0])

    def sleep(s: float) -> None:
        slept.append(s)
        clock[0] += s

    monkeypatch.setattr(server_mod.time, "sleep", sleep)
    timeouts: list[float] = []

    def once(timeout: float) -> dict[str, Any]:
        timeouts.append(timeout)
        clock[0] += timeout  # it times out
        return {"reachable": False, "definitive": False, "kind": "timeout"}

    out = server_mod._retried(once, "reachable", 10.0, 100.0 + 20.0, [0])
    assert (out["attempts"], slept, timeouts) == (2, [2.0], [10.0, 8.0])
    timeouts.clear()
    clock[0] = 100.0
    out = server_mod._retried(once, "reachable", 10.0, 100.0 + 12.5, [0])
    assert (out["attempts"], timeouts) == (1, [10.0])  # 0.5 s left after the delay: no retry


def test_the_index_probe_is_classified_and_retried(tmp_path: Path) -> None:
    answers: list[Any] = [urllib.error.HTTPError("u", 503, "busy", None, None), 200]
    asked: list[str] = []

    def fetch(url: str, timeout: float) -> int:
        asked.append(url)
        a = answers.pop(0)
        if isinstance(a, BaseException):
            raise a
        return int(a)

    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=lambda: None, port=0,
                      host="127.0.0.1", egress_fetch=fetch)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = Rig(VolumeStore(tmp_path), f"http://127.0.0.1:{srv.server_address[1]}", [])
        d = r.get("/v1/probe/egress").json()
        assert (d["index"], d["kind"], d["attempts"], len(asked)) == (True, "reached", 2, 2)
        answers[:] = [404]
        d = r.get("/v1/probe/egress").json()
        assert (d["index"], d["definitive"], d["kind"], d["attempts"]) == (
            False, True, "http_not_found", 1)
        assert d["detail"] == "https://pypi.org/simple/: HTTP 404"
    finally:
        srv.shutdown()
        srv.server_close()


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


def test_healthz_carries_tick_stats(tmp_path: Path) -> None:
    stats = {"last_tick_duration_s": 1.5, "max_tick_duration_s": 4.0, "peak_rss_bytes": 123}
    for reader, expect in ((lambda: stats, stats), (None, {})):
        kw: dict[str, Any] = {} if reader is None else {"tick_stats_reader": reader}
        srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=lambda: None,
                          port=0, host="127.0.0.1", **kw)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            r = Rig(VolumeStore(tmp_path), f"http://127.0.0.1:{srv.server_address[1]}", [])
            h = r.get("/healthz", token=None)
            assert h.status == 200
            body = h.json()
            assert {k: body.get(k) for k in stats} == (stats if expect else {k: None for k in stats})
            assert expect or set(body) == {"ok", "lab_version", "last_tick_at",
                                           "consecutive_failed_ticks", "last_tick_error"}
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


def test_failed_write_leaves_no_partial_bundle(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = VolumeStore(tmp_path)

    def boom(_fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError):
        store.put_bundle(JID, b"data")
    assert list(store.job_dir(JID).iterdir()) == []
    assert not (store.job_dir(JID) / "code.tar.gz").exists()


def raw(rig: Rig, head: bytes, body: bytes = b"", *, wait: float = 0) -> bytes:
    host, port = rig.base.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=10) as c:
        c.sendall(head + body)
        if wait:
            time.sleep(wait)
        c.settimeout(5)
        out = b""
        try:
            while chunk := c.recv(65536):
                out += chunk
        except TimeoutError:
            pass
        return out


def put_head(length: int | None, extra: str = "") -> bytes:
    cl = f"Content-Length: {length}\r\n" if length is not None else ""
    return (f"PUT /v1/jobs/{JID}/bundle HTTP/1.1\r\nHost: x\r\nX-Lab-Token: {TOKEN}\r\n"
            f"{cl}{extra}\r\n").encode()


@pytest.fixture
def quick_rig(tmp_path: Path) -> Iterator[Rig]:
    store = VolumeStore(tmp_path)
    srv = make_server(store, token=TOKEN, schedule_reader=lambda: 1 / 0, port=0,
                      host="127.0.0.1", request_timeout=1.0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield Rig(store, f"http://127.0.0.1:{srv.server_address[1]}", [])
    finally:
        srv.shutdown()
        srv.server_close()


def test_stalled_upload_times_out_and_leaves_no_tmp(quick_rig: Rig) -> None:
    t0 = time.monotonic()
    out = raw(quick_rig, put_head(1000), b"x" * 10)  # declares 1000 bytes, sends 10, stops
    assert time.monotonic() - t0 < 5 and b"204" not in out
    d = quick_rig.store.job_dir(JID)
    assert not d.exists() or list(d.iterdir()) == []


def test_idle_connection_is_dropped(quick_rig: Rig) -> None:
    t0 = time.monotonic()
    assert raw(quick_rig, b"") == b""  # connects, sends nothing: the server hangs up
    assert time.monotonic() - t0 < 5


def test_forced_500_logs_type_not_token(quick_rig: Rig, capfd: pytest.CaptureFixture[str],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    # A schedule that cannot be read is no longer a 500 (F19): the job listing is forced to fail.
    monkeypatch.setattr(quick_rig.store, "job_ids", lambda: 1 / 0)
    r = quick_rig.get("/v1/jobs")
    assert r.status == 500 and r.json() == {"error": "internal error"}
    err = capfd.readouterr().err
    assert "ZeroDivisionError" in err and "Traceback" in err and TOKEN not in err


def test_fifo_in_run_is_refused_not_opened(rig: Rig) -> None:
    d = run_files(rig)
    os.mkfifo(d / "run" / "pipe")
    t0 = time.monotonic()
    assert rig.get(f"/v1/jobs/{JID}/files/run/pipe").status in (400, 404)
    assert time.monotonic() - t0 < 5
    assert "run/pipe" not in {f["path"] for f in rig.get(f"/v1/jobs/{JID}/files").json()}


def test_egress_detail_strips_userinfo(tmp_path: Path) -> None:
    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=lambda: None, port=0,
                      host="127.0.0.1", egress_fetch=lambda u, t: 200,
                      settings=OcpSettings(namespace="n", index_url="https://bob:pw123@idx.example/s/"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = Rig(VolumeStore(tmp_path), f"http://127.0.0.1:{srv.server_address[1]}", [])
        body = r.get("/v1/probe/egress").body
        assert b"pw123" not in body and b"bob" not in body and b"idx.example" in body
    finally:
        srv.shutdown()
        srv.server_close()


def test_chunked_transfer_encoding_411(rig: Rig) -> None:
    out = raw(rig, put_head(None, "Transfer-Encoding: chunked\r\n"), b"5\r\nhello\r\n0\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 411")
    out = raw(rig, put_head(5, "Transfer-Encoding: chunked\r\n"), b"hello")
    assert out.startswith(b"HTTP/1.1 411")
    assert not (rig.store.job_dir(JID) / "code.tar.gz").exists()


def test_content_length_shorter_than_body_stores_only_declared(rig: Rig) -> None:
    out = raw(rig, put_head(5), b"0123456789")
    assert out.startswith(b"HTTP/1.1 204")
    assert (rig.store.job_dir(JID) / "code.tar.gz").read_bytes() == b"01234"


# ------------------------------------------------------------------ job list / delete (gc)


def _set_state(rig: Rig, jid: str, state: JobState) -> None:
    rec = rig.store.record(jid).model_copy(update={"state": state, "terminal_at": NOW})
    rig.store.write_record(rec)


def test_list_jobs_reports_state_terminal_at_and_bytes(rig: Rig) -> None:
    accept(rig, JID)
    accept(rig, JID2)
    _set_state(rig, JID, JobState.succeeded)
    (rig.store.job_dir(JID) / "run").mkdir()
    (rig.store.job_dir(JID) / "run" / "big.bin").write_bytes(b"x" * 1000)
    assert rig.get("/v1/jobs", token=None).status == 401
    assert rig.get("/v1/jobs?sizes=1", token=None).status == 401
    rows = {r["job_id"]: r for r in rig.get("/v1/jobs?sizes=1").json()}
    assert set(rows) == {JID, JID2}
    assert rows[JID]["state"] == "succeeded" and rows[JID]["terminal_at"] == NOW.isoformat()
    assert rows[JID]["bytes"] >= 1000
    assert rows[JID2]["state"] == "queued" and rows[JID2]["terminal_at"] is None


def test_list_jobs_without_sizes_never_walks_a_job_dir(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F6 (live): sizing every job directory -- its venv included, ~5,400 entries each on EFS --
    took the listing past 60 s with 26 jobs, so the live test's precheck and `lab openshift gc`
    both timed out. The plain listing reads each job's record and nothing else."""
    accept(rig, JID)
    accept(rig, JID2)
    _set_state(rig, JID, JobState.succeeded)
    (rig.store.job_dir(JID) / "run").mkdir()
    (rig.store.job_dir(JID) / "run" / "big.bin").write_bytes(b"x" * 1000)
    walked: list[Any] = []

    def no_walk(*a: Any, **k: Any) -> Any:
        walked.append(a)
        raise AssertionError("the plain listing sized a job directory")

    monkeypatch.setattr(server_mod, "_job_bytes", no_walk)
    monkeypatch.setattr(server_mod.os, "walk", no_walk)
    for path in ("/v1/jobs", "/v1/jobs?sizes=0"):
        r = rig.get(path)
        assert r.status == 200, r.body
        rows = {row["job_id"]: row for row in r.json()}
        assert set(rows) == {JID, JID2}
        assert rows[JID]["state"] == "succeeded" and rows[JID]["terminal_at"] == NOW.isoformat()
        assert all(row["bytes"] is None for row in rows.values())
    assert walked == []


def test_list_jobs_with_sizes_sizes_only_terminal_jobs_and_skips_venv_and_code(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``?sizes=1`` (`lab openshift gc`) sizes the gc candidates only -- finished jobs -- and
    leaves out ``venv/`` and ``code/``, which the controller removes when a job finishes (F7)."""
    accept(rig, JID)
    accept(rig, JID2)
    _set_state(rig, JID, JobState.succeeded)
    for jid in (JID, JID2):
        d = rig.store.job_dir(jid)
        (d / "run").mkdir()
        (d / "run" / "big.bin").write_bytes(b"x" * 1000)
        for sub in ("venv/lib", "code"):
            (d / sub).mkdir(parents=True)
            (d / sub / "f.bin").write_bytes(b"y" * 100_000)
    sized: list[str] = []
    real = server_mod._job_bytes

    def counting(job_dir: Path) -> int | None:
        sized.append(job_dir.name)
        return real(job_dir)

    monkeypatch.setattr(server_mod, "_job_bytes", counting)
    rows = {r["job_id"]: r for r in rig.get("/v1/jobs?sizes=1").json()}
    assert sized == [JID]  # the running job is never walked
    assert 1000 <= rows[JID]["bytes"] < 100_000
    assert rows[JID2]["bytes"] is None


def test_delete_removes_a_terminal_job_only(rig: Rig) -> None:
    accept(rig, JID)
    accept(rig, JID2)
    _set_state(rig, JID, JobState.failed)
    assert rig.req("DELETE", f"/v1/jobs/{JID}", token=None).status == 401
    assert rig.req("DELETE", f"/v1/jobs/{JID}", token="wrong").status == 401
    assert rig.req("DELETE", f"/v1/jobs/{JID2}").status == 409  # queued: never removed
    assert rig.store.job_dir(JID2).exists()
    assert rig.req("DELETE", "/v1/jobs/20261202-000000-ffffff").status == 404
    assert rig.req("DELETE", f"/v1/jobs/{JID}").status == 204
    assert not rig.store.job_dir(JID).exists()
    assert rig.req("DELETE", f"/v1/jobs/{JID}").status == 404
    assert rig.req("DELETE", "/v1/storage").status == 404


def test_delete_that_cannot_finish_is_500_and_keeps_the_job(rig: Rig) -> None:
    accept(rig, JID)
    _set_state(rig, JID, JobState.succeeded)
    stuck = rig.store.job_dir(JID) / "run" / "sub"
    stuck.mkdir(parents=True)
    (stuck / "f").write_text("x")
    stuck.chmod(0o500)  # another UID's files: entries cannot be unlinked
    try:
        if os.access(stuck, os.W_OK):
            pytest.skip("running with privileges that ignore directory permissions")
        r = rig.req("DELETE", f"/v1/jobs/{JID}")
        assert r.status == 500 and "kept" in r.json()["error"]
        assert (rig.store.job_dir(JID) / "state.json").is_file()  # still listed, retryable
        assert JID in rig.store.job_ids()
    finally:
        stuck.chmod(0o700)
    assert rig.req("DELETE", f"/v1/jobs/{JID}").status == 204
    assert not rig.store.job_dir(JID).exists()


# ------------------------------------------------------------------ C1: gc proves ownership


def test_list_jobs_names_each_jobs_owner_from_its_spec(rig: Rig) -> None:
    """C1: `lab openshift gc` may delete only this job store's jobs, so the listing says whose
    each one is (the spec's ``runs_dir_hash`` and ``project``); ``null`` when it cannot tell."""
    accept(rig, JID)
    accept(rig, JID2)
    (rig.store.job_dir(JID2) / "spec.json").write_text("{not json")
    rows = {r["job_id"]: r for r in rig.get("/v1/jobs").json()}
    assert rows[JID]["runs_dir_hash"] == "abcd1234abcd1234"
    assert rows[JID]["project"] == "myproj"
    assert rows[JID2]["runs_dir_hash"] is None and rows[JID2]["project"] is None


def test_delete_refuses_a_terminal_job_whose_gpu_release_is_unconfirmed(rig: Rig) -> None:
    """C1: a finished job whose segment's GPUs are not confirmed released keeps ``active_job``
    (the controller retries the release every tick): its directory -- the segment's evidence and
    the pod's mount -- is never removed under it."""
    accept(rig, JID)
    rec = rig.store.record(JID).model_copy(update={
        "state": JobState.cancelled, "terminal_at": NOW, "active_job": "lab-x-s1"})
    rig.store.write_record(rec)
    r = rig.req("DELETE", f"/v1/jobs/{JID}")
    assert r.status == 409 and "not confirmed" in r.json()["error"]
    assert (rig.store.job_dir(JID) / "state.json").is_file()
    rig.store.write_record(rec.model_copy(update={"active_job": None}))
    assert rig.req("DELETE", f"/v1/jobs/{JID}").status == 204


def test_delete_refuses_a_job_let_go_with_its_release_unconfirmed(rig: Rig) -> None:
    """S-1: a segment whose delete was refused is let go once its Job is finished with no live
    pod (``active_job`` cleared), but its release is still unconfirmed and the controller retries
    it every tick from this record: removing the directory would end the retries and leave the
    lingering Job with no state. Refused until the release confirms -- and the refusal says when
    that will be, and what fixes it sooner (a 409 with no way out reads as stuck for good)."""
    accept(rig, JID)
    let_go = GpuRelease(segment=1, at=NOW, outcome="failed", detail="delete refused; the Job is "
                        "finished (succeeded) with no pod pending or running, so its GPUs are free")
    rec = rig.store.record(JID).model_copy(update={
        "state": JobState.succeeded, "terminal_at": NOW, "segments": 1, "active_job": None,
        "gpu_release": [let_go]})
    rig.store.write_record(rec)
    r = rig.req("DELETE", f"/v1/jobs/{JID}")
    assert r.status == 409 and "not confirmed" in r.json()["error"]
    error = r.json()["error"]
    assert "once its Job is gone (its TTL, about an hour" in error
    assert "re-run `lab openshift setup`" in error
    assert (rig.store.job_dir(JID) / "state.json").is_file()
    rig.store.write_record(rec.model_copy(update={
        "gpu_release": [let_go.model_copy(update={"outcome": "confirmed"})]}))
    assert rig.req("DELETE", f"/v1/jobs/{JID}").status == 204


# ------------------------------------------------------------------ I2: a stalled controller


def _health_rig(tmp_path: Path, clock: list[datetime], ticked: list[datetime | None],
                health: list[tuple[int, str | None]] | None = None,
                ca_missing: list[str | None] | None = None) -> Any:
    failing = health if health is not None else [(0, None)]
    ca = ca_missing if ca_missing is not None else [None]
    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=sched, port=0,
                      host="127.0.0.1", last_tick_reader=lambda: ticked[0],
                      tick_health_reader=lambda: failing[0],
                      now=lambda: clock[0], tick_interval_s=30.0,
                      ca_bundle_reader=lambda: ca[0])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _healthz(srv: Any) -> Resp:
    r = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/healthz")
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return Resp(resp.status, resp.read())
    except urllib.error.HTTPError as e:
        return Resp(e.code, e.read())


def test_healthz_is_503_when_the_tick_is_stale(tmp_path: Path) -> None:
    """I2: a controller whose tick loop has stalled (a hung call, a stuck volume) still served a
    200 /healthz, so nothing restarted it. Ten intervals without a completed tick is a 503,
    which the Deployment's liveness probe acts on."""
    clock, ticked = [NOW], [NOW]
    srv = _health_rig(tmp_path, clock, ticked)
    try:
        assert _healthz(srv).status == 200
        clock[0] = NOW + timedelta(seconds=299)
        assert _healthz(srv).status == 200
        clock[0] = NOW + timedelta(seconds=301)
        r = _healthz(srv)
        assert r.status == 503
        body = r.json()
        assert body["ok"] is False and body["reason"] == "tick stale"
        assert body["last_tick_at"] == NOW.isoformat()
    finally:
        srv.shutdown()
        srv.server_close()


def test_healthz_before_the_first_tick_gets_a_startup_allowance(tmp_path: Path) -> None:
    clock, ticked = [NOW], [None]
    srv = _health_rig(tmp_path, clock, ticked)
    try:
        assert _healthz(srv).status == 200
        clock[0] = NOW + timedelta(minutes=4, seconds=59)
        assert _healthz(srv).status == 200
        clock[0] = NOW + timedelta(minutes=5, seconds=1)
        r = _healthz(srv)
        assert r.status == 503 and r.json()["last_tick_at"] is None
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------ F16: ticks that keep failing

PROXY_ERROR = ("schedule unreadable: nothing started or stopped this tick: no answer: ('Unable "
               "to connect to proxy', OSError('Tunnel connection failed: 403 Forbidden'))")


def test_healthz_reports_failing_ticks_and_stays_200(tmp_path: Path) -> None:
    """F16: ticks that complete but cannot read the schedule kept /healthz a bare 200. The body
    now says how many in a row failed and why -- still 200: the liveness probe must not restart
    a controller for a fault outside it (a proxy, the API server) that a restart cannot fix."""
    clock, ticked, health = [NOW], [NOW], [(0, None)]
    srv = _health_rig(tmp_path, clock, ticked, health)
    try:
        body = _healthz(srv).json()
        assert body["consecutive_failed_ticks"] == 0 and body["last_tick_error"] is None
        health[0] = (40, PROXY_ERROR)
        r = _healthz(srv)
        assert r.status == 200 and r.json()["ok"] is True
        assert r.json()["consecutive_failed_ticks"] == 40
        assert r.json()["last_tick_error"] == PROXY_ERROR
        clock[0] = NOW + timedelta(seconds=301)  # only a stale tick is a 503; the body says both
        r = _healthz(srv)
        assert r.status == 503 and r.json()["reason"] == "tick stale"
        assert r.json()["consecutive_failed_ticks"] == 40
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_jobs_record_carries_the_controllers_failing_ticks(tmp_path: Path) -> None:
    """`lab status` reads the job's record anyway: the failing ticks ride on it (no extra round
    trip), as controller_last_tick_at does."""
    clock, ticked, health = [NOW], [NOW], [(3, PROXY_ERROR)]
    store = VolumeStore(tmp_path)
    srv = _health_rig(tmp_path, clock, ticked, health)
    try:
        r = Rig(store, f"http://127.0.0.1:{srv.server_address[1]}", [])
        accept(r)
        d = r.get(f"/v1/jobs/{JID}").json()
        assert d["controller_last_tick_at"] == NOW.isoformat()
        assert d["controller_consecutive_failed_ticks"] == 3
        assert d["controller_last_tick_error"] == PROXY_ERROR
        health[0] = (0, None)
        d = r.get(f"/v1/jobs/{JID}").json()
        assert d["controller_consecutive_failed_ticks"] == 0
        assert d["controller_last_tick_error"] is None
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------ F19: an unreadable schedule

BAD_SCHEDULE_TICK = ("schedule unreadable: nothing started or stopped this tick: ValueError: bad "
                     "window item '25:99-nonsense'")


def _bad_schedule_rig(tmp_path: Path, exc: Exception,
                      health: tuple[int, str | None] = (3, BAD_SCHEDULE_TICK)) -> Any:
    def reader() -> Schedule | None:
        raise exc

    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=reader, port=0,
                      host="127.0.0.1", last_tick_reader=lambda: NOW,
                      tick_health_reader=lambda: health, now=lambda: NOW)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.mark.parametrize("exc", [
    ValueError("bad window item '25:99-nonsense'"),
    pytest.param("kube", id="KubeError"),
], ids=["ValueError", "KubeError"])
def test_an_unreadable_schedule_is_unknown_never_a_500(tmp_path: Path, exc: Any) -> None:
    """F19 (live): `lab-schedule` patched to nonsense made every job's record a 500 (the schedule
    parse escaped `_next_window`), so `lab status` said "the controller is unavailable" and never
    showed the failing ticks that name the cause. The record is a 200 with `next_window_at` null
    and the controller's failing-tick fields; `/v1/schedule` says the schedule is unknown, and
    why, instead of a 500 too."""
    from lab.openshift.kube import KubeError

    if exc == "kube":
        exc = KubeError(None, "no answer: ('Unable to connect to proxy', ...)")
    store = VolumeStore(tmp_path)
    srv = _bad_schedule_rig(tmp_path, exc)
    try:
        r = Rig(store, f"http://127.0.0.1:{srv.server_address[1]}", [])
        accept(r)
        got = r.get(f"/v1/jobs/{JID}")
        assert got.status == 200, got.body
        d = got.json()
        assert d["next_window_at"] is None and d["state"] == "queued" and d["job_id"] == JID
        assert d["controller_consecutive_failed_ticks"] == 3
        assert d["controller_last_tick_error"] == BAD_SCHEDULE_TICK
        assert d["controller_last_tick_at"] == NOW.isoformat()
        sch = r.get("/v1/schedule")
        assert sch.status == 200, sch.body
        body = sch.json()
        assert body["schedule"] is None and body["open"] is None and body["next_open"] is None
        assert body["gpus_in_use"] == {}
        assert body["schedule_error"].startswith("schedule unreadable: ")
        assert ("25:99-nonsense" if isinstance(exc, ValueError) else "Unable to connect") in \
            body["schedule_error"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_an_unreadable_schedules_error_is_masked_and_capped(tmp_path: Path) -> None:
    """The ConfigMap's text is whatever someone typed into it: masked (FR-J1), at most 300."""
    secret = "hunter2-" + "Zx9" * 20
    srv = _bad_schedule_rig(tmp_path, ValueError(f"bad item 'password={secret}' " + "x" * 600))
    try:
        r = Rig(VolumeStore(tmp_path), f"http://127.0.0.1:{srv.server_address[1]}", [])
        err = r.get("/v1/schedule").json()["schedule_error"]
        assert secret not in err and len(err) <= server_mod.SCHEDULE_ERROR_MAX
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------ I6: metrics in pages


def _big_metrics(d: Path, n: int, *, resumed_at: int | None = None) -> list[tuple[str, int]]:
    """``n`` steps of two series; with ``resumed_at`` the run is "resumed" from that step after
    the first ``n`` (steps go backwards in file order, as after a pause). Returns (name, step)
    of every line in file order."""
    lines, order = [], []
    steps = list(range(n)) + (list(range(resumed_at, n + 50)) if resumed_at is not None else [])
    for i in steps:
        for name in ("loss", "acc"):
            lines.append(json.dumps({"name": name, "value": i / 7, "step": i}) + "\n")
            order.append((name, i))
    (d / "run" / "metrics.jsonl").write_text("".join(lines))
    return order


def test_metrics_are_served_in_bounded_pages_never_the_whole_file(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I6: the route built every point of the file in memory -- a large metrics file could take
    the controller (512 MiB) down. A page holds at most ``max_points`` (default 5000, at most
    20000) and says how to get the next one."""
    d = run_files(rig)
    order = _big_metrics(d, 15_000)  # 30,000 points
    import lab.metrics

    def whole(*a: Any, **k: Any) -> Any:
        raise AssertionError("the route read the whole file")

    assert not hasattr(server_mod, "read_points")
    monkeypatch.setattr(lab.metrics, "read_points", whole)
    monkeypatch.setattr(lab.metrics, "iter_points", whole)
    page = rig.get(f"/v1/jobs/{JID}/metrics").json()
    assert len(page["points"]) == 5000 and page["truncated"] is True
    assert page["next_since_step"] == 2499 and isinstance(page["next_offset"], int)
    big = rig.get(f"/v1/jobs/{JID}/metrics?max_points=50000").json()
    assert len(big["points"]) == 20000 and big["truncated"] is True  # the hard cap
    got: list[tuple[str, int]] = []
    offset, pages = 0, 0
    while True:
        page = rig.get(f"/v1/jobs/{JID}/metrics?max_points=7000&offset={offset}").json()
        pages += 1
        got += [(p["name"], p["step"]) for p in page["points"]]
        if not page["truncated"]:
            break
        offset = page["next_offset"]
    assert got == order and pages == 5
    tail = rig.get(f"/v1/jobs/{JID}/metrics?since_step=14990&names=loss").json()
    assert [p["step"] for p in tail["points"]] == list(range(14991, 15000))
    assert tail["truncated"] is False and tail.get("next_offset") is None


def test_a_metrics_page_never_consumes_a_half_written_line(rig: Rig) -> None:
    d = run_files(rig)
    f = d / "run" / "metrics.jsonl"
    f.write_text(json.dumps({"name": "loss", "value": 1, "step": 1}) + "\n"
                 + json.dumps({"name": "loss", "value": 2, "step": 2}) + "\n"
                 + '{"name": "loss", "val')  # the writer is mid-line
    page = rig.get(f"/v1/jobs/{JID}/metrics?max_points=1").json()
    assert [p["step"] for p in page["points"]] == [1] and page["truncated"] is True
    page = rig.get(f"/v1/jobs/{JID}/metrics?max_points=5&offset={page['next_offset']}").json()
    assert [p["step"] for p in page["points"]] == [2] and page["truncated"] is False
    with f.open("a") as fh:
        fh.write('ue": 3, "step": 3}\n')
    # the next poll from where it stopped sees the finished line
    end = len(f.read_bytes()) - len('{"name": "loss", "value": 3, "step": 3}\n')
    page = rig.get(f"/v1/jobs/{JID}/metrics?offset={end}").json()
    assert [p["step"] for p in page["points"]] == [3]


def test_metrics_pages_are_exact_when_a_resumed_run_logs_steps_again(rig: Rig) -> None:
    """A job resumed from its checkpoint logs some steps a second time, later in the file: pages
    that followed ``since_step`` alone would skip them; following ``next_offset`` keeps every
    line once."""
    d = run_files(rig)
    order = _big_metrics(d, 300, resumed_at=280)  # steps 0..299, then 280..349 again
    got: list[tuple[str, int]] = []
    offset = 0
    while True:
        page = rig.get(f"/v1/jobs/{JID}/metrics?max_points=64&offset={offset}").json()
        got += [(p["name"], p["step"]) for p in page["points"]]
        if not page["truncated"]:
            break
        offset = page["next_offset"]
    assert got == order and got.count(("loss", 290)) == 2


def test_list_jobs_reports_each_active_segments_fixed_close(rig: Rig) -> None:
    """M3: `window set` names the running segments whose close is later than the new one."""
    accept(rig, JID)
    accept(rig, JID2)
    close = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
    rec = rig.store.record(JID).model_copy(update={
        "state": JobState.running, "active_job": "lab-x-s1", "active_close_at": close})
    rig.store.write_record(rec)
    rows = {r["job_id"]: r for r in rig.get("/v1/jobs").json()}
    assert rows[JID]["active_close_at"] == close.isoformat()
    assert rows[JID2]["active_close_at"] is None


def test_list_jobs_with_records_carries_each_jobs_own_record(rig: Rig) -> None:
    """S-4: `lab wait` reads every job of a refresh from one listing. With ``records=1`` each
    row carries exactly what ``GET /v1/jobs/{id}`` answers for that job (the record plus the
    controller's facts: free space, next window, tick health); without it the rows are the
    summary they always were. A record that cannot be read leaves its job out of the listing,
    for the job's own read to report as it does."""
    accept(rig, JID)
    accept(rig, JID2)
    close = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)
    rig.store.write_record(rig.store.record(JID).model_copy(update={
        "state": JobState.running, "segments": 1, "active_job": "lab-x-s1",
        "active_close_at": close, "started_at": NOW}))
    rows = {r["job_id"]: r for r in rig.get("/v1/jobs?records=1").json()}
    assert set(rows) == {JID, JID2}

    def fixed(record: dict[str, object]) -> dict[str, object]:
        # free space is read live on each request: other writers to the disk move it between
        # the two reads, so it is compared for presence only
        return {k: v for k, v in record.items() if k != "volume_free_bytes"}

    for jid in (JID, JID2):
        own = rig.get(f"/v1/jobs/{jid}").json()
        assert fixed(rows[jid]["record"]) == fixed(own)
        assert "volume_free_bytes" in rows[jid]["record"] and "volume_free_bytes" in own
        assert own["job_id"] == jid and "controller_last_tick_at" in own
    assert rows[JID]["record"]["state"] == "running" and rows[JID]["state"] == "running"
    assert rows[JID]["active_close_at"] == close.isoformat()  # the summary is still there
    assert all("record" not in r for r in rig.get("/v1/jobs").json())
    assert rig.get("/v1/jobs?records=1", token=None).status == 401
    (rig.store.job_dir(JID2) / "state.json").write_text("{not json")
    assert [r["job_id"] for r in rig.get("/v1/jobs?records=1").json()] == [JID]


def test_healthz_names_a_ca_bundle_configmap_gone_since_setup(tmp_path: Path) -> None:
    """m-5: additive, and only when it is missing -- the body is unchanged otherwise."""
    clock, ticked, ca = [NOW], [NOW], [None]
    srv = _health_rig(tmp_path, clock, ticked, ca_missing=ca)
    try:
        assert "ca_bundle_missing" not in _healthz(srv).json()
        ca[0] = "trusted-ca"
        r = _healthz(srv)
        assert r.status == 200 and r.json()["ca_bundle_missing"] == "trusted-ca"
    finally:
        srv.shutdown()
        srv.server_close()
