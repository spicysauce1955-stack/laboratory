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
from lab.openshift.workload.decide import LEASE_TTL_S
from lab.openshift.workload.service import WorkloadError, WorkloadService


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
            token: str | None = TOKEN, worker: str | None = None) -> Resp:
        h = {"X-Lab-Token": token} if token is not None else {}
        if worker is not None:
            h["X-Lab-Worker-Token"] = worker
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
    assert sorted(p.name for p in (tmp_path / "workloads").iterdir() if p.is_dir()) == [WID]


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


W1 = "20261207-120001-a1a1a1"
WID_B = "w-20261207-120001-def456"


def running_rig(tmp_path: Path) -> Iterator[tuple[Rig, WorkloadService]]:
    svc = WorkloadService(tmp_path, now=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    for wid in (WID, WID_B):
        svc.put_bundle(wid, [b"b"])
        svc.create(spec(workload_id=wid))
        svc.register_worker(wid, W1)
    for r in serve(tmp_path, svc):
        assert r.req("POST", f"/v1/workloads/{WID}/append",
                     append_body(pids=("p1", "p2"))).status == 201
        yield r, svc


def wbody(**kw: Any) -> bytes:
    return json.dumps({"worker_id": W1} | kw).encode()


def test_worker_routes_take_the_worker_token_and_nothing_else(tmp_path: Path) -> None:
    for r, svc in running_rig(tmp_path):
        tok, tok_b = svc.worker_token(WID), svc.worker_token(WID_B)
        base = f"/v1/workloads/{WID}"
        claim = wbody(wait_s=0)
        refused = [
            r.req("POST", f"{base}/claim", claim),  # the admin token is not a worker token
            r.req("POST", f"{base}/claim", claim, token=None, worker=TOKEN),
            r.req("POST", f"{base}/claim", claim, token=None),
            r.req("POST", f"{base}/claim", claim, token=None, worker=tok_b),  # B's, on A
            r.req("POST", f"{base}/claim", json.dumps(
                {"worker_id": "20261207-120009-dddddd"}).encode(), token=None, worker=tok),
        ]
        assert [x.status for x in refused] == [403] * 5
        # a worker token on an admin route is no admin token (401, as for any bad token)
        for method, path, data in [("GET", base, None), ("GET", f"{base}/manifest", None),
                                   ("POST", f"{base}/append", append_body(rid="r9")),
                                   ("POST", f"{base}/pause", b""),
                                   ("POST", f"{base}/retry", b'{"keys": null}'),
                                   ("GET", f"{base}/claim", None),
                                   ("POST", f"{base}/claim/x", claim),
                                   ("POST", f"{base}/claim/", claim)]:
            got = r.req(method, path, data, token=None, worker=tok)
            assert got.status == 401, (method, path)
            refused.append(got)
        assert all(tok.encode() not in x.body and tok_b.encode() not in x.body for x in refused)
        assert svc.status(WID)["items"]["running"] == 0
        ok = r.req("POST", f"{base}/claim", claim, token=None, worker=tok)
        assert ok.status == 200 and ok.json()["item"]["key"] == "g1/p1"


def test_a_worker_round_trip_over_http(tmp_path: Path) -> None:
    import hashlib

    from lab.openshift.workload.results import STAGING, commit_staging

    for r, svc in running_rig(tmp_path):
        tok = svc.worker_token(WID)
        base = f"/v1/workloads/{WID}"

        def post(verb: str, **kw: Any) -> Resp:
            return r.req("POST", f"{base}/{verb}", wbody(**kw), token=None, worker=tok)

        a = post("claim", wait_s=0, max_items=1).json()["item"]
        lease = a["lease_id"]
        assert post("heartbeat", lease_id=lease).json() == {"action": "continue",
                                                             "lease_ttl_s": LEASE_TTL_S}
        assert post("checkpoint", lease_id=lease).json() == {"has_checkpoint": True}
        assert post("release", lease_id=lease, checkpointed=True,
                    reason="window closing").json()["state"] == "queued"
        a = post("claim", wait_s=0).json()["item"]
        assert a["has_checkpoint"] is True and a["attempt"] == 2
        adir = tmp_path / a["attempt_dir"]
        (adir / STAGING / "r.txt").write_text("1")
        sums = commit_staging(adir)
        done = post("complete", lease_id=a["lease_id"], files=sums)
        assert done.status == 200 and done.json() == {"accepted": True, "pending": False,
                                                       "reason": None}
        b = post("claim", wait_s=0).json()["item"]
        assert post("fail", lease_id=b["lease_id"], reason="boom").json()["state"] == "queued"
        stale = post("heartbeat", lease_id=b["lease_id"])
        assert stale.status == 409 and stale.json()["error"] == (
            "lease is not yours or no longer open")
        # refused bodies: unknown fields, bad values, a malformed name
        assert post("claim", wait_s=-1).status == 400
        assert post("claim", max_items=0).status == 400
        assert post("release", lease_id="x", checkpoint=True).status == 400
        assert post("complete", lease_id="x",
                    files={"../x": hashlib.sha256(b"").hexdigest()}).status == 400
        assert r.req("POST", f"{base}/claim", b"not json", token=None, worker=tok).status == 400


def test_operator_routes(tmp_path: Path) -> None:
    for r, svc in running_rig(tmp_path):
        base = f"/v1/workloads/{WID}"
        assert r.req("POST", f"{base}/pause", b"").json() == {
            "workload_id": WID, "phase": "open", "paused": True, "already": False}
        assert r.req("POST", f"{base}/pause", b"").json()["already"] is True
        assert r.req("POST", f"{base}/resume", b"").json()["paused"] is False
        got = r.req("POST", f"{base}/retry", b'{"keys": ["g9/p1"]}')
        assert got.status == 400 and "g9/p1" in got.json()["error"]
        assert r.req("POST", f"{base}/retry", b'{"keys": ["g1/p1"]}').json()["already"] is True
        assert r.req("POST", f"{base}/retry", b'{"keys": null}').json()["already"] is True
        assert r.req("POST", f"{base}/retry", b'{"key": null}').status == 400
        assert r.req("POST", f"{base}/cancel", b"").json()["phase"] == "cancelled"
        assert r.req("POST", f"{base}/cancel", b"").json()["already"] is True
        assert r.req("POST", f"{base}/resume", b"").status == 409
        assert svc.status(WID)["items"]["cancelled"] == 2


def test_a_worker_route_reads_no_body_without_a_valid_token(tmp_path: Path) -> None:
    svc = WorkloadService(tmp_path, now=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    svc.put_bundle(WID, [b"b"])
    svc.create(spec())
    svc.register_worker(WID, W1)
    read: list[int] = []

    def body(limit: int) -> bytes:
        read.append(limit)
        return b"not json"

    for token in [None, "", "0" * 64, svc.worker_token(WID_B)]:
        with pytest.raises(WorkloadError) as ei:
            routes.handle(svc, "POST", ["v1", "workloads", WID, "claim"], {}, body=body,
                          chunks=lambda _n: iter(()), respond=lambda _s, _o: None,
                          admin=True, worker_token=token)
        assert ei.value.status == 403
    assert read == []
    with pytest.raises(WorkloadError) as ei:  # a valid token: now the body is read, and refused
        routes.handle(svc, "POST", ["v1", "workloads", WID, "claim"], {}, body=body,
                      chunks=lambda _n: iter(()), respond=lambda _s, _o: None,
                      admin=False, worker_token=svc.worker_token(WID))
    assert ei.value.status == 400 and read == [routes.MAX_WORKER_BYTES]
    for r, _ in running_rig(tmp_path / "http"):
        got = r.req("POST", f"/v1/workloads/{WID}/claim", b"not json", token=None,
                    worker="0" * 64)
        assert got.status == 403
