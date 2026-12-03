"""Every body the lab sends, through the REAL installed ``kubernetes`` client's own checks (F13).

kubernetes 37 validates every API call's arguments with pydantic before it sends anything:
resource quantities are strict strings, unknown fields are refused. 36 did not validate. The
repo's lock pinned 36, the controller's unlocked install resolved 37, and a segment Job asking
for ``nvidia.com/gpu: 1`` (an int) was refused inside the controller pod on every tick -- every
GPU job waited forever, while every unit test (fakes) and every CPU-only live run passed.

So here each call goes through the generated API methods of the installed client, on an
``ApiClient`` whose connection pool -- the one object that would open a connection -- records the
request and raises :class:`Reached` instead. Reaching it means the client validated, serialized
and encoded the call; the recorded body is what would have gone on the wire, and must be exactly
what the lab built (a body the client quietly reshaped would be a bug too). No network, no
kubeconfig: the configuration is built here, its host does not resolve (``.invalid``), and
nothing goes through the factories ``tests/conftest.py`` refuses (the API classes are built
directly). With a client that does not validate (< 37) these still run -- they cannot fail on
types then -- and :func:`assert_quantities_are_strings` holds the structural rule on every body
sent, regardless of the client.
"""

from __future__ import annotations

import base64
import io
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("kubernetes")

from kubernetes import client as k8s  # noqa: E402

from lab.openshift import admin, gpus, kube  # noqa: E402
from lab.openshift import client as ocp  # noqa: E402
from lab.openshift.gpus import GpuChoice  # noqa: E402
from lab.openshift.objects import (  # noqa: E402
    OcpJobSpec,
    OcpSettings,
    segment_job,
)
from lab.openshift.schedule import (  # noqa: E402
    Schedule,
    parse_caps,
    parse_ranges,
    schedule_to_configmap,
)
from lab.openshift.wrapper import RECORD_LOG_PREFIX  # noqa: E402

NS = "lab-ns"
JID = "20261203-101500-a1b2c3"
NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
CLOSE = NOW + timedelta(hours=8)
HOST = "https://api.sentinel.invalid:6443"


# ------------------------------------------------------------------ the wire stub


class Reached(Exception):
    """The request got past the client's validation and serialization to the wire.

    ``status`` is a scripted answer (``404``, ``409``) for code that branches on it: the lab's
    mapping (:func:`lab.openshift.kube.kube_error`) reads the attribute as an API server's."""

    def __init__(self, status: int | None = None) -> None:
        super().__init__(f"reached the wire (scripted status {status})")
        self.status = status


@dataclass
class Sent:
    method: str
    url: str
    headers: dict[str, Any]
    body: Any


@dataclass
class Wire:
    """Stands in for the ``urllib3.PoolManager`` under ``ApiClient.rest_client``: the one object
    that opens connections. Everything above it -- the generated method's validation, the
    serialization, the REST layer's choice of content type and its JSON encoding -- is the
    installed client's own."""

    sent: list[Sent] = field(default_factory=list)
    #: Consumed in order, then ``None``: a status (or ``None``) raises :class:`Reached` with it;
    #: an ``urllib3.HTTPResponse`` is returned, as the pool would (:func:`reply`).
    answers: list[Any] = field(default_factory=list)

    def request(self, method: str, url: str, body: Any = None, fields: Any = None,
                headers: Any = None, **_kw: Any) -> Any:
        if fields and method in ("GET", "HEAD", "DELETE", "OPTIONS"):
            # Older clients hand a GET's query to the pool as ``fields``; urllib3 puts them in
            # the URL (``request_encode_url``): recorded as they would go on the wire.
            from urllib.parse import urlencode

            url += ("&" if "?" in url else "?") + urlencode(fields)
        self.sent.append(Sent(method, url, dict(headers or {}), body))
        answer = self.answers.pop(0) if self.answers else None
        if answer is None or isinstance(answer, int):
            raise Reached(answer)
        return answer

    def clear(self) -> None:  # what closing the REST client does to its pool
        pass


@pytest.fixture
def wire() -> Wire:
    return Wire()


@pytest.fixture
def api(wire: Wire) -> Any:
    cfg = k8s.Configuration()
    cfg.host = HOST
    cfg.api_key = {"authorization": "Bearer not-a-token"}
    api = k8s.ApiClient(configuration=cfg)
    api.rest_client.pool_manager = wire
    return api


def _chain(exc: BaseException) -> list[BaseException]:
    out: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and all(cur is not e for e in out):
        out.append(cur)
        cur = cur.__cause__ or cur.__context__
    return out


def _reached(exc: BaseException) -> bool:
    return any(isinstance(e, Reached) for e in _chain(exc))


def _refusal(exc: BaseException) -> str:
    """The client's refusal, whole (a pydantic ValidationError names the field and the type)."""
    return "the client refused the request before sending it:\n" + "\n---\n".join(
        f"{type(e).__name__}: {e}" for e in _chain(exc))


def out_through(wire: Wire, call: Callable[[], Any]) -> Sent:
    """Run ``call``: it must end in :class:`Reached` (its request left the client), raised
    straight or as the cause of whatever the lab maps it to. Returns what was sent."""
    n = len(wire.sent)
    try:
        call()
    except Exception as exc:  # noqa: BLE001 — judged below
        assert _reached(exc), _refusal(exc)
    else:
        raise AssertionError("the wire stub never answers: the call cannot have returned")
    assert len(wire.sent) == n + 1, [s.url for s in wire.sent[n:]]
    return wire.sent[-1]


def sent_json(sent: Sent) -> Any:
    """The JSON body as encoded for the wire (``None``: there was none)."""
    if sent.body is None:
        return None
    raw = sent.body.decode() if isinstance(sent.body, bytes) else sent.body
    return json.loads(raw)


def same(obj: dict[str, Any]) -> Any:
    return json.loads(json.dumps(obj))


# ------------------------------------------------------------------ the lab's bodies

SETTINGS = OcpSettings(namespace=NS, lab_spec="laboratory[openshift] @ "
                       "git+https://github.invalid/o/laboratory@v0.14.0")
#: C10: every allowed pod override at once -- they must pass the client's own checks too.
POD_OVERRIDES = json.dumps({
    "labels": {"kueue.x-k8s.io/queue-name": "gpu-queue"},
    "annotations": {"team.example.com/owner": "ml research"},
    "nodeSelector": {"node-pool": "gpu"},
    "tolerations": [{"key": "dedicated", "operator": "Equal", "value": "gpu",
                     "effect": "NoSchedule", "tolerationSeconds": 300}],
    "priorityClassName": "research-low", "runtimeClassName": "nvidia",
    "schedulerName": "default-scheduler", "imagePullSecrets": ["registry-creds"],
    "gpuProductLabelValues": {"H100": ["NVIDIA-H100-80GB-HBM3-SHARED"]},
})
FULL_SETTINGS = SETTINGS.model_copy(update={
    "index_url": "https://pypi.example.org/simple",
    "https_proxy": "http://proxy.example.org:3128",
    "storage_class": "cephfs",
    "pod_overrides": POD_OVERRIDES,
    "ca_bundle_configmap": "trusted-ca",
})


def make_spec(**kw: Any) -> OcpJobSpec:
    base: dict[str, Any] = dict(
        job_id=JID, project="tempotron-capacity", runs_dir_hash="abcd1234abcd1234",
        command="uv run python train.py", gpu=gpus.resolve(None), expires_at=NOW + timedelta(1),
        submitted_at=NOW, lab_version="0.14.0",
    )
    base.update(kw)
    return OcpJobSpec(**base)


#: Every shape a segment Job takes: CPU-only; one GPU on defaults; several GPUs with every
#: optional piece (explicit cpus/memory, mounts rw and ro, --secret-env, the contract's env, a
#: remaining timeout, a package index and a proxy).
SEGMENT_JOBS: dict[str, dict[str, Any]] = {
    "cpu": segment_job(make_spec(), 1, 3600, CLOSE, None, SETTINGS),
    "gpu": segment_job(make_spec(gpu=gpus.resolve("H100:1")), 1, 3600, CLOSE, None, SETTINGS),
    "gpu-everything": segment_job(
        make_spec(gpu=GpuChoice("H100", gpus.FAMILY_PRODUCTS["H100"], 4), cpus=16,
                  memory="128GB", timeout_s=7200,
                  mounts=["datasets:/data:ro", "scratch:/scratch"],
                  secret_env=["hf-token", "wandb"],
                  env={"LAB_SEED": "7", "LAB_RUN_ID": "run-7"}),
        3, 1800, CLOSE, 5400, FULL_SETTINGS),
}
GPUS = {"cpu": None, "gpu": "1", "gpu-everything": "4"}


def _quantity_maps(obj: Any, path: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    """Every ``requests``/``limits`` map under a ``resources`` key, anywhere in ``obj``."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "resources" and isinstance(v, dict):
                for kind in ("requests", "limits"):
                    if isinstance(v.get(kind), dict):
                        yield f"{path}.resources.{kind}", v[kind]
            yield from _quantity_maps(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _quantity_maps(v, f"{path}.{i}")


def assert_quantities_are_strings(body: Any) -> int:
    """The structural rule, whatever client is installed: every quantity in a body as sent
    (``"1"``, ``"16Gi"``) is a string -- the API server parses it; kubernetes 37 refuses
    anything else. Returns how many quantity maps there were."""
    found = list(_quantity_maps(body))
    for where, quantities in found:
        assert quantities, where
        for name, value in quantities.items():
            assert type(value) is str, f"{where}.{name} = {value!r} ({type(value).__name__})"
    return len(found)


# ------------------------------------------------------------------ the controller's calls


@pytest.mark.parametrize("variant", sorted(SEGMENT_JOBS))
def test_segment_jobs_pass_the_client(api: Any, wire: Wire, variant: str) -> None:
    """``create_namespaced_job`` of every segment Job shape -- the call that refused every GPU
    job on the live controller (kubernetes 37.0.3)."""
    manifest = SEGMENT_JOBS[variant]
    sent = out_through(wire, lambda: kube._RealKubeOps(api, NS).create_job(manifest))
    assert sent.method == "POST" and sent.url == f"{HOST}/apis/batch/v1/namespaces/{NS}/jobs"
    assert sent_json(sent) == same(manifest)
    assert assert_quantities_are_strings(sent_json(sent)) == 2
    container = sent_json(sent)["spec"]["template"]["spec"]["containers"][0]
    assert container["resources"]["limits"].get("nvidia.com/gpu") == GPUS[variant]


def test_every_controller_call_passes_the_client(api: Any, wire: Wire) -> None:
    """The rest of :class:`~lab.openshift.kube._RealKubeOps`: the tick's reads, the delete of a
    segment Job, the diagnostics (they swallow every error -- the wire still saw them)."""
    ops = kube._RealKubeOps(api, NS)
    job = "lab-tempotron-capacity-20261203-101500-a1b2c3-s1"
    sent = out_through(wire, ops.list_lab_jobs)
    assert sent.method == "GET"
    assert sent.url.startswith(f"{HOST}/apis/batch/v1/namespaces/{NS}/jobs")
    sent = out_through(wire, lambda: ops.delete_job(job))
    path, _, query = sent.url.partition("?")
    assert sent.method == "DELETE" and path.endswith(f"/namespaces/{NS}/jobs/{job}")
    # Foreground: the Job outlives its pods, so a listed Job still means pods may hold GPUs.
    body = sent_json(sent) or {}
    assert "propagationPolicy=Foreground" in query or body.get("propagationPolicy") == "Foreground"
    assert out_through(wire, lambda: ops.pods_for(job)).method == "GET"
    sent = out_through(wire, lambda: ops.read_configmap("lab-schedule"))
    assert sent.url.endswith(f"/api/v1/namespaces/{NS}/configmaps/lab-schedule")
    n = len(wire.sent)
    assert ops.pod_issue(job) is None  # a diagnostic never raises
    assert ops.segment_record_from_log(job, 1) is None
    assert [s.method for s in wire.sent[n:]] == ["GET", "GET"]


def _pod_list(*names: str) -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "PodList", "metadata": {}, "items": [
        {"metadata": {"name": n, "namespace": NS, "creationTimestamp": "2026-12-03T09:00:00Z"},
         "status": {"phase": "Succeeded"}} for n in names]}


def test_the_diagnostics_second_calls_pass_the_client(api: Any, wire: Wire) -> None:
    """M2: both diagnostics swallow every error, so a refused call would silently disable them
    -- the pod log is the record's fallback that decides a segment's outcome. Each is answered as
    a cluster would, far enough to send its second call through the client, and read back."""
    ops = kube._RealKubeOps(api, NS)
    job = "lab-tempotron-capacity-20261203-101500-a1b2c3-s1"
    # No pod: the Job's own Events say why (the namespace quota refused the pod).
    quota = 'Error creating: pods "x" is forbidden: exceeded quota: gpu, requested: 1, used: 4'
    event = {"metadata": {"name": f"{job}.1", "namespace": NS},
             "involvedObject": {"kind": "Job", "name": job, "namespace": NS},
             "reason": "FailedCreate", "message": quota, "type": "Warning",
             "lastTimestamp": "2026-12-03T09:00:00Z"}
    wire.answers = [reply(200, _pod_list(), "OK"),
                    reply(200, {"apiVersion": "v1", "kind": "EventList", "metadata": {},
                                "items": [event]}, "OK")]
    assert ops.pod_issue(job) == kube.PodIssue("FailedCreate", quota)
    pods, events = wire.sent
    assert pods.method == "GET" and f"/api/v1/namespaces/{NS}/pods?" in pods.url
    path, _, query = events.url.partition("?")
    assert events.method == "GET" and path == f"{HOST}/api/v1/namespaces/{NS}/events"
    assert "fieldSelector=involvedObject.kind%3DJob%2CinvolvedObject.name%3D" + job in query
    # One pod: its log is read raw (``_preload_content=False``) and its record found.
    record = {"segment": 1, "outcome": "finished", "exit_code": 0}
    log = f"step 9\n{RECORD_LOG_PREFIX}{json.dumps(record)}\n".encode()
    wire.answers = [reply(200, _pod_list("pod-a"), "OK"), reply(200, log, "OK", "text/plain")]
    assert ops.segment_record_from_log(job, 1) == record
    path, _, query = wire.sent[-1].url.partition("?")
    assert wire.sent[-1].method == "GET"
    assert path == f"{HOST}/api/v1/namespaces/{NS}/pods/pod-a/log"
    assert f"tailLines={kube.POD_LOG_TAIL_LINES}" in query
    assert len(wire.sent) == 4


def test_a_reply_the_client_cannot_read_is_no_answer_not_invalid(api: Any, wire: Wire) -> None:
    """M1, on the installed client: a 2xx reply its models reject (37: a ``ValidationError``
    titled by the model; 36: the model's own ``ValueError``) is not a verdict on the request --
    the request went out. No answer, worded as such, never "the request was invalid"."""
    ops = kube._RealKubeOps(api, NS)
    wire.answers = [reply(200, {"apiVersion": "batch/v1", "kind": "JobList", "metadata": {}},
                          "OK")]
    with pytest.raises(kube.KubeError) as e:
        ops.list_lab_jobs()
    assert e.value.invalid is False and e.value.status is None
    assert e.value.message.startswith(f"{kube.REPLY_UNREADABLE}: ") and "items" in e.value.message
    wire.answers = [reply(200, b"<html>sign in to the proxy</html>", "OK", "text/html")]
    with pytest.raises(kube.KubeError) as e:
        ops.list_lab_jobs()
    assert e.value.invalid is False and e.value.message.startswith(kube.REPLY_UNREADABLE)
    # The create's 201 (the Job exists: the next tick adopts it), here unreadable.
    wire.answers = [reply(201, {"apiVersion": "batch/v1", "kind": "Job",
                                "metadata": {"name": "x"}, "spec": {}}, "Created")]
    with pytest.raises(kube.KubeError) as e:
        ops.create_job(SEGMENT_JOBS["gpu"])
    assert e.value.invalid is False and e.value.message.startswith(kube.REPLY_UNREADABLE)
    assert len(wire.sent) == 3  # every request went out


@pytest.mark.parametrize("uid", [None, "0b7c8a3e-1f2d-4c5b-9a8e-7d6c5b4a3f21"])
def test_the_controllers_event_passes_the_client(api: Any, wire: Wire, uid: str | None) -> None:
    """``LabGpuReleaseUnconfirmed`` on the Job: the one object the controller writes besides
    segment Jobs. Its timestamps may be re-rendered by the client; the instant may not."""
    ops = kube._RealKubeOps(api, NS)
    job = "lab-tempotron-capacity-20261203-101500-a1b2c3-s2"
    sent = out_through(wire, lambda: ops.emit_event(job, "LabGpuReleaseUnconfirmed",
                                                   "segment 2: GPU release unknown: x" * 50,
                                                   uid=uid))
    assert sent.method == "POST" and sent.url == f"{HOST}/api/v1/namespaces/{NS}/events"
    body = sent_json(sent)
    assert body["involvedObject"] == {"apiVersion": "batch/v1", "kind": "Job", "name": job,
                                      "namespace": NS, **({"uid": uid} if uid else {})}
    assert body["reason"] == "LabGpuReleaseUnconfirmed" and body["type"] == "Warning"
    assert body["count"] == 1 and body["source"] == {"component": "lab-controller"}
    assert len(body["message"]) == 1024
    assert body["metadata"]["generateName"] == f"{job}." and body["metadata"]["namespace"] == NS
    first = datetime.fromisoformat(body["firstTimestamp"].replace("Z", "+00:00"))
    assert first.tzinfo is not None and abs(datetime.now(UTC) - first) < timedelta(minutes=5)
    assert body["lastTimestamp"] == body["firstTimestamp"]


def _cancel_mark_calls(wire: Wire) -> None:
    patch, create, again = wire.sent[-3:]
    url = f"{HOST}/api/v1/namespaces/{NS}/configmaps"
    assert (patch.method, patch.url) == ("PATCH", f"{url}/lab-cancel")
    assert (create.method, create.url) == ("POST", url)
    assert (again.method, again.url) == ("PATCH", f"{url}/lab-cancel")
    mark = sent_json(patch)["data"]
    assert list(mark) == [JID] and isinstance(mark[JID], str)
    assert sent_json(again) == sent_json(patch)
    assert sent_json(create) == {
        "apiVersion": "v1", "kind": "ConfigMap",
        "metadata": {"name": "lab-cancel", "namespace": NS,
                     "labels": {"app.kubernetes.io/managed-by": "laboratory"}},
        "data": mark}
    # A dict patch goes as a strategic merge patch (a JSON Patch would need a list of ops).
    assert "json-patch" not in str(patch.headers.get("Content-Type", ""))


def test_the_controllers_cancel_mark_passes_the_client(api: Any, wire: Wire) -> None:
    """``lab reconcile``'s mark (:meth:`KubeOps.mark_cancelled`): all three calls of
    :func:`~lab.openshift.kube.write_cancel_mark` -- the patch, the create after its 404, the
    patch again after the create's 409."""
    wire.answers = [404, 409, None]
    with pytest.raises(kube.CancelMarkError) as e:
        kube._RealKubeOps(api, NS).mark_cancelled(JID, "reconcile: local manifest is failed")
    assert _reached(e.value), _refusal(e.value)
    assert len(wire.sent) == 3
    _cancel_mark_calls(wire)


def test_the_laptops_cancel_mark_passes_the_client(api: Any, wire: Wire) -> None:
    """``lab cancel``'s mark (:func:`lab.openshift.client.cancel_on_cluster`), written first
    and alone: with it refused, nothing else is sent."""
    wire.answers = [404, 409, None]
    with pytest.raises(ocp.LabError):
        ocp.cancel_on_cluster(api, NS, JID, wait_s=0, poll_s=0)
    assert len(wire.sent) == 3
    _cancel_mark_calls(wire)
    assert datetime.fromisoformat(sent_json(wire.sent[0])["data"][JID].replace("Z", "+00:00"))


def _int_quantities(manifest: dict[str, Any]) -> dict[str, Any]:
    """``manifest`` as the controller rendered it before F13: ``nvidia.com/gpu`` an int."""
    bad = json.loads(json.dumps(manifest))
    for c in bad["spec"]["template"]["spec"]["containers"]:
        for kind in ("requests", "limits"):
            if "nvidia.com/gpu" in c["resources"][kind]:
                c["resources"][kind]["nvidia.com/gpu"] = int(c["resources"][kind]["nvidia.com/gpu"])
    return bad


def _refused_by_this_client(api: Any, wire: Wire) -> kube.KubeError:
    """The live F13 call: an int quantity through the installed client. Skips on a client that
    does not validate (it sends the body, and the API server would take it)."""
    try:
        kube._RealKubeOps(api, NS).create_job(_int_quantities(SEGMENT_JOBS["gpu"]))
    except kube.KubeError as e:
        if _reached(e):
            pytest.skip("this kubernetes client does not validate calls (< 37)")
        return e
    raise AssertionError("the wire stub never answers")


def test_a_body_the_client_refuses_is_invalid_not_no_answer(api: Any, wire: Wire) -> None:
    """F13: on the controller this read "no answer: ValidationError" -- a passing condition,
    retried forever. The client's refusal is a verdict on the request, named in one line."""
    err = _refused_by_this_client(api, wire)
    assert wire.sent == []  # refused before anything was sent
    assert err.invalid is True and err.status is None
    assert err.message == ("body.spec.template.spec.containers.0.resources.limits."
                           "`nvidia.com/gpu`: Input should be a valid string (and 1 more)")


def test_the_live_failure_now_fails_the_job_saying_why(
    api: Any, wire: Wire, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F13 end to end on the installed client: the controller creating a segment Job the
    client refuses (rendered the pre-fix way) shows why at once and fails the job on the fourth
    consecutive tick -- instead of "cannot create the segment Job (retrying): no answer:
    ValidationError" until the job expired."""
    from fakes.fake_kube import FakeKube

    from lab.models import JobState
    from lab.openshift import controller as ctl
    from lab.openshift.state import VolumeStore

    _refused_by_this_client(api, wire)
    monkeypatch.setattr(ctl, "segment_job", lambda *a, **kw: _int_quantities(segment_job(*a, **kw)))

    class Cluster(FakeKube):
        def create_job(self, manifest: dict[str, Any]) -> None:
            kube._RealKubeOps(api, NS).create_job(manifest)

    store = VolumeStore(tmp_path / "lab-data")
    store.free_bytes = lambda: 100 << 30  # type: ignore[method-assign]
    cluster = Cluster(configmaps={"lab-cancel": {}, "lab-schedule": {
        "tz": "UTC", "windows": "20:00-08:00", "gpu_caps": "H100=4", "grace_s": "600"}})
    c = ctl.Controller(store, cluster, SETTINGS, release_wait_s=0, release_poll_s=0,
                       monotonic=lambda: 0.0)
    store.put_bundle(JID, b"code bundle")
    store.put_spec(make_spec(gpu=gpus.resolve("H100:1"), expires_at=NOW + timedelta(days=7)))
    shown = ("cannot create the segment Job: the request was invalid: body.spec.template.spec."
             "containers.0.resources.limits.`nvidia.com/gpu`: Input should be a valid string "
             "(and 1 more)")
    opened = NOW.replace(hour=21)
    for n in range(3):
        c.tick(opened + timedelta(seconds=30 * n))
        r = store.record(JID)
        assert r.state == JobState.queued and r.waiting_reason == shown, n
    c.tick(opened + timedelta(seconds=90))
    r = store.record(JID)
    assert r.state == JobState.failed and r.end_reason == shown
    assert wire.sent == []  # nothing was ever sent


# ------------------------------------------------------------------ the operator's calls


@dataclass
class Through:
    """:class:`~lab.openshift.kube.AdminOps` over the real ``_RealAdminOps``: every call goes
    out through the real client (to the wire stub), then this answers as a namespace where
    nothing (``exists=False``) or everything (``exists=True``) is already there would."""

    real: Any
    wire: Wire
    exists: bool
    calls: list[tuple[str, Any, Sent]] = field(default_factory=list)

    def _out(self, verb: str, arg: Any, call: Callable[[], Any]) -> None:
        self.calls.append((verb, arg, out_through(self.wire, call)))

    def create(self, obj: dict[str, Any]) -> bool:
        self._out("create", obj, lambda: self.real.create(obj))
        return not self.exists

    def patch(self, obj: dict[str, Any]) -> None:
        self._out("patch", obj, lambda: self.real.patch(obj))

    def replace(self, obj: dict[str, Any]) -> None:
        self._out("replace", obj, lambda: self.real.replace(obj))

    def delete_configmap(self, name: str) -> bool:
        self._out("delete_configmap", name, lambda: self.real.delete_configmap(name))
        return self.exists

    def read_pvc(self, name: str) -> dict[str, str | None] | None:
        self._out("read_pvc", name, lambda: self.real.read_pvc(name))
        return {"storage_class": "cephfs", "size": "200Gi"} if self.exists else None

    def default_storage_class(self) -> tuple[str, str] | None:
        self._out("default_storage_class", None, self.real.default_storage_class)
        return ("cephfs", "cephfs.csi.ceph.com")

    def read_configmap(self, name: str) -> dict[str, str] | None:
        self._out("read_configmap", name, lambda: self.real.read_configmap(name))
        # The CA bundle setup is given exists and is filled in (D13); nothing else does.
        return {"ca-bundle.crt": "-----BEGIN CERTIFICATE-----"} if name == "trusted-ca" else None

    def apply_configmap(self, name: str, data: dict[str, str]) -> str:
        raise AssertionError("not used by setup")


@pytest.mark.parametrize(("answer", "expected"), [
    (200, True),
    (404, False),  # absent: the one answer that says so
    (403, None),  # may not read it: unknown, never "absent" and never "present"
    (500, None),
    (503, None),
    (None, None),  # no status at all
])
def test_exists_maps_the_answer_to_true_false_or_unknown(
        api: Any, wire: Wire, answer: Any, expected: bool | None) -> None:
    """Setup keeps an object after a refused create only on ``True``: a wrong ``True`` hides a
    real 403, a wrong ``False``/``None`` re-breaks the quota'd re-run."""
    wire.answers = [reply(200, {"apiVersion": "v1", "kind": "Secret",
                                "metadata": {"name": "lab-controller-token"}}, "OK")
                    if answer == 200 else answer]
    assert kube._RealAdminOps(api, NS).exists("Secret", "lab-controller-token") is expected
    assert len(wire.sent) == 1 and wire.sent[0].method == "GET"
    assert wire.sent[0].url.endswith(f"/namespaces/{NS}/secrets/lab-controller-token")


def test_exists_is_unknown_when_the_connection_fails(api: Any, wire: Wire,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_kw: Any) -> Any:
        raise ConnectionRefusedError("connection refused")

    monkeypatch.setattr(wire, "request", refuse)
    assert kube._RealAdminOps(api, NS).exists("PersistentVolumeClaim", "lab-data") is None


@pytest.mark.parametrize("exists", [False, True], ids=["fresh", "rerun"])
@pytest.mark.parametrize("wheel", [False, True], ids=["released", "wheel"])
def test_setup_sends_every_object_through_the_client(
    api: Any, wire: Wire, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    exists: bool, wheel: bool,
) -> None:
    """Every create/patch/replace ``lab openshift setup`` makes, driven by ``admin.setup``
    itself: on a fresh namespace (every object created) and on a re-run (everything exists:
    the mutable kinds patched, the wheel ConfigMap and the Deployment replaced, the PVC read)."""
    monkeypatch.delenv("LAB_OCP_LAB_SPEC", raising=False)
    path = None
    if wheel:
        path = tmp_path / "laboratory-0.14.0-py3-none-any.whl"
        path.write_bytes(b"PK\x03\x04" + bytes(range(256)) * 4)
    ops = Through(kube._RealAdminOps(api, NS), wire, exists=exists)
    out = admin.setup(ops, FULL_SETTINGS, size="200Gi", lab_wheel=path)
    assert out["namespace"] == NS and "warnings" not in out
    created = [(arg, s) for verb, arg, s in ops.calls if verb == "create"]
    kinds = {(o["kind"], o["metadata"]["name"]) for o, _ in created}
    assert {("Deployment", "lab-controller"), ("Secret", "lab-controller-token"),
            ("PersistentVolumeClaim", "lab-data"), ("Role", "lab-controller"),
            ("RoleBinding", "lab-controller"), ("ServiceAccount", "lab-controller"),
            ("Service", "lab-controller"), ("ConfigMap", "lab-wrapper"),
            ("ConfigMap", "lab-cancel")} <= kinds
    assert (("ConfigMap", "lab-wheel") in kinds) is wheel
    quantity_maps = 0
    for verb, arg, sent in ops.calls:
        if verb in ("create", "patch", "replace"):
            assert sent_json(sent) == same(arg), f"{verb} {arg['kind']}/{arg['metadata']['name']}"
            quantity_maps += assert_quantities_are_strings(sent_json(sent))
            assert sent.method == {"create": "POST", "patch": "PATCH", "replace": "PUT"}[verb]
        if verb == "patch":
            assert "json-patch" not in str(sent.headers.get("Content-Type", ""))
    assert quantity_maps >= 3  # the controller's requests and limits, the PVC's storage
    verbs = [(v, a["kind"] if isinstance(a, dict) else a) for v, a, _ in ops.calls]
    if exists:
        assert ("replace", "Deployment") in verbs and ("patch", "Role") in verbs
        assert ("read_pvc", "lab-data") in verbs
        assert (("replace", "ConfigMap") in verbs) is wheel
    else:
        assert {v for v, _ in verbs} <= {"create", "delete_configmap", "read_configmap"}
    assert ("read_configmap", "trusted-ca") in verbs  # D13: the CA bundle checked first
    if wheel:
        [(cm, sent)] = [(o, s) for o, s in created if o["metadata"]["name"] == "lab-wheel"]
        encoded = sent_json(sent)["binaryData"][path.name]  # type: ignore[union-attr]
        assert base64.b64decode(encoded) == path.read_bytes()  # type: ignore[union-attr]


def test_the_storage_class_lookup_passes_the_client(api: Any, wire: Wire) -> None:
    ops = Through(kube._RealAdminOps(api, NS), wire, exists=False)
    ops.default_storage_class()
    assert ops.calls[-1][2].url == f"{HOST}/apis/storage.k8s.io/v1/storageclasses"


def test_window_set_passes_the_client(api: Any, wire: Wire) -> None:
    """``lab openshift window set``: ConfigMap ``lab-schedule`` created, or patched when it
    exists (the create's 409)."""
    sched = Schedule(tz="Europe/Berlin",
                     ranges=parse_ranges("mon-fri 20:00-08:00, sat 00:00-23:59"),
                     gpu_caps=parse_caps("H100=4,A100=2"), grace_s=900)
    data = schedule_to_configmap(sched)
    wire.answers = [409, None]
    with pytest.raises(kube.KubeError) as e:
        kube._RealAdminOps(api, NS).apply_configmap("lab-schedule", data)
    assert _reached(e.value), _refusal(e.value)
    create, patch = wire.sent
    assert (create.method, patch.method) == ("POST", "PATCH")
    assert sent_json(create)["data"] == data == sent_json(patch)["data"]


def _container_status(**state: Any) -> dict[str, Any]:
    return {"name": "controller", "image": "uv", "imageID": "", "ready": False, "restartCount": 3,
            **state}


def test_setup_watches_the_controller_through_the_client(api: Any, wire: Wire) -> None:
    """F18: the reads ``lab openshift setup`` makes while it waits -- the Deployment, the
    controller's pods, the claim and its Events, then a crashed pod's log -- go out through the
    installed client and its replies, deserialized into its own models, are read back."""
    from lab.openshift.objects import CONFIG_HASH_ANNOTATION

    ops = kube._RealAdminOps(api, NS)
    quota = 'pods "lab-controller-x" is forbidden: exceeded quota: compute'
    deployment = {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": "lab-controller", "namespace": NS, "generation": 3},
        "spec": {"selector": {"matchLabels": {"app": "lab-controller"}},
                 "template": {"metadata": {"labels": {"app": "lab-controller"}},
                              "spec": {"containers": [{"name": "controller", "image": "uv"}]}}},
        "status": {"observedGeneration": 3, "conditions": [
            {"type": "ReplicaFailure", "status": "True", "reason": "FailedCreate",
             "message": quota}]},
    }

    def pod(name: str, template: str, created: str, **status: Any) -> dict[str, Any]:
        return {"metadata": {"name": name, "namespace": NS, "creationTimestamp": created,
                             "annotations": {CONFIG_HASH_ANNOTATION: template}},
                "status": status}

    crashed = {"terminated": {"exitCode": 1, "reason": "Error"}}
    pods = {"apiVersion": "v1", "kind": "PodList", "metadata": {}, "items": [
        pod("lab-controller-new", "h-new", "2026-12-03T09:00:00Z", phase="Running",
            conditions=[{"type": "PodScheduled", "status": "True"}],
            containerStatuses=[_container_status(
                state={"waiting": {"reason": "CrashLoopBackOff", "message": "back-off 40s"}},
                lastState=crashed)]),
        pod("lab-controller-old", "h-old", "2026-12-03T09:05:00Z", phase="Running",
            containerStatuses=[_container_status(state={"running": {}})]),
    ]}
    pvc = {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
           "metadata": {"name": "lab-data", "namespace": NS, "uid": "uid-1"},
           "spec": {"accessModes": ["ReadWriteMany"]}, "status": {"phase": "Pending"}}
    event = {"metadata": {"name": "lab-data.1", "namespace": NS},
             "involvedObject": {"kind": "PersistentVolumeClaim", "name": "lab-data",
                                "namespace": NS, "uid": "uid-1"},
             "reason": "ProvisioningFailed", "message": "ReadWriteMany is not supported",
             "type": "Warning", "lastTimestamp": "2026-12-03T09:01:00Z"}
    wire.answers = [reply(200, deployment, "OK"), reply(200, pods, "OK"), reply(200, pvc, "OK"),
                    reply(200, {"apiVersion": "v1", "kind": "EventList", "metadata": {},
                                "items": [event]}, "OK")]
    view = ops.controller_view("h-new")
    assert view.unreadable == ()
    assert (view.deployment_observed, view.replica_failure) == (True, quota)
    assert (view.pod, view.pod_phase, view.restarts) == ("lab-controller-new", "Running", 3)
    assert view.waiting == ("CrashLoopBackOff", "back-off 40s") and not view.running
    assert view.last_terminated == kube.Termination("Error", 1) and view.terminated is None
    assert (view.pvc_phase, view.pvc_failure) == ("Pending", "ReadWriteMany is not supported")
    dep, listed, claim, events = wire.sent
    assert all(x.method == "GET" for x in wire.sent)
    assert dep.url == f"{HOST}/apis/apps/v1/namespaces/{NS}/deployments/lab-controller"
    assert listed.url == f"{HOST}/api/v1/namespaces/{NS}/pods?labelSelector=app%3Dlab-controller"
    assert claim.url == f"{HOST}/api/v1/namespaces/{NS}/persistentvolumeclaims/lab-data"
    path, _, query = events.url.partition("?")
    assert path == f"{HOST}/api/v1/namespaces/{NS}/events"
    assert query == ("fieldSelector=involvedObject.kind%3DPersistentVolumeClaim%2C"
                     "involvedObject.name%3Dlab-data")

    wire.answers = [reply(200, b"step 1\nTraceback\nPermissionError: /lab-data", "OK",
                          "text/plain")]
    assert ops.controller_log_tail("lab-controller-new", lines=20, previous=True) == [
        "step 1", "Traceback", "PermissionError: /lab-data"]
    path, _, query = wire.sent[-1].url.partition("?")
    assert path == f"{HOST}/api/v1/namespaces/{NS}/pods/lab-controller-new/log"
    assert sorted(query.split("&")) == ["container=controller", "previous=true", "tailLines=20"]


def test_setup_reads_a_waiting_pods_events_and_when_a_replica_failure_was_set(
        api: Any, wire: Wire) -> None:
    """Items 7 and 8, through the installed client: a current pod still Pending (its volume
    cannot be mounted: ContainerCreating) has its own Events read -- one bounded list, by its
    name -- and the newest FailedMount of *its* uid is the view's ``mount_failure``; the
    Deployment's ReplicaFailure carries the time it was set."""
    from lab.openshift.objects import CONFIG_HASH_ANNOTATION

    ops = kube._RealAdminOps(api, NS)
    deployment = {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": "lab-controller", "namespace": NS, "generation": 2},
        "spec": {"selector": {"matchLabels": {"app": "lab-controller"}},
                 "template": {"metadata": {"labels": {"app": "lab-controller"}},
                              "spec": {"containers": [{"name": "controller", "image": "uv"}]}}},
        "status": {"observedGeneration": 2, "conditions": [
            {"type": "ReplicaFailure", "status": "True", "reason": "FailedCreate",
             "message": "exceeded quota", "lastUpdateTime": "2026-12-03T08:56:00Z",
             "lastTransitionTime": "2026-12-03T08:55:00Z"}]},
    }
    pods = {"apiVersion": "v1", "kind": "PodList", "metadata": {}, "items": [
        {"metadata": {"name": "lab-controller-new", "namespace": NS, "uid": "uid-new",
                      "creationTimestamp": "2026-12-03T09:00:00Z",
                      "annotations": {CONFIG_HASH_ANNOTATION: "h-new"}},
         "status": {"phase": "Pending",
                    "conditions": [{"type": "PodScheduled", "status": "True"}],
                    "containerStatuses": [_container_status(
                        state={"waiting": {"reason": "ContainerCreating"}})]}}]}
    bound = {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
             "metadata": {"name": "lab-data", "namespace": NS, "uid": "uid-1"},
             "spec": {}, "status": {"phase": "Bound"}}

    def event(n: int, uid: str, reason: str, message: str, at: str) -> dict[str, Any]:
        return {"metadata": {"name": f"lab-controller-new.{n}", "namespace": NS},
                "involvedObject": {"kind": "Pod", "name": "lab-controller-new",
                                   "namespace": NS, "uid": uid},
                "reason": reason, "message": message, "type": "Warning", "lastTimestamp": at}

    events = {"apiVersion": "v1", "kind": "EventList", "metadata": {}, "items": [
        event(1, "uid-new", "Scheduled", "assigned to node-1", "2026-12-03T09:00:01Z"),
        event(2, "uid-new", "FailedMount", "mount.nfs: access denied by server",
              "2026-12-03T09:02:00Z"),
        event(3, "uid-new", "FailedMount", "an older failure", "2026-12-03T09:01:00Z"),
        event(4, "uid-gone", "FailedMount", "a deleted pod's", "2026-12-03T09:03:00Z"),
    ]}
    wire.answers = [reply(200, deployment, "OK"), reply(200, pods, "OK"),
                    reply(200, bound, "OK"), reply(200, events, "OK")]
    view = ops.controller_view("h-new")
    assert view.unreadable == ()
    assert view.replica_failure == "exceeded quota"
    assert view.replica_failure_at == datetime(2026, 12, 3, 8, 56, tzinfo=UTC)
    assert (view.pod, view.pod_phase, view.waiting) == ("lab-controller-new", "Pending",
                                                        ("ContainerCreating", ""))
    assert view.mount_failure == "mount.nfs: access denied by server"
    *_, listed = wire.sent
    assert len(wire.sent) == 4  # deployment, pods, claim (Bound: no claim Events), pod Events
    path, _, query = listed.url.partition("?")
    assert path == f"{HOST}/api/v1/namespaces/{NS}/events"
    assert sorted(query.split("&")) == [
        "fieldSelector=involvedObject.kind%3DPod%2CinvolvedObject.name%3Dlab-controller-new",
        f"limit={kube.POD_EVENTS_LIMIT}"]

    wire.answers = [reply(200, deployment, "OK"), reply(200, pods, "OK"),
                    reply(200, bound, "OK"), 403]  # the Events refused: unknown, named
    n = len(wire.sent)
    view = ops.controller_view("h-new")
    assert view.mount_failure is None and len(wire.sent) == n + 4
    assert [u.split(" (")[0] for u in view.unreadable] == ["the Events of pod lab-controller-new"]


def test_setups_watch_never_raises(api: Any, wire: Wire) -> None:
    """Every read refused or unanswered: the view is all unknown, each failure named; a log that
    cannot be read is ``None``. A bound claim's Events are not read."""
    ops = kube._RealAdminOps(api, NS)
    wire.answers = [403, None, 404]
    view = ops.controller_view("h")
    assert view.pod is None and view.pvc_phase is None and not view.deployment_observed
    assert [u.split(" (")[0] for u in view.unreadable] == [
        "Deployment lab-controller", "the controller's pods", "PersistentVolumeClaim lab-data"]
    assert len(wire.sent) == 3
    assert ops.controller_log_tail("p", lines=20, previous=False) is None
    bound = {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": "lab-data"},
             "spec": {}, "status": {"phase": "Bound"}}
    wire.answers = [None, None, reply(200, bound, "OK")]
    n = len(wire.sent)
    assert ops.controller_view("h").pvc_phase == "Bound" and len(wire.sent) == n + 3


# ------------------------------------------------------------------ the laptop's calls


def test_the_doctors_reviews_and_reads_pass_the_client(api: Any, wire: Wire) -> None:
    """``lab doctor``'s SelfSubjectReview and SelfSubjectAccessReviews (bodies built from the
    client's own model classes), and its reads."""
    conn = ocp.Conn(api, NS, "ctx", "api.sentinel.invalid:6443")
    sent = out_through(wire, lambda: ocp.self_subject_review(conn))
    assert sent.url == f"{HOST}/apis/authentication.k8s.io/v1/selfsubjectreviews"
    assert sent_json(sent) in ({}, {"apiVersion": "authentication.k8s.io/v1",
                                    "kind": "SelfSubjectReview"})
    for verb, resource, group, sub in (("create", "pods", "", "portforward"),
                                       ("get", "secrets", "", ""),
                                       ("create", "jobs", "batch", "")):
        sent = out_through(wire, lambda: ocp.access_review(conn, verb, resource, group=group,
                                                           subresource=sub))
        assert sent.url == f"{HOST}/apis/authorization.k8s.io/v1/selfsubjectaccessreviews"
        attrs = sent_json(sent)["spec"]["resourceAttributes"]
        assert attrs["namespace"] == NS and attrs["verb"] == verb
        assert attrs["resource"] == resource and attrs.get("subresource") == (sub or None)
    for read in (lambda: ocp.gpu_nodes(conn), lambda: ocp.namespace_quotas(conn),
                 lambda: ocp.pvc_phase(conn, "lab-data"),
                 lambda: ocp.secret_exists(conn, "hf-token"),
                 lambda: ocp.read_token(api, NS)):
        assert out_through(wire, read).method == "GET"


def test_the_proxy_transport_passes_the_client(api: Any, wire: Wire) -> None:
    """``LAB_OCP_TRANSPORT=proxy``: a controller request through the API server's service proxy,
    sent with the client's own request machinery (whose calling convention changed in 37)."""
    t = ocp.ProxyTransport(api, NS)
    payload = json.dumps({"job_id": JID}).encode()
    sent = out_through(wire, lambda: t.request(
        "POST", "/v1/jobs?dry=1&x=a%20b", body=payload,
        headers={"X-Lab-Token": "tok", "Content-Type": "application/json"}, timeout=12.0))
    assert sent.method == "POST"
    assert sent.url.startswith(
        f"{HOST}/api/v1/namespaces/{NS}/services/http:lab-controller:8080/proxy/v1/jobs")
    assert sent.headers["X-Lab-Token"] == "tok"
    # The API server's own auth: ``auth_settings=["BearerToken"]``, whose convention changed in
    # 37 -- dropped, every proxied request would be refused live while the rest stayed green.
    assert sent.headers.get("authorization") == "Bearer not-a-token"
    assert sent_json(sent) == {"job_id": JID}
    raw = b"\x1f\x8b" + bytes(range(256))
    sent = out_through(wire, lambda: t.request(
        "PUT", f"/v1/jobs/{JID}/bundle", body=raw,
        headers={"X-Lab-Token": "tok", "Content-Type": "application/octet-stream"}))
    assert sent.method == "PUT" and sent.body == raw
    sent = out_through(wire, lambda: t.request("GET", "/healthz", headers={"Accept": "a/b"}))
    assert sent.method == "GET" and sent.url.endswith("/proxy/healthz")


def reply(status: int, body: dict[str, Any] | bytes, reason: str,
          content_type: str = "application/json") -> Any:
    """An HTTP answer, as the connection pool hands it to the client (unread)."""
    import urllib3

    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return urllib3.HTTPResponse(body=io.BytesIO(raw), status=status, reason=reason,
                                headers={"Content-Type": content_type}, preload_content=False)


def test_the_proxy_transport_reads_the_answers(api: Any, wire: Wire) -> None:
    """The proxy's answers, through the installed client's response handling (37 returns a
    non-2xx; older clients raise it): the controller's 2xx is read, its own 404 is a controller
    error, and the API server's refusal of the proxy names the permission."""
    c = ocp.ControllerClient(api, NS, "tok")
    assert isinstance(c.transport, ocp.ProxyTransport)
    wire.answers = [reply(200, {"ok": True, "lab_version": "0.14.0"}, "OK")]
    assert c.healthz() == {"ok": True, "lab_version": "0.14.0"}
    assert wire.sent[-1].headers["X-Lab-Token"] == "tok"
    wire.answers = [reply(404, {"error": f"no job {JID}"}, "Not Found")]
    with pytest.raises(ocp.ControllerError) as e:
        c.record(JID)
    assert e.value.status == 404 and f"no job {JID}" in str(e.value)
    forbidden = {"kind": "Status", "code": 403, "status": "Failure",
                 "message": 'services "lab-controller" is forbidden'}
    wire.answers = [reply(403, forbidden, "Forbidden")]
    with pytest.raises(ocp.OcpAuthError, match="get on services/proxy"):
        c.healthz()


def test_the_port_forward_transport_passes_the_client(
    api: Any, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default transport: the controller pod's listing, then the ``pods/portforward``
    websocket, whose creation is stubbed -- reaching it means the generated
    ``connect_get_namespaced_pod_portforward`` call validated. kubernetes 37 reaches the
    websocket by another route (it swaps ``call_api``, 36 swapped ``request``) and hands the
    tunnel back through its legacy-options path: the transport must still get the tunnel."""
    from kubernetes.stream import ws_client

    t = ocp.PortForwardTransport(api, NS)
    sent = out_through(wire, lambda: t._find_pod(5.0))
    assert sent.method == "GET" and sent.url.startswith(f"{HOST}/api/v1/namespaces/{NS}/pods")
    opened: list[str] = []
    pod = "lab-controller-7d9f8-abcde"

    def refused(configuration: Any, url: str, headers: Any = None) -> Any:
        opened.append(url)
        raise Reached()

    monkeypatch.setattr(ws_client, "create_websocket", refused)
    with pytest.raises(ocp.LabError) as e:
        t._connect(pod, 5.0)
    assert opened, _refusal(e.value)
    assert f"/api/v1/namespaces/{NS}/pods/{pod}/portforward" in opened[0]
    assert "ports=8080" in opened[0] and opened[0].startswith("wss://")

    websocket = object()

    class Tunnel:  # ws_client.PortForward, minus its proxy thread over a real websocket
        def __init__(self, ws: Any, ports: list[int]) -> None:
            self.websocket, self.ports = ws, ports

    monkeypatch.setattr(ws_client, "create_websocket", lambda *a, **kw: websocket)
    monkeypatch.setattr(ws_client, "PortForward", Tunnel)
    tunnel = t._connect(pod, 5.0)
    assert isinstance(tunnel, Tunnel) and tunnel.websocket is websocket and tunnel.ports == [8080]
