"""Workloads, laptop side: the library over a fake controller client backed by a real service."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from core_fixtures import git, make_repo
from lab.backends.openshift import OpenShiftBackend
from lab.core import LabError
from lab.models import OpenShiftRequest, ResourceRequest
from lab.openshift import client as ocp_client
from lab.openshift.client import (
    ControllerUnavailable,
    OcpAuthError,
    OcpContextError,
    WorkloadBroken,
)
from lab.openshift.workload import routes
from lab.openshift.workload.model import WorkloadSpec
from lab.openshift.workload.service import (
    ITEMS_PAGE_DEFAULT,
    WorkloadError,
    WorkloadService,
)
from lab.workloads import WaitTimeout, WorkloadPointer, Workloads


class ServiceClient:
    """The ``workload_*`` client methods, answered by a real WorkloadService."""

    namespace = "lab-ns"
    context = "ctx-a"
    api_host = "https://api.example"

    def __init__(self, root: Path) -> None:
        import lab

        self.service = WorkloadService(root)
        self.lose_reply_once = False
        self.script: list[Any] = []  # scripted status answers (dict or Exception)
        self.calls: list[str] = []
        #: What ``/healthz`` answers as ``lab_version`` (an Exception: it raises that instead).
        self.version: Any = lab.__version__
        self.health_calls = 0
        #: Result file names whose download this fake corrupts (the bytes on the wire differ).
        self.corrupt: set[str] = set()

    def healthz(self, *, timeout: float = 60.0) -> dict[str, Any]:
        self.health_calls += 1
        if isinstance(self.version, Exception):
            raise self.version
        return {"ok": True, "lab_version": self.version}

    def _wrap(self, fn: Any, *a: Any, **kw: Any) -> Any:
        """A refusal as the real client sees it: the server's error body through the client's
        own mapping (>= 500 is ControllerUnavailable, a broken workload WorkloadBroken)."""
        try:
            return fn(*a, **kw)
        except WorkloadError as e:
            raise ocp_client._error_from(e.status, json.dumps(routes.error_body(e)), "",
                                         "the fake", needs="test") from None

    def workload_upload_bundle(self, wid: str, data: bytes) -> None:
        self.calls.append("bundle")
        self._wrap(self.service.put_bundle, wid, iter([data]))

    def workload_create(self, spec: WorkloadSpec) -> dict[str, Any]:
        self.calls.append("create")
        out: dict[str, Any] = self._wrap(self.service.create, spec)[1]
        return out

    def workload_append(self, wid: str, request: dict[str, Any], digest: str) -> dict[str, Any]:
        from lab.openshift.workload.model import AppendRequest

        _, receipt = self._wrap(self.service.append, wid, AppendRequest.model_validate(request),
                                client_digest=digest)
        if self.lose_reply_once:
            self.lose_reply_once = False
            raise ControllerUnavailable("reply lost")
        out: dict[str, Any] = receipt.model_dump(mode="json")
        return out

    def workload_seal(self, wid: str) -> dict[str, Any]:
        out: dict[str, Any] = self._wrap(self.service.seal, wid)[1]
        return out

    def workload_status(self, wid: str) -> dict[str, Any]:
        if self.script:
            nxt = self.script.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            out: dict[str, Any] = nxt
            return out
        out2: dict[str, Any] = self._wrap(self.service.status, wid)
        return out2

    def workload_items(self, wid: str, *, states: list[str] | None = None,
                       group: str | None = None, limit: int | None = None,
                       cursor: str | None = None) -> dict[str, Any]:
        from lab.openshift.workload.model import ItemState

        self.calls.append(f"items:{limit}")
        out: dict[str, Any] = self._wrap(
            self.service.items, wid, states={ItemState(x) for x in states} if states else None,
            group=group, limit=limit or ITEMS_PAGE_DEFAULT, cursor=cursor)
        return out

    def workload_manifest(self, wid: str, *, limit: int | None = None,
                          cursor: str | None = None) -> dict[str, Any]:
        self.calls.append(f"manifest:{limit}:{cursor}")
        out: dict[str, Any] = self._wrap(self.service.manifest, wid,
                                         limit=limit or ITEMS_PAGE_DEFAULT, cursor=cursor)
        return out

    def workload_list(self) -> list[dict[str, Any]]:
        return self.service.list_workloads()

    def workload_pause(self, wid: str) -> dict[str, Any]:
        self.calls.append("pause")
        out: dict[str, Any] = self._wrap(self.service.pause, wid)
        return out

    def workload_resume(self, wid: str) -> dict[str, Any]:
        self.calls.append("resume")
        out: dict[str, Any] = self._wrap(self.service.resume, wid)
        return out

    def workload_cancel(self, wid: str) -> dict[str, Any]:
        self.calls.append("cancel")
        out: dict[str, Any] = self._wrap(self.service.cancel, wid)
        return out

    def workload_retry(self, wid: str, keys: list[str] | None) -> dict[str, Any]:
        self.calls.append(f"retry:{keys}")
        out: dict[str, Any] = self._wrap(self.service.retry, wid, keys)
        return out

    def workload_file(self, wid: str, rel_path: str, dest: Path) -> None:
        """The files route as the service answers it; a name in ``corrupt`` arrives changed."""
        self.calls.append(f"file:{rel_path}")
        data = self._wrap(self.service.result_file, wid, rel_path).read_bytes()
        if rel_path.rsplit("/", 1)[-1] in self.corrupt:
            data = b"not what was committed: " + data
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.repo = make_repo(tmp_path, {"a.py": "print(1)\n"})
        self.home = tmp_path / "home"
        self.fake = ServiceClient(tmp_path / "vol")
        self.backend = OpenShiftBackend(
            self.home, self.repo, client_factory=lambda: self.fake,  # type: ignore[arg-type]
            job_client_factory=lambda wid, target: self.fake)  # type: ignore[arg-type]
        self.sleeps: list[float] = []
        self.t = 0.0

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s

    def make(self, **kw: Any) -> Workloads:
        return Workloads(self.backend, sleep=self.sleep, clock=lambda: self.t, **kw)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    monkeypatch.setenv("LAB_NOTES", "0")
    yield Env(tmp_path)


RES = ResourceRequest(openshift=OpenShiftRequest(mounts=["data:/data"]))
REQ = {"request_id": "r1", "params": [{"id": "p1", "values": {"x": 1}}],
       "items": [{"group": "g", "params": ["p1"]}]}


def test_create_writes_pointer_and_index_and_uploads_bundle(
        env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr("lab.attribution.record_job",
                        lambda job_id, **kw: recorded.append((job_id, kw)))
    out = env.make().create(command="python a.py", resources=RES, max_workers=2, name="n")
    wid = out["workload_id"]
    assert wid.startswith("w-") and out["replayed"] is False
    assert out["namespace"] == "lab-ns" and out["context"] == "ctx-a"
    ptr = WorkloadPointer.model_validate_json((env.home / "workloads" / f"{wid}.json").read_text())
    assert (ptr.context, ptr.namespace, ptr.name) == ("ctx-a", "lab-ns", "n")
    assert env.fake.service.status(wid)["workload_id"] == wid
    assert (env.fake.service.dir / wid / "code.tar.gz").stat().st_size > 0
    assert env.fake.calls == ["bundle", "create"]
    assert recorded[0][0] == wid and recorded[0][1]["runs_dir"] == env.home
    spec = json.loads(Path(env.fake.service._entry(wid).ledger.spec_path).read_text())
    assert spec["mounts"] == ["data:/data"] and spec["max_attempts"] == 3


def test_replayed_request_id_points_at_the_answered_wid(env: Env) -> None:
    w = env.make()
    first = w.create(command="python a.py", resources=RES, max_workers=1, request_id="rq")
    again = w.create(command="python a.py", resources=RES, max_workers=1, request_id="rq")
    assert again["replayed"] is True and again["workload_id"] == first["workload_id"]
    assert [p.name for p in (env.home / "workloads").glob("*.json")] == [
        f"{first['workload_id']}.json"]


def test_dirty_tree_refused_with_no_dirty(env: Env) -> None:
    (env.repo / "a.py").write_text("print(2)\n")
    with pytest.raises(LabError, match="dirty"):
        env.make().create(command="x", resources=RES, max_workers=1, allow_dirty=False)
    assert env.fake.calls == []


def test_dirty_tree_is_snapshotted(env: Env) -> None:
    (env.repo / "a.py").write_text("print(2)\n")
    wid = env.make().create(command="x", resources=RES, max_workers=1)["workload_id"]
    assert (env.home / "workloads" / wid / "code_diff.tar.gz").exists()


def test_request_id_survives_a_new_process_on_a_dirty_tree(env: Env) -> None:
    """I-2: the same --request-id from a second process (a new drawn wid, so a new local diff
    path) is a replay of the first workload, not a 409."""
    (env.repo / "a.py").write_text("print(2)\n")
    first = env.make().create(command="x", resources=RES, max_workers=1, request_id="rq")
    other = OpenShiftBackend(
        env.home, env.repo, client_factory=lambda: env.fake,  # type: ignore[arg-type]
        job_client_factory=lambda wid, target: env.fake)  # type: ignore[arg-type]
    again = Workloads(other, sleep=env.sleep, clock=lambda: env.t).create(
        command="x", resources=RES, max_workers=1, request_id="rq")
    assert again["replayed"] is True and again["workload_id"] == first["workload_id"]
    assert [p.name for p in (env.home / "workloads").glob("*.json")] == [
        f"{first['workload_id']}.json"]


def test_bad_limits_and_missing_lock(env: Env) -> None:
    w = env.make()
    with pytest.raises(LabError, match="max_workers"):
        w.create(command="x", resources=RES, max_workers=0)
    with pytest.raises(LabError, match="max_attempts"):
        w.create(command="x", resources=RES, max_workers=1, max_attempts=0)
    git(env.repo, "rm", "-q", "uv.lock")
    git(env.repo, "commit", "-qm", "no lock")
    with pytest.raises(LabError, match="uv.lock"):
        w.create(command="x", resources=RES, max_workers=1)


def test_append_retries_once_on_lost_reply(env: Env) -> None:
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    env.fake.lose_reply_once = True
    receipt = w.append(wid, REQ)
    assert receipt["replayed"] is True
    assert env.fake.service.status(wid)["items"]["queued"] == 1


def test_create_retries_a_lost_reply(env: Env) -> None:
    real = env.fake.workload_create
    state = {"lost": True}

    def lossy(spec: WorkloadSpec) -> dict[str, Any]:
        out = real(spec)  # applied
        if state.pop("lost", False):
            raise ControllerUnavailable("reply lost")
        return out

    env.fake.workload_create = lossy  # type: ignore[method-assign]
    out = env.make().create(command="x", resources=RES, max_workers=1)
    assert out["replayed"] is True
    assert (env.home / "workloads" / f"{out['workload_id']}.json").exists()
    assert env.fake.calls.count("create") == 2


def test_append_gives_up_after_one_retry(env: Env) -> None:
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]

    def down(*a: Any) -> Any:
        raise ControllerUnavailable("down")

    env.fake.workload_append = down  # type: ignore[method-assign]
    with pytest.raises(ControllerUnavailable):
        w.append(wid, REQ)


def test_append_validation_error_names_fields(env: Env) -> None:
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    bad = {"request_id": "r2", "items": [{"group": "a/b", "params": ["p1"]}]}
    with pytest.raises(LabError, match="group"):
        w.append(wid, bad)


def test_reads_work_from_id_alone(env: Env) -> None:
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    (env.home / "workloads" / f"{wid}.json").unlink()
    assert env.make().status(wid)["workload_id"] == wid
    rows = env.make().list_workloads()
    assert rows[0]["workload_id"] == wid and "local" not in rows[0]
    w.create(command="x", resources=RES, max_workers=1)
    assert any(r.get("local") for r in w.list_workloads())


def test_bad_wid_is_a_lab_error(env: Env) -> None:
    with pytest.raises(LabError, match="not valid"):
        env.make().status("../x")


def _st(progress: str) -> dict[str, Any]:
    return {"progress": progress}


def test_wait_until_caught_up_and_timeout(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    w = env.make()
    env.fake.script = [_st("working"), _st("working"), _st("caught_up")]
    assert w.wait("w-20260101-000000-abcdef", until="caught_up", poll_s=1)["progress"] == (
        "caught_up")
    assert env.sleeps == [30.0, 30.0]
    # finished accepts cancelled; an unavailable poll is skipped with one stderr line
    env.sleeps.clear()
    env.fake.script = [ControllerUnavailable("blip"), _st("cancelled")]
    assert w.wait("w-20260101-000000-abcdef", until="finished")["progress"] == "cancelled"
    assert env.sleeps == [30.0]
    err = capsys.readouterr()
    assert err.out == "" and err.err.count("\n") == 1 and "Traceback" not in err.err
    # caught_up also accepts finished
    env.fake.script = [_st("finished")]
    assert w.wait("w-20260101-000000-abcdef", until="caught_up")["progress"] == "finished"
    env.fake.script = [_st("cancelled")]
    assert w.wait("w-20260101-000000-abcdef", until="caught_up")["progress"] == "cancelled"
    # never arriving raises with the last status
    env.fake.script = [_st("working")] * 10
    with pytest.raises(WaitTimeout) as ei:
        w.wait("w-20260101-000000-abcdef", until="finished", timeout_s=70)
    assert ei.value.status == _st("working")


def test_preflight_refusal_blocks_create(env: Env) -> None:
    def refuse(where: str, res: ResourceRequest) -> None:
        raise LabError("quota 0")

    with pytest.raises(LabError, match="quota 0"):
        env.make(preflight=refuse).create(command="x", resources=RES, max_workers=1)
    assert env.fake.calls == []
    # preflight=False skips it
    env.make(preflight=refuse).create(command="x", resources=RES, max_workers=1, preflight=False)


def test_lab_workloads_needs_the_openshift_backend(tmp_path: Path) -> None:
    from core_fixtures import local_lab

    with pytest.raises(LabError, match="openshift"):
        _ = local_lab(make_repo(tmp_path)).workloads


def _many(n: int, rid: str = "rm") -> dict[str, Any]:
    return {"request_id": rid, "params": [{"id": "p", "values": {"x": 1}}],
            "items": [{"group": f"g{i}", "params": ["p"]} for i in range(n)]}


def test_manifest_walks_every_page(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """I-4: the wire is paged; the library still returns the whole manifest, as before."""
    monkeypatch.setattr("lab.workloads.MANIFEST_PAGE", 2)
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    w.append(wid, _many(5))
    env.fake.calls.clear()
    whole = w.manifest(wid)
    assert [c for c in env.fake.calls if c.startswith("manifest")] == [
        "manifest:2:None", "manifest:2:2", "manifest:2:4"]
    assert [i["key"] for i in whole["items"]] == [f"g{i}/p" for i in range(5)]
    assert "next_cursor" not in whole and whole["item_count"] == 5
    one = env.fake.service.manifest(wid, limit=100)
    assert whole == {k: v for k, v in one.items() if k != "next_cursor"}
    page = w.manifest(wid, limit=2, cursor="2")
    assert [i["key"] for i in page["items"]] == ["g2/p", "g3/p"] and page["next_cursor"] == "4"


def test_manifest_walk_refuses_a_cursor_that_does_not_advance(
        env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    w.append(wid, _many(3))
    real = env.fake.workload_manifest

    def stuck(wid: str, **kw: Any) -> dict[str, Any]:
        out = real(wid, limit=1)
        return out

    env.fake.workload_manifest = stuck  # type: ignore[method-assign]
    with pytest.raises(LabError, match="cursor"):
        w.manifest(wid)


def test_wait_ends_at_once_on_a_broken_workload(env: Env) -> None:
    """I-3: the controller's 503 for a workload it cannot load is final news, not an outage:
    an untimed wait used to poll it forever."""
    w = env.make()
    wid = w.create(command="x", resources=RES, max_workers=1)["workload_id"]
    env.fake.service._mark_broken(wid, "ledger.jsonl line 7 is unreadable")
    with pytest.raises(WorkloadBroken, match="line 7 is unreadable") as ei:
        w.wait(wid, until="finished")
    assert isinstance(ei.value, LabError) and not isinstance(ei.value, ControllerUnavailable)
    assert env.sleeps == []


def test_wait_rides_out_an_expired_login(env: Env, monkeypatch: pytest.MonkeyPatch,
                                         capsys: pytest.CaptureFixture[str]) -> None:
    """I-3: an `oc login` expiring mid-wait (workloads run for days) is "no news yet": one
    warning per distinct message, the cached clients dropped so a fresh login is picked up."""
    built: list[int] = []
    real = env.backend._factory

    def factory() -> Any:
        built.append(1)
        return real() if real is not None else None

    env.backend._factory = factory
    forgotten: list[int] = []
    monkeypatch.setattr(ocp_client, "forget_token", lambda: forgotten.append(1))
    w = env.make()
    wid = "w-20260101-000000-abcdef"
    env.fake.script = [OcpAuthError("the cluster refused it (HTTP 401)"),
                       OcpAuthError("the cluster refused it (HTTP 401)"), _st("caught_up")]
    assert w.wait(wid, until="caught_up")["progress"] == "caught_up"
    err = capsys.readouterr()
    assert err.out == "" and err.err.count("\n") == 1 and "HTTP 401" in err.err
    assert len(built) == 3 and len(forgotten) == 2  # rebuilt after each refusal
    # a context that no longer reaches the cluster is the same; a new message warns again
    env.fake.script = [OcpContextError("context ctx-a is gone"), OcpAuthError("other"),
                       OcpAuthError("other"), _st("finished")]
    assert w.wait(wid, until="finished")["progress"] == "finished"
    err = capsys.readouterr()
    assert err.err.count("\n") == 2 and "ctx-a is gone" in err.err and "other" in err.err


def test_wait_warns_once_while_the_controller_stays_down(
        env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    w = env.make()
    env.fake.script = [ControllerUnavailable("down")] * 5 + [_st("finished")]
    assert w.wait("w-20260101-000000-abcdef", until="finished")["progress"] == "finished"
    assert capsys.readouterr().err.count("\n") == 1


def test_wait_args_is_the_one_parser_both_shells_use() -> None:
    """M-9: the until check, the durations and caught-up -> caught_up live in one place."""
    from lab.workloads import POLL_FLOOR_S, WaitArgError, wait_args

    assert wait_args("caught-up", "10m", None) == ("caught_up", 600.0, POLL_FLOOR_S)
    assert wait_args("finished", None, "45s") == ("finished", None, 45.0)
    assert wait_args("finished", 90, "1m") == ("finished", 90.0, 60.0)
    for bad in [("never", None, None), ("caught_up", None, None), ("finished", "soon", None),
                ("finished", None, "x"), ("finished", "0", None)]:
        with pytest.raises(WaitArgError):
            wait_args(*bad)
