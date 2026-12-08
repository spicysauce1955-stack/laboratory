"""The laptop -> controller transports (:mod:`lab.openshift.client`).

The port-forward transport is driven end to end against a **real** controller HTTP server
(:func:`lab.openshift.server.make_server` on an ephemeral localhost port). A stub ``kubernetes``
package stands in for the cluster: its ``stream.portforward(...)`` returns an object shaped like
``kubernetes.stream.ws_client.PortForward`` whose ``.socket(8080)`` is one end of a
``socket.socketpair()`` (wrapped, as the real one is), with background threads piping the other
end to a TCP connection to the test server. No cluster is involved, and every tunnel and pipe
thread a test opens is checked closed when it ends.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import sys
import threading
import time
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from test_openshift_controller import JID, JID2, make_spec

from lab.core import LabError
from lab.openshift import client as ocp_client
from lab.openshift.client import (
    ControllerClient,
    ControllerError,
    ControllerUnavailable,
    OcpAuthError,
    PortForwardTransport,
    ProxyTransport,
)
from lab.openshift.server import make_server
from lab.openshift.state import VolumeStore

NS = "team-ns"
TOKEN = "s3cret-lab-token-value"
POD = "lab-controller-7d9f8-abcde"
HINT = "lab openshift setup"


class ApiException(Exception):
    """Shaped like ``kubernetes.client.ApiException``: status, reason, body.

    ``kubernetes.stream``'s ``portforward_call`` wraps every handshake failure as
    ``ApiException(status=0, reason=str(websocket_error))``; a refused upgrade reads
    ``Handshake status 403 Forbidden -+-+- {headers} -+-+- {body}``.
    """

    def __init__(self, status: int, reason: str = "", body: str | None = None) -> None:
        super().__init__(f"({status}) Reason: {reason}")
        self.status, self.reason, self.body = status, reason, body


class ServiceException(ApiException):
    """Shaped like kubernetes' own subclass for a 5xx (``rest.py`` never raises the base class
    for 401/403/404/5xx)."""


class WebSocketBadStatusException(Exception):
    """Shaped like websocket-client's own (``websocket._exceptions``)."""

    def __init__(self, message: str, status_code: int = 0) -> None:
        super().__init__(message)
        self.status_code = status_code


WebSocketBadStatusException.__module__ = "websocket._exceptions"


def _status0(reason: str, wrapped: BaseException | None) -> ApiException:
    """What kubernetes raises for a failure that had no HTTP answer: ``ApiException(status=0)``
    raised *while handling* that failure (``portforward_call``, ``rest.py``), so the failure is
    its ``__context__``. ``wrapped=None``: one raised from nowhere (``rest.py``'s "Cannot prepare
    a request message")."""
    if wrapped is None:
        return ApiException(0, reason)
    try:
        raise wrapped
    except BaseException:  # noqa: BLE001 — only to set __context__
        try:
            raise ApiException(0, reason)  # noqa: B904 — kubernetes raises it exactly like this
        except ApiException as exc:
            return exc
    raise AssertionError("unreachable")


def _handshake(status: int, phrase: str, message: str) -> ApiException:
    body = json.dumps({"kind": "Status", "status": "Failure", "message": message, "code": status})
    reason = f"Handshake status {status} {phrase} -+-+- {{'audit-id': 'a1'}} -+-+- {body}"
    return _status0(reason, WebSocketBadStatusException(reason, status))


def _refused() -> ApiException:
    return _status0("[Errno 111] Connection refused",
                    ConnectionRefusedError(111, "Connection refused"))


def _as_kubernetes_raises(exc: ApiException) -> BaseException:
    """What kubernetes 36 really raises: ``ApiClient.__call_api`` catches the ApiException and
    trips over its empty body, so the caller gets an AttributeError raised while handling it."""
    try:
        raise exc
    except ApiException:
        try:
            exc.body.decode("utf-8")  # type: ignore[union-attr]
        except AttributeError as err:
            return err
    raise AssertionError("unreachable")


# ------------------------------------------------------------------ a fake PortForward


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    """Copy ``src`` -> ``dst`` until EOF, then half-close ``dst``. Like the real proxy thread, it
    keeps draining ``src`` after ``dst`` breaks, so the writer never blocks on a full buffer."""
    broken = False
    try:
        while data := src.recv(1 << 20):
            if not broken:
                try:
                    dst.sendall(data)
                except OSError:
                    broken = True
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class _WrappedSocket:
    """Like ``PortForward._Port._Socket``: not a socket, but forwards everything to one. Records
    the size of every ``sendall`` so the upload's chunking is observable."""

    def __init__(self, sock: socket.socket, sends: list[int]) -> None:
        self._socket = sock
        self._sends = sends

    def __getattr__(self, name: str) -> Any:
        return getattr(self._socket, name)

    def sendall(self, data: Any, *args: Any) -> None:
        self._sends.append(len(data))
        self._socket.sendall(data, *args)


class FakePortForward:
    def __init__(self, target: tuple[str, int], port: int, sends: list[int]) -> None:
        self.port = port
        ours, self._theirs = socket.socketpair()
        self._sock = _WrappedSocket(ours, sends)
        self._tcp = socket.create_connection(target, timeout=10)
        self._tcp.settimeout(None)
        self.closed = threading.Event()
        self.threads = [
            threading.Thread(target=_pipe, args=(self._theirs, self._tcp), daemon=True),
            threading.Thread(target=_pipe, args=(self._tcp, self._theirs), daemon=True),
        ]
        for t in self.threads:
            t.start()

    def socket(self, port: int) -> Any:
        if port != self.port:
            raise ValueError("Invalid port number")
        return self._sock

    def error(self, port: int) -> str | None:
        return None

    def close(self) -> None:
        self.closed.set()
        self._sock.close()

    def finish(self) -> bool:
        """Join the pipe threads; True when both ended. Closes the far ends either way."""
        for t in self.threads:
            t.join(timeout=10)
        for s in (self._theirs, self._tcp):
            s.close()
        return not any(t.is_alive() for t in self.threads)


class _Core:
    """``kubernetes.client.CoreV1Api`` as far as the transport uses it."""

    def __init__(self, api_client: Any, kube: StubKube) -> None:
        self.api_client = api_client
        self._kube = kube

    def list_namespaced_pod(self, namespace: str, **kw: Any) -> Any:
        self._kube.lists.append((namespace, kw))
        reply = self._kube.pods
        if isinstance(reply, list) and reply and isinstance(reply[0], list):
            reply = reply.pop(0) if len(reply) > 1 else reply[0]  # one listing per call
        if isinstance(reply, BaseException):
            raise reply
        return types.SimpleNamespace(items=reply)

    def read_namespaced_secret(self, name: str, namespace: str) -> Any:
        self._kube.secret_reads += 1
        return types.SimpleNamespace(data={"token": base64.b64encode(TOKEN.encode()).decode()})

    def connect_get_namespaced_pod_portforward(self, name: str, namespace: str, **kw: Any) -> Any:
        raise AssertionError("only ever called through kubernetes.stream.portforward")


class StubKube:
    """The stub ``kubernetes`` package; records every pod listing and port-forward."""

    def __init__(self, target: tuple[str, int]) -> None:
        self.target = target
        self.pods: Any = [_pod(POD)]
        self.lists: list[tuple[str, dict[str, Any]]] = []
        self.forwards: list[tuple[Any, str, str, dict[str, Any]]] = []
        self.forward_error: Callable[[str], BaseException | None] = lambda pod: None
        self.forward_hook: Callable[[], Any] | None = None
        self.pfs: list[FakePortForward] = []
        self.sends: list[int] = []
        self.secret_reads = 0

    def portforward(self, api_method: Any, name: str, namespace: str, **kw: Any) -> Any:
        self.forwards.append((api_method, name, namespace, kw))
        err = self.forward_error(name)
        if err is not None:
            raise err
        if self.forward_hook is not None:
            return self.forward_hook()
        pf = FakePortForward(self.target, int(kw["ports"]), self.sends)
        self.pfs.append(pf)
        return pf

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        pkg = types.ModuleType("kubernetes")
        client = types.ModuleType("kubernetes.client")
        stream = types.ModuleType("kubernetes.stream")
        config = types.ModuleType("kubernetes.config")

        class ApiClient:
            def __init__(self, configuration: Any = None) -> None:
                self.configuration = configuration

        client.ApiClient = ApiClient  # type: ignore[attr-defined]
        client.CoreV1Api = lambda api=None: _Core(api, self)  # type: ignore[attr-defined]
        stream.portforward = self.portforward  # type: ignore[attr-defined]
        pkg.client, pkg.stream, pkg.config = client, stream, config  # type: ignore[attr-defined]
        for name, mod in (("kubernetes", pkg), ("kubernetes.client", client),
                          ("kubernetes.stream", stream), ("kubernetes.config", config)):
            monkeypatch.setitem(sys.modules, name, mod)

    def all_closed(self) -> bool:
        """Every tunnel was closed by the client and every pipe thread has ended."""
        return all(pf.closed.wait(5) for pf in self.pfs) and all(pf.finish() for pf in self.pfs)


def _pod(name: str, *, phase: str = "Running", ready: bool = True,
         deleting: bool = False) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        metadata=types.SimpleNamespace(name=name, deletion_timestamp="2026-12-02T10:00:00Z"
                                       if deleting else None),
        status=types.SimpleNamespace(
            phase=phase,
            container_statuses=[types.SimpleNamespace(name="controller", ready=ready)],
        ),
    )


# ------------------------------------------------------------------ fixtures


class Rig:
    def __init__(self, store: VolumeStore, kube: StubKube) -> None:
        self.store = store
        self.kube = kube
        self.api = types.SimpleNamespace(configuration=object())
        self.schedule_broken = False  # makes the controller's schedule reader raise

    def client(self, token: str = TOKEN) -> ControllerClient:
        return ControllerClient(self.api, NS, token,
                                transport=PortForwardTransport(self.api, NS))


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    store = VolumeStore(tmp_path / "volume")
    rigs: list[Rig] = []

    def schedule_reader() -> Any:
        if rigs[0].schedule_broken:
            raise RuntimeError("the schedule ConfigMap is unreadable")
        return None

    srv = make_server(store, token=TOKEN, schedule_reader=schedule_reader, port=0,
                      host="127.0.0.1")
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    kube = StubKube(("127.0.0.1", srv.server_address[1]))
    kube.install(monkeypatch)
    rigs.append(Rig(store, kube))
    try:
        yield rigs[0]
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=10)
        for pf in kube.pfs:
            pf.finish()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ the brief's tests


def test_portforward_round_trip_healthz_and_auth(rig: Rig, capsys: pytest.CaptureFixture[str]
                                                 ) -> None:
    c = rig.client()
    health = c.healthz()
    assert health["ok"] is True and "lab_version" in health
    assert c.schedule() == {"schedule": None}  # a token-guarded route
    assert c.list_jobs() == []

    with pytest.raises(OcpAuthError, match="rejected the lab token") as e:
        rig.client("wrong-token-value").schedule()
    assert "wrong-token-value" not in str(e.value) and TOKEN not in str(e.value)

    # Found the controller by its label, once (the pod name is cached), then one tunnel per
    # request, each to that pod's 8080 through CoreV1Api's port-forward method.
    ns, kw = rig.kube.lists[0]
    assert ns == NS and kw["label_selector"] == "app=lab-controller"
    assert len(rig.kube.lists) == 2  # one per client (the second client lists for itself)
    assert len(rig.kube.forwards) == 4
    for method, pod, ns, kw in rig.kube.forwards:
        assert method.__name__ == "connect_get_namespaced_pod_portforward"
        assert (pod, ns, kw) == (POD, NS, {"ports": "8080"})
        # A throwaway ApiClient on the same configuration: kubernetes.stream swaps the
        # client's `request` during the handshake, which must never hijack the shared one.
        assert method.__self__.api_client is not rig.api
        assert method.__self__.api_client.configuration is rig.api.configuration
    assert rig.kube.all_closed()
    assert TOKEN not in capsys.readouterr().err  # the controller's request log


def test_portforward_uploads_3mib_bundle_intact(rig: Rig) -> None:
    data = os.urandom(3 << 20)
    rig.client().upload_bundle(JID, data)
    stored = (rig.store.job_dir(JID) / "code.tar.gz").read_bytes()
    assert _sha(stored) == _sha(data)
    # Content-Length upload, written to the tunnel in pieces of at most 1 MiB.
    assert sum(rig.kube.sends) >= len(data)
    assert max(rig.kube.sends) <= 1 << 20
    assert rig.kube.all_closed()


def test_portforward_streams_a_download(rig: Rig, tmp_path: Path) -> None:
    rig.store.put_bundle(JID, b"bundle")
    rig.store.put_spec(make_spec(JID))
    data = os.urandom((5 << 20) + 12345)
    run = rig.store.job_dir(JID) / "run"
    run.mkdir(parents=True)
    (run / "big file.bin").write_bytes(data)

    c = rig.client()
    [listed] = c.files(JID, False)
    assert listed["path"] == "run/big file.bin" and listed["sha256"] == _sha(data)
    dest = tmp_path / "out" / "big file.bin"
    c.download(JID, "run/big file.bin", dest)
    assert _sha(dest.read_bytes()) == _sha(data)
    assert list(dest.parent.iterdir()) == [dest]  # no temp file left behind
    assert rig.kube.all_closed()


@pytest.mark.parametrize("pods", [
    [],
    [_pod(POD, ready=False)],
    [_pod(POD, phase="Pending", ready=False)],
    [_pod(POD, deleting=True)],
    [_pod(POD, phase="Succeeded", ready=False)],
])
def test_no_running_controller_pod_is_unavailable(rig: Rig, pods: list[Any]) -> None:
    rig.kube.pods = pods
    with pytest.raises(ControllerUnavailable) as e:
        rig.client().healthz()
    msg = str(e.value)
    assert f"no running lab-controller pod in {NS}" in msg and HINT in msg and "oc get pods" in msg
    assert rig.kube.forwards == []  # nothing to forward to


_FORBIDDEN = _handshake(403, "Forbidden", 'pods "x" is forbidden: cannot create resource '
                                        '"pods/portforward"')


@pytest.mark.parametrize("error", [
    _as_kubernetes_raises(_FORBIDDEN),  # kubernetes 36
    _FORBIDDEN,
    ApiException(403, "Forbidden"),
], ids=["as-raised", "api-exception", "status"])
def test_portforward_forbidden_names_permission(rig: Rig, error: BaseException) -> None:
    rig.kube.forward_error = lambda pod: error
    with pytest.raises(OcpAuthError) as e:
        rig.client().record(JID)
    msg = str(e.value)
    assert "create on pods/portforward" in msg and NS in msg and "oc login" in msg
    assert TOKEN not in msg


def test_transport_selection_env(monkeypatch: pytest.MonkeyPatch) -> None:
    api = types.SimpleNamespace(configuration=object())
    monkeypatch.delenv("LAB_OCP_TRANSPORT", raising=False)
    assert isinstance(ocp_client.make_transport(api, NS), PortForwardTransport)  # the default
    monkeypatch.setenv("LAB_OCP_TRANSPORT", "proxy")
    assert isinstance(ocp_client.make_transport(api, NS), ProxyTransport)
    monkeypatch.setenv("LAB_OCP_TRANSPORT", " PortForward ")
    assert isinstance(ocp_client.make_transport(api, NS), PortForwardTransport)
    monkeypatch.setenv("LAB_OCP_TRANSPORT", "route")
    with pytest.raises(LabError) as e:
        ocp_client.make_transport(api, NS)
    assert "LAB_OCP_TRANSPORT" in str(e.value)
    assert "portforward" in str(e.value) and "proxy" in str(e.value)
    # Constructed directly, a client keeps the service proxy it always had.
    assert isinstance(ControllerClient(api, NS, "t").transport, ProxyTransport)


# ------------------------------------------------------------------ wiring and error parity


def test_controller_client_picks_the_transport_from_the_environment(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LAB_OCP_TRANSPORT", raising=False)
    c = ocp_client.controller_client(rig.api, NS)
    assert isinstance(c.transport, PortForwardTransport) and c.healthz()["ok"] is True
    monkeypatch.setenv("LAB_OCP_TRANSPORT", "proxy")
    assert isinstance(ocp_client.controller_client(rig.api, NS).transport, ProxyTransport)
    reads = rig.kube.secret_reads
    monkeypatch.setenv("LAB_OCP_TRANSPORT", "bogus")
    with pytest.raises(LabError, match="LAB_OCP_TRANSPORT"):
        ocp_client.controller_client(rig.api, NS)
    assert rig.kube.secret_reads == reads  # refused before touching the cluster
    assert rig.kube.all_closed()


def test_controller_answers_map_the_same_over_the_portforward(rig: Rig) -> None:
    """The controller's own answers keep the error kinds the backend acts on."""
    c = rig.client()
    with pytest.raises(ControllerError) as e404:  # no record: "no news", not unavailable
        c.record(JID)
    assert e404.value.status == 404 and "no such job" in str(e404.value)
    assert not isinstance(e404.value, ControllerUnavailable)

    with pytest.raises(ControllerError) as e412:  # a spec before its bundle
        c.put_spec(make_spec(JID2))
    assert e412.value.status == 412

    c.upload_bundle(JID, b"bundle")
    c.put_spec(make_spec(JID))
    assert c.record(JID)["state"] == "queued"
    with pytest.raises(ControllerError) as e409:  # the job already exists
        c.put_spec(make_spec(JID))
    assert e409.value.status == 409
    with pytest.raises(ControllerError) as e409b:  # its code cannot change
        c.upload_bundle(JID, b"other bundle")
    assert e409b.value.status == 409

    with pytest.raises(ControllerError) as e400:
        c.logs("not-a-job-id", 5)
    assert e400.value.status == 400

    rig.schedule_broken = True  # unknown, not a 500 (F19): said in the answer
    out = c.schedule()
    assert out["schedule"] is None and "the schedule ConfigMap is unreadable" in \
        out["schedule_error"]

    def broken() -> list[str]:
        raise RuntimeError("the volume went away")

    rig.store.job_ids = broken  # type: ignore[method-assign]
    with pytest.raises(ControllerUnavailable, match="HTTP 500"):  # the controller's own 500
        c.list_jobs()
    assert rig.kube.all_closed()


@pytest.mark.parametrize("error, kind, text", [
    (_as_kubernetes_raises(_handshake(401, "Unauthorized", "Unauthorized")), OcpAuthError,
     "expired"),
    (_handshake(401, "Unauthorized", "Unauthorized"), OcpAuthError, "expired"),
    (ApiException(401, "Unauthorized"), OcpAuthError, "expired"),
    (_handshake(500, "Internal Server Error", "error dialing backend: dial tcp: i/o timeout"),
     ControllerUnavailable, "error dialing backend"),
    (_refused(), ControllerUnavailable, "Connection refused"),
    (_as_kubernetes_raises(_refused()), ControllerUnavailable, "Connection refused"),
    (ConnectionResetError("reset"), ControllerUnavailable, "ConnectionResetError"),
])
def test_portforward_handshake_failures(rig: Rig, error: BaseException, kind: type[LabError],
                                        text: str) -> None:
    rig.kube.forward_error = lambda pod: error
    with pytest.raises(kind) as e:
        rig.client().healthz()
    assert text in str(e.value) and TOKEN not in str(e.value)
    if kind is OcpAuthError:
        assert "oc login" in str(e.value)


def test_a_tls_failure_through_the_proxy_is_unavailable_too() -> None:
    """kubernetes wraps a urllib3 SSLError as a status-0 ApiException, then raises the
    AttributeError above while handling it: still "no answer", over either transport."""

    class Api:
        def call_api(self, *a: Any, **kw: Any) -> Any:
            raise _as_kubernetes_raises(ApiException(0, "SSLError\ncertificate verify failed"))

    with pytest.raises(ControllerUnavailable):
        ControllerClient(Api(), NS, "t").record(JID)


def test_listing_pods_forbidden_names_its_permission(rig: Rig) -> None:
    body = json.dumps({"kind": "Status", "code": 403, "message": "forbidden"})
    rig.kube.pods = ApiException(403, "Forbidden", body)
    with pytest.raises(OcpAuthError, match="list on pods"):
        rig.client().healthz()
    rig.kube.pods = ApiException(404, "Not Found", json.dumps({"kind": "Status", "code": 404}))
    with pytest.raises(ControllerUnavailable):  # never a controller-level 404 ("no record")
        rig.client().record(JID)
    rig.kube.pods = ConnectionResetError("reset")
    with pytest.raises(ControllerUnavailable):
        rig.client().healthz()


def test_a_short_request_bounds_finding_the_pod_too(rig: Rig) -> None:
    """Task 14 review: `lab status`'s `last_log_line` asks with a short timeout, but the pod
    listing in front of the tunnel used the ordinary 60 s regardless."""
    with pytest.raises(ControllerError):  # no such job: the point is the listing before it
        rig.client().logs("20261202-101500-a1b2c3", 5, timeout=5.0)
    [(_ns, kw)] = rig.kube.lists
    assert kw["_request_timeout"] == (5.0, 5.0)
    rig.client().healthz()
    assert rig.kube.lists[-1][1]["_request_timeout"] == (10.0, 60.0)  # ordinary: unchanged


def test_a_replaced_controller_pod_is_found_again(rig: Rig) -> None:
    """The pod name is cached per client; when that pod is gone (a rollout), list once more."""
    rig.kube.pods = [[_pod(POD)], [_pod("lab-controller-new-x1")]]
    c = rig.client()
    assert c.healthz()["ok"] is True
    rig.kube.forward_error = lambda pod: (_handshake(404, "Not Found", "pod not found")
                                          if pod == POD else None)
    assert c.healthz()["ok"] is True
    assert [f[1] for f in rig.kube.forwards] == [POD, POD, "lab-controller-new-x1"]
    assert len(rig.kube.lists) == 2
    assert c.healthz()["ok"] is True and len(rig.kube.lists) == 2  # the new name is cached
    assert rig.kube.all_closed()


def test_a_handshake_that_never_answers_times_out_and_is_cleaned_up(rig: Rig) -> None:
    """kubernetes' websocket handshake has no timeout of its own: the transport bounds it, and
    a tunnel that opens after the caller gave up is closed, not leaked."""
    release = threading.Event()
    late_closed = threading.Event()

    class LatePortForward:
        def close(self) -> None:
            late_closed.set()

    def hang() -> Any:
        release.wait(10)
        return LatePortForward()

    rig.kube.forward_hook = hang
    t0 = time.monotonic()
    with pytest.raises(ControllerUnavailable, match="0.3s"):
        PortForwardTransport(rig.api, NS).request("GET", "/healthz", timeout=0.3)
    assert time.monotonic() - t0 < 5
    release.set()
    assert late_closed.wait(5)
    deadline = time.monotonic() + 5
    while any(t.name.startswith("lab-ocp-portforward") for t in threading.enumerate()):
        assert time.monotonic() < deadline, "the handshake thread outlived its tunnel"
        time.sleep(0.01)


def test_a_partially_read_download_still_closes_the_tunnel(rig: Rig, tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch
                                                            ) -> None:
    rig.store.put_bundle(JID, b"bundle")
    rig.store.put_spec(make_spec(JID))
    run = rig.store.job_dir(JID) / "run"
    run.mkdir(parents=True)
    (run / "big.bin").write_bytes(os.urandom(4 << 20))
    full = os.open("/dev/full", os.O_WRONLY)  # the local disk fails mid-download
    monkeypatch.setattr(ocp_client.tempfile, "mkstemp",
                        lambda **kw: (full, str(tmp_path / "o" / ".x.part")))
    with pytest.raises(LabError, match="No space left"):
        rig.client().download(JID, "run/big.bin", tmp_path / "o" / "big.bin")
    assert rig.kube.all_closed()


class ScriptedPortForward:
    """A tunnel whose far end reads one request's head, answers ``reply`` verbatim and closes:
    for the answers a real controller never gives (a short body, none at all)."""

    def __init__(self, reply: bytes, error: str | None = None) -> None:
        self._ours, self._theirs = socket.socketpair()
        self._error = error
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._serve, args=(reply,), daemon=True)
        self.thread.start()

    def _serve(self, reply: bytes) -> None:
        buf = b""
        try:
            while b"\r\n\r\n" not in buf and (chunk := self._theirs.recv(65536)):
                buf += chunk
            self._theirs.sendall(reply)
        except OSError:
            pass
        finally:
            self._theirs.close()

    def socket(self, port: int) -> Any:
        return self._ours

    def error(self, port: int) -> str | None:
        return self._error

    def close(self) -> None:
        self.closed.set()
        self._ours.close()

    def finished(self) -> bool:
        self.thread.join(timeout=10)
        return self.closed.is_set() and not self.thread.is_alive()


def test_a_body_cut_off_is_unavailable_never_a_short_file(rig: Rig, tmp_path: Path) -> None:
    """``http.client`` ends a short Content-Length body *silently* on ``read(amt)``: the
    transport must call it a cut-off, never hand back a truncated file as complete."""
    head = (b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n"
            b"Content-Length: 100\r\n\r\n")
    short = ScriptedPortForward(head + b"x" * 40)
    rig.kube.forward_hook = lambda: short
    dest = tmp_path / "o" / "results.csv"
    with pytest.raises(ControllerUnavailable, match="cut off"):
        rig.client().download(JID, "run/results.csv", dest)
    assert not dest.exists() and list(dest.parent.iterdir()) == []
    assert short.finished()

    short_json = ScriptedPortForward(head.replace(b"octet-stream", b"json") + b'{"state": ')
    rig.kube.forward_hook = lambda: short_json
    with pytest.raises(ControllerUnavailable, match="cut off"):
        rig.client().record(JID)
    assert short_json.finished()


def test_no_answer_through_the_tunnel_is_unavailable_and_says_why(rig: Rig) -> None:
    """The pod's port refused the connection: the kubelet's error-channel text is the cause."""
    silent = ScriptedPortForward(b"", error="error forwarding port 8080 to pod x: connection "
                                            "refused")
    rig.kube.forward_hook = lambda: silent
    with pytest.raises(ControllerUnavailable) as e:
        rig.client().healthz()
    assert "connection refused" in str(e.value) and "port-forward" in str(e.value)
    assert silent.finished()


# ------------------------------------------------------------------ Task 13: error classification


def _linked(outer: BaseException, *, cause: BaseException | None = None,
            context: BaseException | None = None) -> BaseException:
    outer.__cause__, outer.__context__ = cause, context
    return outer


def _urllib3_disconnect() -> BaseException:
    """What urllib3 raises when the server hangs up: ``MaxRetryError`` caused by a never-raised
    ``ProtocolError`` (a dead end), with the real ``RemoteDisconnected`` only as its context."""
    import http.client

    return _linked(RuntimeError("Max retries exceeded"), cause=ValueError("Connection aborted."),
                   context=http.client.RemoteDisconnected("Remote end closed connection"))


def _real_api_errors() -> list[BaseException]:
    """The subclasses the locked kubernetes really raises for these statuses (the CI installs the
    extra; without it the stand-in subclass above covers the shape)."""
    try:
        from kubernetes.client.exceptions import NotFoundException
        from kubernetes.client.exceptions import ServiceException as RealServiceException
    except ImportError:
        return []
    return [RealServiceException(status=503, reason="Service Unavailable"),
            RealServiceException(status=500, reason="Internal Server Error"),
            NotFoundException(status=404, reason="Not Found")]


_BUGS = [
    TypeError("portforward() got an unexpected keyword argument 'ports'"),
    AttributeError("'NoneType' object has no attribute 'socket'"),
    KeyError("items"),
    _linked(RuntimeError("wrapped"), cause=ValueError("not a network error")),
    # status 0 is no answer: judged by what it wraps
    _status0("create_websocket() got an unexpected keyword argument 'x'",
             TypeError("create_websocket() got an unexpected keyword argument 'x'")),
    _as_kubernetes_raises(_status0("unexpected", KeyError("sec-websocket-protocol"))),
    _status0("Cannot prepare a request message for provided arguments.", None),
]
_NETWORK = [
    _refused(),
    _as_kubernetes_raises(_status0("SSLError", ssl.SSLError(1, "certificate verify failed"))),
    _status0("Handshake status 502", WebSocketBadStatusException("Handshake status 502", 502)),
    ApiException(502, "Bad Gateway"),
    ServiceException(503, "Service Unavailable"),
    *_real_api_errors(),
    ConnectionRefusedError(111, "Connection refused"),
    TimeoutError("timed out"),
    socket.timeout("timed out"),
    OSError(101, "Network is unreachable"),
    WebSocketBadStatusException("Handshake status 502 Bad Gateway"),
    _linked(RuntimeError("wrapped"), cause=ConnectionResetError("reset")),
    _urllib3_disconnect(),
]


@pytest.mark.parametrize("error", _BUGS, ids=lambda e: f"{type(e).__name__}-{str(e)[:20]}")
def test_unexpected_open_error_is_a_lab_error_not_unavailable(rig: Rig, error: BaseException
                                                              ) -> None:
    """A bug in the port-forward open path or the pod lookup is not "the controller is down":
    ``lab wait`` treats unavailable as no news and would poll on it silently, forever."""
    rig.kube.forward_error = lambda pod: error
    with pytest.raises(LabError) as opened:
        rig.client().healthz()
    assert not isinstance(opened.value, (ControllerUnavailable, OcpAuthError))
    assert str(opened.value).startswith(
        f"opening a port-forward to the lab controller pod {POD} failed: {type(error).__name__}")

    rig.kube.forward_error = lambda pod: None
    rig.kube.pods = error
    with pytest.raises(LabError) as found:
        rig.client().healthz()
    assert not isinstance(found.value, (ControllerUnavailable, OcpAuthError))
    assert str(found.value).startswith(
        f"finding the lab-controller pod failed: {type(error).__name__}")
    assert TOKEN not in str(opened.value) + str(found.value)


def test_a_lab_error_from_inside_is_re_raised_unchanged(rig: Rig) -> None:
    mine = LabError("the lab's own refusal")
    rig.kube.forward_error = lambda pod: mine
    with pytest.raises(LabError) as opened:
        rig.client().healthz()
    assert opened.value is mine
    rig.kube.forward_error = lambda pod: None
    rig.kube.pods = mine
    with pytest.raises(LabError) as found:
        rig.client().healthz()
    assert found.value is mine


@pytest.mark.parametrize("error", _NETWORK, ids=lambda e: f"{type(e).__name__}-{str(e)[:20]}")
def test_api_or_socket_error_is_unavailable(rig: Rig, error: BaseException) -> None:
    rig.kube.forward_error = lambda pod: error
    with pytest.raises(ControllerUnavailable, match="port-forward to the lab controller pod"):
        rig.client().healthz()
    rig.kube.forward_error = lambda pod: None
    rig.kube.pods = error
    with pytest.raises(ControllerUnavailable):
        rig.client().healthz()


def test_default_client_picks_portforward_by_default_and_proxy_on_request(
    real_ocp_default_client: Callable[[], ControllerClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real ``default_client`` -- the one every backend call goes through -- wires the
    transport ``LAB_OCP_TRANSPORT`` picks. Dropping its ``transport=`` would silently fall back to
    the service proxy, which cannot reach the controller on a hosted control plane."""
    from lab.openshift import kube

    api = types.SimpleNamespace(configuration=object())
    contexts: list[str | None] = []
    reads: list[tuple[Any, str]] = []
    monkeypatch.setitem(sys.modules, "kubernetes", types.ModuleType("kubernetes"))  # the extra
    monkeypatch.setattr(kube, "api_client",
                        lambda *, context=None, in_cluster=False: (contexts.append(context), api)[1])
    monkeypatch.setattr(ocp_client, "ocp_context", lambda: "ocp")
    monkeypatch.setattr(ocp_client, "ocp_namespace", lambda context=None: NS)
    monkeypatch.setattr(ocp_client, "read_token",
                        lambda a, ns: (reads.append((a, ns)), TOKEN)[1])
    monkeypatch.setattr(ocp_client, "_TOKENS", {})  # this process's token cache, restored after

    monkeypatch.delenv("LAB_OCP_TRANSPORT", raising=False)
    c = real_ocp_default_client()
    assert isinstance(c.transport, PortForwardTransport)
    assert (c.transport.api, c.transport.namespace, c.namespace) == (api, NS, NS)
    assert contexts == ["ocp"] and TOKEN not in repr(c)

    monkeypatch.setenv("LAB_OCP_TRANSPORT", "proxy")
    p = real_ocp_default_client()
    assert isinstance(p.transport, ProxyTransport)
    assert (p.transport.api, p.transport.namespace) == (api, NS)
    assert reads == [(api, NS)]  # the token is read once per process, whatever the transport

    monkeypatch.setenv("LAB_OCP_TRANSPORT", "route")
    with pytest.raises(LabError, match="LAB_OCP_TRANSPORT"):
        real_ocp_default_client()
    assert contexts == ["ocp", "ocp"]  # refused before the kubeconfig was even read


# ------------------------------------------------------------------ the real kubernetes client


def test_real_kubernetes_portforward_end_to_end(tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """The *real* ``kubernetes.stream.PortForward`` (its socket wrapper, proxy thread and close
    semantics) under ``http.client``, against a localhost fake API server that speaks the
    port-forward channel protocol and relays to a real controller server.

    Every tunnel is held for the whole test (so no GC pass can tidy up after the transport):
    each websocket must end closed **by the client**. Before the transport closed them itself,
    half were left open whenever the far end closed first, until some later GC.
    """
    pytest.importorskip("kubernetes")
    import kubernetes.stream as kstream
    from fakes.fake_portforward_apiserver import FakePortForwardApiServer
    from kubernetes import client as k8s

    store = VolumeStore(tmp_path / "volume")
    srv = make_server(store, token=TOKEN, schedule_reader=lambda: None, port=0,
                      host="127.0.0.1")
    serving = threading.Thread(target=srv.serve_forever, daemon=True)
    serving.start()
    fake = FakePortForwardApiServer(("127.0.0.1", srv.server_address[1]), pod=POD)
    tunnels: list[Any] = []
    real_portforward = kstream.portforward

    def recording(*args: Any, **kwargs: Any) -> Any:
        pf = real_portforward(*args, **kwargs)
        tunnels.append(pf)
        return pf

    monkeypatch.setattr(kstream, "portforward", recording)
    cfg = k8s.Configuration()
    cfg.host = fake.url
    api = k8s.ApiClient(configuration=cfg)
    try:
        c = ControllerClient(api, NS, TOKEN, transport=PortForwardTransport(api, NS))
        assert c.healthz()["ok"] is True
        bundle = os.urandom(3 << 20)
        c.upload_bundle(JID, bundle)
        assert _sha((store.job_dir(JID) / "code.tar.gz").read_bytes()) == _sha(bundle)
        c.put_spec(make_spec(JID))
        with pytest.raises(OcpAuthError, match="rejected the lab token"):
            ControllerClient(api, NS, "wrong-token-value",
                             transport=PortForwardTransport(api, NS)).record(JID)
        big = os.urandom((6 << 20) + 7)
        (store.job_dir(JID) / "run").mkdir()
        (store.job_dir(JID) / "run" / "big.bin").write_bytes(big)
        dest = tmp_path / "out" / "big.bin"
        c.download(JID, "run/big.bin", dest)
        assert _sha(dest.read_bytes()) == _sha(big)

        fake.refuse = 403  # the real client's shape of a refused upgrade
        with pytest.raises(OcpAuthError, match="create on pods/portforward"):
            c.healthz()

        assert len(tunnels) == 5  # the refused upgrade never became one
        assert all(pf.websocket.sock is None for pf in tunnels)  # closed by us, not by GC
        assert not [t for t in threading.enumerate()
                    if t.name.startswith("Kubernetes port forward proxy")]
        lists = [p for p in fake.requests if not p.split("?")[0].endswith("/portforward")]
        assert len(lists) == 2  # once per client: the pod name is cached
        assert all("labelSelector=app%3Dlab-controller" in p for p in lists)
        assert f"/api/v1/namespaces/{NS}/pods/{POD}/portforward?ports=8080" in fake.requests
    finally:
        all_done = fake.close()
        srv.shutdown()
        srv.server_close()
        serving.join(timeout=10)
    assert all_done


def test_real_kubernetes_5xx_and_404_while_finding_the_pod_are_unavailable(
    tmp_path: Path,
) -> None:
    """The locked kubernetes raises ``ServiceException`` / ``NotFoundException`` -- subclasses,
    never the base ``ApiException`` -- for these statuses. A 5xx blip while finding the
    controller pod is "unavailable" (``lab wait`` keeps waiting), not a bug that aborts it."""
    pytest.importorskip("kubernetes")
    from fakes.fake_portforward_apiserver import FakePortForwardApiServer
    from kubernetes import client as k8s

    store = VolumeStore(tmp_path / "volume")
    srv = make_server(store, token=TOKEN, schedule_reader=lambda: None, port=0,
                      host="127.0.0.1")
    serving = threading.Thread(target=srv.serve_forever, daemon=True)
    serving.start()
    fake = FakePortForwardApiServer(("127.0.0.1", srv.server_address[1]), pod=POD)
    cfg = k8s.Configuration()
    cfg.host = fake.url
    api = k8s.ApiClient(configuration=cfg)
    try:
        for status in (503, 500, 404):
            fake.fail_list = status
            c = ControllerClient(api, NS, TOKEN, transport=PortForwardTransport(api, NS))
            with pytest.raises(ControllerUnavailable) as e:
                c.healthz()
            assert TOKEN not in str(e.value)
        fake.fail_list = None
        c = ControllerClient(api, NS, TOKEN, transport=PortForwardTransport(api, NS))
        assert c.healthz()["ok"] is True  # and back once the API server recovers
    finally:
        all_done = fake.close()
        srv.shutdown()
        srv.server_close()
        serving.join(timeout=10)
    assert all_done


# ------------------------------------------------------------------ Task 18 #3: a stalled controller


def test_controller_health_reaches_a_not_ready_pod_and_reads_its_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A controller whose tick has stalled answers /healthz with 503, so its readiness probe
    fails and it is NotReady -- the ordinary client skips it ("no running pod"). The doctor's
    health read goes to a Running pod whether Ready or not, and gets the 503's body."""
    from datetime import UTC, datetime, timedelta

    stale = datetime.now(UTC) - timedelta(hours=1)
    srv = make_server(VolumeStore(tmp_path), token=TOKEN, schedule_reader=lambda: None, port=0,
                      host="127.0.0.1", last_tick_reader=lambda: stale)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    kube = StubKube(("127.0.0.1", srv.server_address[1]))
    kube.install(monkeypatch)
    kube.pods = [_pod(POD, ready=False)]
    api = types.SimpleNamespace(configuration=object())
    try:
        with pytest.raises(ControllerUnavailable, match="no running lab-controller pod"):
            ControllerClient(api, NS, TOKEN, transport=PortForwardTransport(api, NS)).healthz()
        status, body = ocp_client.controller_health(ocp_client.Conn(api, NS, None, ""))
        assert status == 503 and body is not None
        assert body["reason"] == "tick stale" and body["last_tick_at"] == stale.isoformat()
        assert [f[1] for f in kube.forwards] == [POD]
        kube.pods = [_pod(POD, ready=False, deleting=True), _pod("x", phase="Pending",
                                                                  ready=False)]
        with pytest.raises(ControllerUnavailable):
            ocp_client.controller_health(ocp_client.Conn(api, NS, None, ""))
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=10)
        assert kube.all_closed()


def test_a_503_from_the_controller_keeps_its_reply_for_the_caller() -> None:
    err = ocp_client._error_from(503, json.dumps({"ok": False, "reason": "tick stale",
                                                  "last_tick_at": "2026-12-02T10:00:00+00:00",
                                                  "error": "tick stale: ..."}),
                                 "Service Unavailable", "the controller health check",
                                 needs="create on pods/portforward")
    assert isinstance(err, ControllerUnavailable)
    assert err.reply == {"ok": False, "reason": "tick stale",
                         "last_tick_at": "2026-12-02T10:00:00+00:00", "error": "tick stale: ..."}


def test_closing_a_response_with_no_tunnel_joins_no_thread() -> None:
    """A response with no tunnel (a direct HTTP transport) must not go looking for one. With
    ``None``, ``_proxy_thread`` matched any thread whose target has no ``__self__`` -- the main
    thread among them -- and the close joined it for ``_REAP_TIMEOUT``. Serial callers were the
    main thread and skipped themselves; the concurrent ``results --to`` (L-5) waited 5 s a file."""
    from lab.openshift import client as ocp_client

    assert ocp_client._proxy_thread(None) is None
    took: list[float] = []

    def close_from_a_worker() -> None:
        t0 = time.monotonic()
        ocp_client._close_tunnel(None)
        took.append(time.monotonic() - t0)

    t = threading.Thread(target=close_from_a_worker)
    t.start()
    t.join(ocp_client._REAP_TIMEOUT + 5)
    assert took and took[0] < 1.0
