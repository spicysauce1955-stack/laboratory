"""``/v1/workloads`` over a real controller server on an ephemeral port."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from test_openshift_controller import JID
from test_openshift_server import NOW, TOKEN, sched
from test_workload_model import WID, spec

from lab.openshift import server as server_mod
from lab.openshift.server import make_server
from lab.openshift.state import VolumeStore
from lab.openshift.workload import routes
from lab.openshift.workload.service import WorkloadService


@dataclass
class Resp:
    status: int
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


@dataclass
class Rig:
    base: str
    root: Path

    def req(self, method: str, path: str, data: bytes | None = None, *,
            token: str | None = TOKEN) -> Resp:
        h = {"X-Lab-Token": token} if token is not None else {}
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return Resp(resp.status, resp.read())
        except urllib.error.HTTPError as e:
            return Resp(e.code, e.read())


def serve(root: Path, workloads: WorkloadService | None) -> Iterator[Rig]:
    srv = make_server(VolumeStore(root), token=TOKEN, schedule_reader=sched, port=0,
                      host="127.0.0.1", last_tick_reader=lambda: NOW, now=lambda: NOW,
                      workloads=workloads)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield Rig(f"http://127.0.0.1:{srv.server_address[1]}", root)
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    svc = WorkloadService(tmp_path, now=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    yield from serve(tmp_path, svc)


def spec_json(**kw: Any) -> bytes:
    return spec(**kw).model_dump_json().encode()


def append_body(rid: str = "r1", group: str = "g1", pids: tuple[str, ...] = ("p1", "p2"),
                digest: str | None = None) -> bytes:
    from lab.openshift.workload.model import AppendRequest, ItemsEntry, ParamSet

    req = AppendRequest(request_id=rid, params=[ParamSet(id=p, values={"a": 1}) for p in pids],
                        items=[ItemsEntry(group=group, params=list(pids))])
    return json.dumps({"request": req.model_dump(mode="json"),
                       "digest": digest or req.digest()}).encode()


def test_limits_match_the_servers() -> None:
    assert routes.MAX_BUNDLE_BYTES == server_mod.MAX_BUNDLE_BYTES
    assert routes.MAX_SPEC_BYTES == server_mod.MAX_SPEC_BYTES


def test_full_flow_over_http(rig: Rig) -> None:
    base = f"/v1/workloads/{WID}"
    assert rig.req("GET", "/v1/workloads").json() == {"workloads": []}
    assert rig.req("PUT", f"{base}/bundle", b"bundle").status == 204
    assert rig.req("PUT", base, spec_json()).status == 201
    r = rig.req("POST", f"{base}/append", append_body())
    assert r.status == 201 and r.json()["items_added"] == 2
    again = rig.req("POST", f"{base}/append", append_body())
    assert again.status == 200 and again.json()["replayed"] is True
    assert rig.req("GET", base).json()["items"]["accepted"] == 2
    items = rig.req("GET", f"{base}/items?state=queued,failed&group=g1&limit=1").json()
    assert len(items["items"]) == 1 and items["total"] == 2 and items["next_cursor"]
    assert rig.req("POST", f"{base}/seal", b"").json()["phase"] == "sealed"
    m = rig.req("GET", f"{base}/manifest").json()
    assert m["item_count"] == 2
    assert [w["workload_id"] for w in rig.req("GET", "/v1/workloads").json()["workloads"]] == [WID]


def test_bad_query_and_mismatched_spec(rig: Rig) -> None:
    base = f"/v1/workloads/{WID}"
    rig.req("PUT", f"{base}/bundle", b"b")
    assert rig.req("PUT", base, spec_json(workload_id="w-20261207-120001-def456")).status == 400
    bad = rig.req("PUT", base, b'{"workload_id": 1}')
    assert bad.status == 400 and bad.json()["error"].startswith("invalid spec: ")
    assert rig.req("PUT", base, spec_json()).status == 201
    assert "bogus" in rig.req("GET", f"{base}/items?state=bogus").json()["error"]
    assert rig.req("GET", f"{base}/items?limit=x").status == 400
    assert rig.req("GET", f"{base}/nope").status == 404


def test_token_required(rig: Rig) -> None:
    base = f"/v1/workloads/{WID}"
    for method, path in [("GET", "/v1/workloads"), ("GET", base), ("GET", f"{base}/items"),
                         ("GET", f"{base}/manifest"), ("PUT", f"{base}/bundle"),
                         ("PUT", base), ("POST", f"{base}/append"), ("POST", f"{base}/seal")]:
        assert rig.req(method, path, b"" if method != "GET" else None,
                       token=None).status == 401, (method, path)


def test_path_like_ids_are_refused(rig: Rig, tmp_path: Path) -> None:
    assert rig.req("GET", "/v1/workloads/..%2Fx").status == 400
    assert rig.req("PUT", "/v1/workloads/w-1/bundle", b"b").status == 400
    base = f"/v1/workloads/{WID}"
    rig.req("PUT", f"{base}/bundle", b"b")
    assert rig.req("PUT", base, spec_json()).status == 201
    assert rig.req("POST", f"{base}/append", append_body(group="ok").replace(
        b'"ok"', b'"../x"')).status == 400
    assert rig.req("POST", f"{base}/append", append_body(rid="rid").replace(
        b'"rid"', b'"a/b"')).status == 400
    assert not (tmp_path / "x").exists()
    assert sorted(p.name for p in (tmp_path / "workloads").iterdir()) == [WID]


def test_append_body_limit(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "MAX_APPEND_BYTES", 100)
    base = f"/v1/workloads/{WID}"
    rig.req("PUT", f"{base}/bundle", b"b")
    rig.req("PUT", base, spec_json())
    assert rig.req("POST", f"{base}/append", append_body()).status == 413


def test_post_on_job_routes_still_405(rig: Rig) -> None:
    assert rig.req("POST", f"/v1/jobs/{JID}/spec", b"{}").status == 405


def test_server_without_service_answers_404(tmp_path: Path) -> None:
    for r in serve(tmp_path, None):
        got = r.req("GET", "/v1/workloads")
        assert got.status == 404
        assert got.json()["error"] == "this controller does not serve workloads"


def test_unknown_fields_are_refused_and_do_not_burn_the_request_id(rig: Rig) -> None:
    """I-5: a misspelled top-level "item" beside valid params used to be a 0-item append that
    consumed the request id; a newer laptop's spec field used to be dropped silently."""
    base = f"/v1/workloads/{WID}"
    rig.req("PUT", f"{base}/bundle", b"b")
    newer = json.loads(spec_json()) | {"priority": 3}
    bad_spec = rig.req("PUT", base, json.dumps(newer).encode())
    assert bad_spec.status == 400 and "priority" in bad_spec.json()["error"]
    assert rig.req("PUT", base, spec_json()).status == 201
    good = json.loads(append_body(rid="r1"))
    typo = {"request": {"request_id": "r1", "params": good["request"]["params"],
                        "item": good["request"]["items"]}}
    r = rig.req("POST", f"{base}/append", json.dumps(typo).encode())
    assert r.status == 400 and "item" in r.json()["error"]
    ok = rig.req("POST", f"{base}/append", append_body(rid="r1"))
    assert ok.status == 201 and ok.json()["items_added"] == 2
    extra = json.loads(append_body(rid="r2")) | {"priority": 1}
    assert rig.req("POST", f"{base}/append", json.dumps(extra).encode()).status == 400


def test_manifest_pages_over_http(rig: Rig) -> None:
    base = f"/v1/workloads/{WID}"
    rig.req("PUT", f"{base}/bundle", b"b")
    rig.req("PUT", base, spec_json())
    rig.req("POST", f"{base}/append", append_body(pids=("p1", "p2", "p3")))
    page = rig.req("GET", f"{base}/manifest?limit=2").json()
    assert page["item_count"] == 3 and len(page["items"]) == 2 and page["next_cursor"] == "2"
    rest = rig.req("GET", f"{base}/manifest?limit=2&cursor=2").json()
    assert [i["key"] for i in rest["items"]] == ["g1/p3"] and rest["next_cursor"] is None
    assert rig.req("GET", f"{base}/manifest?limit=x").status == 400


def test_a_broken_workload_is_marked_in_the_503(tmp_path: Path) -> None:
    """I-3: the 503 for a workload the controller cannot load says so (``broken``), so a client
    can tell it from an outage."""
    svc = WorkloadService(tmp_path, now=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    svc.put_bundle(WID, [b"b"])
    svc.create(spec())
    svc._mark_broken(WID, "ledger.jsonl line 2 is unreadable")
    for r in serve(tmp_path, svc):
        got = r.req("GET", f"/v1/workloads/{WID}")
        assert got.status == 503
        body = got.json()
        assert body["broken"] is True and "line 2 is unreadable" in body["error"]
        assert "broken" not in r.req("GET", "/v1/workloads/w-20261207-120009-aaaaaa").json()
