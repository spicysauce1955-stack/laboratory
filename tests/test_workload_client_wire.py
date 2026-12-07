"""The real ``ControllerClient.workload_*`` methods against the real routes, over HTTP."""

from __future__ import annotations

import contextlib
import http.client
import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_openshift_server import NOW, TOKEN, sched
from test_workload_model import WID, spec

from lab.openshift import client as c
from lab.openshift.client import ControllerClient, ControllerError
from lab.openshift.server import make_server
from lab.openshift.state import VolumeStore
from lab.openshift.workload.model import AppendRequest
from lab.openshift.workload.service import WorkloadService


class HttpTransport:
    def __init__(self, port: int) -> None:
        self.port = port

    def permission(self, method: str) -> str:
        return "test"

    def request(self, method: str, path: str, *, body: bytes | None = None,
                headers: dict[str, str] | None = None, timeout: float = 60.0) -> c.Response:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        resp = c._exchange(conn, method, path, body, headers or {})
        return c._TunnelResponse(resp, conn, None)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[ControllerClient]:
    svc = WorkloadService(tmp_path, now=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=sched, port=0,
                      host="127.0.0.1", last_tick_reader=lambda: NOW, now=lambda: NOW,
                      workloads=svc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield ControllerClient(None, "ns", TOKEN, transport=HttpTransport(srv.server_address[1]))
    finally:
        srv.shutdown()
        srv.server_close()


def req(rid: str, n: int, group: str = "g") -> dict[str, object]:
    return {"request_id": rid,
            "params": [{"id": f"p{i}", "values": {"a": i}} for i in range(n)],
            "items": [{"group": group, "params": [f"p{i}" for i in range(n)]}]}


def test_the_whole_lifecycle_over_the_wire(client: ControllerClient) -> None:
    client.workload_upload_bundle(WID, b"code")
    created = client.workload_create(spec(request_id="rq"))
    assert created == {"workload_id": WID, "replayed": False}
    assert client.workload_create(spec(request_id="rq"))["replayed"] is True

    r = AppendRequest.model_validate(req("r1", 3))
    receipt = client.workload_append(WID, r.model_dump(mode="json"), r.digest())
    assert receipt["workload_id"] == WID and receipt["replayed"] is False
    again = client.workload_append(WID, r.model_dump(mode="json"), r.digest())
    assert again["replayed"] is True
    r2 = AppendRequest.model_validate(req("r2", 2, group="h"))
    client.workload_append(WID, r2.model_dump(mode="json"), r2.digest())

    assert client.workload_status(WID)["items"]["queued"] == 5
    page = client.workload_items(WID, states=["queued"], group="g", limit=2)
    assert len(page["items"]) == 2 and page["next_cursor"]
    rest = client.workload_items(WID, states=["queued"], group="g", limit=2,
                                 cursor=page["next_cursor"])
    assert len(rest["items"]) == 1
    assert {i["key"] for i in page["items"] + rest["items"]} == {"g/p0", "g/p1", "g/p2"}
    assert client.workload_manifest(WID)["workload_id"] == WID
    page = client.workload_manifest(WID, limit=2)
    assert len(page["items"]) == 2 and page["next_cursor"] == "2" and page["item_count"] == 5
    last = client.workload_manifest(WID, limit=2, cursor="4")
    assert len(last["items"]) == 1 and last["next_cursor"] is None
    sealed = client.workload_seal(WID)
    assert sealed["workload_id"] == WID
    assert client.workload_status(WID)["phase"] == "sealed"
    rows = client.workload_list()
    assert [row["workload_id"] for row in rows] == [WID]


def test_a_refusal_is_a_controller_error(client: ControllerClient) -> None:
    with pytest.raises(ControllerError) as ei:
        client.workload_status(WID)
    assert ei.value.status == 404


def test_a_broken_workload_is_its_own_error(tmp_path: Path) -> None:
    from lab.openshift.client import ControllerUnavailable, WorkloadBroken

    svc = WorkloadService(tmp_path, now=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=sched, port=0,
                      host="127.0.0.1", last_tick_reader=lambda: NOW, now=lambda: NOW,
                      workloads=svc)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        cl = ControllerClient(None, "ns", TOKEN, transport=HttpTransport(srv.server_address[1]))
        cl.workload_upload_bundle(WID, b"code")
        cl.workload_create(spec())
        svc._mark_broken(WID, "event 3 could not be applied")
        with pytest.raises(WorkloadBroken, match="event 3 could not be applied") as ei:
            cl.workload_status(WID)
        assert isinstance(ei.value, ControllerError) and ei.value.status == 503
        assert not isinstance(ei.value, ControllerUnavailable)
    finally:
        srv.shutdown()
        srv.server_close()


@contextlib.contextmanager
def _served(tmp_path: Path, workloads: WorkloadService | None) -> Iterator[int]:
    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=sched, port=0,
                      host="127.0.0.1", last_tick_reader=lambda: NOW, now=lambda: NOW,
                      workloads=workloads)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


class LossyBundle(HttpTransport):
    """The first ``fails`` bundle uploads reach the controller, then lose the reply."""

    def __init__(self, port: int, fails: int) -> None:
        super().__init__(port)
        self.fails = fails
        self.bundles = 0

    def request(self, method: str, path: str, *, body: bytes | None = None,
                headers: dict[str, str] | None = None, timeout: float = 60.0) -> c.Response:
        resp = super().request(method, path, body=body, headers=headers, timeout=timeout)
        if path.endswith("/bundle"):
            self.bundles += 1
            if self.fails > 0:
                self.fails -= 1
                resp.close()
                raise c.ControllerUnavailable("the tunnel broke")
        return resp


def test_bundle_upload_retries_once(tmp_path: Path) -> None:
    """M-6: like the jobs upload, one lost reply is retried (same bytes; an upload no create
    has claimed yet is replaceable); a second is the caller's to see."""
    svc = WorkloadService(tmp_path, now=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    with _served(tmp_path, svc) as port:
        t = LossyBundle(port, fails=1)
        cl = ControllerClient(None, "ns", TOKEN, transport=t)
        cl.workload_upload_bundle(WID, b"code")
        assert t.bundles == 2
        assert cl.workload_create(spec())["replayed"] is False
        t2 = LossyBundle(port, fails=2)
        cl2 = ControllerClient(None, "ns", TOKEN, transport=t2)
        with pytest.raises(c.ControllerUnavailable):
            cl2.workload_upload_bundle("w-20261207-120001-def456", b"code")
        assert t2.bundles == 2


def test_a_controller_without_workloads_says_upgrade(tmp_path: Path) -> None:
    """M-7: a controller that does not serve workloads is a clear LabError naming its version
    and the fix, not an HTTP 404 the user has to decode."""
    import lab
    from lab.openshift.client import WorkloadsUnsupported

    with _served(tmp_path, None) as port:
        cl = ControllerClient(None, "ns", TOKEN, transport=HttpTransport(port))
        with pytest.raises(WorkloadsUnsupported) as ei:
            cl.workload_status(WID)
    msg = str(ei.value)
    assert f"(lab {lab.__version__})" in msg and "lab openshift setup" in msg


class _Answer:
    def __init__(self, status: int, body: dict[str, object]) -> None:
        self.status = status
        self.reason = ""
        self.headers: dict[str, str] = {}
        self._body = json.dumps(body).encode()

    def read(self) -> bytes:
        return self._body

    def stream(self, chunk: int) -> Iterator[bytes]:
        yield self._body

    def close(self) -> None:
        pass


class OldController:
    """What a v0.14 controller answers: no /v1/workloads at all (404 GET/PUT, 405 POST).
    ``reset_bundles``: it refused the upload before reading the body, which reached the client
    as a connection reset."""

    def __init__(self, healthz: bool = True, reset_bundles: bool = False) -> None:
        self.healthz = healthz
        self.reset_bundles = reset_bundles

    def permission(self, method: str) -> str:
        return "test"

    def request(self, method: str, path: str, **kw: object) -> _Answer:
        if path.startswith("/healthz"):
            if not self.healthz:
                raise c.ControllerUnavailable("no answer")
            return _Answer(200, {"ok": True, "lab_version": "0.14.0"})
        if self.reset_bundles and path.endswith("/bundle"):
            raise c.ControllerUnavailable("connection reset by peer")
        if method == "POST":
            return _Answer(405, {"error": "method not allowed"})
        return _Answer(404, {"error": "no such route"})


def test_an_older_controller_says_upgrade_whatever_the_verb() -> None:
    from lab.openshift.client import WorkloadsUnsupported

    cl = ControllerClient(None, "ns", TOKEN, transport=OldController())  # type: ignore[arg-type]
    calls = [lambda: cl.workload_upload_bundle(WID, b"x"), lambda: cl.workload_create(spec()),
             lambda: cl.workload_append(WID, {"request_id": "r"}, "d"),
             lambda: cl.workload_seal(WID), lambda: cl.workload_status(WID),
             lambda: cl.workload_items(WID), lambda: cl.workload_manifest(WID),
             cl.workload_list]
    for call in calls:
        with pytest.raises(WorkloadsUnsupported, match=r"\(lab 0\.14\.0\) does not serve"):
            call()
    blind = ControllerClient(None, "ns", TOKEN,
                             transport=OldController(healthz=False))  # type: ignore[arg-type]
    with pytest.raises(WorkloadsUnsupported, match="version unknown"):
        blind.workload_status(WID)


def test_an_older_controller_resetting_the_upload_still_says_upgrade() -> None:
    from lab.openshift.client import WorkloadsUnsupported

    cl = ControllerClient(None, "ns", TOKEN,
                          transport=OldController(reset_bundles=True))  # type: ignore[arg-type]
    with pytest.raises(WorkloadsUnsupported, match=r"\(lab 0\.14\.0\)"):
        cl.workload_upload_bundle(WID, b"x" * 1000)
