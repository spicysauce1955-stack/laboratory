"""The real ``ControllerClient.workload_*`` methods against the real routes, over HTTP."""

from __future__ import annotations

import http.client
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
