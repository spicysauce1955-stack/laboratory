"""The laptop's client for the in-cluster controller's HTTP API (:mod:`lab.openshift.server`).

There is no Route or Ingress: requests travel over a :class:`Transport` with the researcher's own
kubeconfig credentials, and carry the controller's shared token in ``X-Lab-Token`` (read once per
process from Secret ``lab-controller-token``). ``LAB_OCP_TRANSPORT`` picks the transport:

* ``portforward`` (default) -- :class:`PortForwardTransport`: a ``pods/portforward`` tunnel to the
  Running ``app=lab-controller`` pod, HTTP/1.1 spoken over the forwarded socket. It goes API
  server -> kubelet -> the pod's network namespace, so it works where the API server cannot reach
  pod IPs (a hosted control plane; a NetworkPolicy) -- the case that made it the default.
* ``proxy`` -- :class:`ProxyTransport`: the API server's **service proxy**. The generated
  ``connect_*_service_proxy`` methods cannot carry a request body, so it goes through
  ``ApiClient.call_api`` with ``_preload_content=False``.

Errors come back as three :class:`~lab.core.LabError` kinds the backend acts on differently, the
same over either transport:

* :class:`OcpAuthError` -- the API server refused us (401/403: the ``oc login`` token expired, or
  the user lacks ``services/proxy`` / ``pods/portforward``), or the controller refused the lab
  token. Always names ``oc login``. A one-shot ``lab status`` reports it; ``lab wait`` treats it
  as "no news yet".
* :class:`ControllerUnavailable` -- the proxy answered 502/503/504, the ``lab-controller``
  Service or a Ready pod does not exist, a tunnel would not open or broke, or there was no answer
  at all. Status falls back to the recorded state.
* :class:`ControllerError` -- the controller answered with any other error (``status`` set).
  :class:`WorkloadBroken` is the one 503 that is the controller's answer, not an outage: a
  workload it cannot load (``"broken": true`` in the body). Waiting does not help.

Anything else -- an exception that is neither an API answer nor the network's (a bug, an
incompatible ``kubernetes``) -- is a plain :class:`~lab.core.LabError` naming what failed: never
"unavailable", which ``lab wait`` treats as no news and would poll on silently.

Like :mod:`lab.openshift.kube`, this module imports ``kubernetes`` only **inside function
bodies**, so it imports without the ``openshift`` extra. The token is never logged, never put in
an exception message, and never written anywhere.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol, TypeVar, cast
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from lab.core import LabError
from lab.events.sanitize import mask_text

if TYPE_CHECKING:
    from lab.openshift.objects import OcpJobSpec
    from lab.openshift.workload.model import WorkloadSpec

SERVICE = "lab-controller"
PORT = 8080
TOKEN_SECRET = "lab-controller-token"
TOKEN_KEY = "token"
CANCEL_CONFIGMAP = "lab-cancel"  # == lab.openshift.kube.CANCEL_CONFIGMAP (pinned by a test)
#: The controller refuses a larger bundle (``server.MAX_BUNDLE_BYTES``); refuse it before sending.
MAX_BUNDLE_BYTES = 512 << 20
#: ``/logs?tail=`` is clamped to this by the controller; it is what "the whole log" can mean.
MAX_LOG_TAIL = 100_000
#: Points asked for per ``/metrics`` page (the controller's default; it caps a page at 20000).
METRICS_PAGE = 5000
_TIMEOUT = 60.0  # read timeout (s) of an ordinary request
_TRANSFER_TIMEOUT = 900.0  # bundle uploads and file downloads
_VERSION_PROBE_TIMEOUT = 10.0  # asking a controller its version, for an error message
_CONNECT_TIMEOUT = 10.0  # the TCP connect to the API server (proxy; the pod listing)
#: Bound on opening a port-forward (TLS + upgrade, the API server dialling the kubelet).
_OPEN_TIMEOUT = 30.0
#: How long closing a tunnel waits for kubernetes' proxy thread to finish the websocket close.
_REAP_TIMEOUT = 5.0
_CHUNK = 1 << 20
#: ``LAB_OCP_TRANSPORT`` values; the first is the default.
TRANSPORTS = ("portforward", "proxy")
CONTROLLER_SELECTOR = "app=lab-controller"
_NO_POD_HINT = "run `lab openshift setup` / check `oc get pods`"

ReleaseOutcome = Literal["confirmed", "failed", "unknown", "in_progress"]

_LOGIN_HINT = "log in again: oc login"


class OcpAuthError(LabError):
    """The cluster or the controller refused our credentials. The message always says how to
    fix it (``oc login``), and never carries the token."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail if _LOGIN_HINT in detail else f"{detail} ({_LOGIN_HINT})")


class OcpContextError(LabError):
    """A job-scoped command refused because the kubeconfig no longer reaches the cluster the job
    was submitted to (:func:`job_api`, R29/I3): a local configuration problem, fixable while a
    ``lab wait`` waits -- never the job's news, never a timeout (final2 M3)."""


def without_login_hint(message: str) -> str:
    """``message`` without the ``(log in again: oc login)`` an :class:`OcpAuthError` appends, for
    a caller that words the remedy itself."""
    return message.replace(f" ({_LOGIN_HINT})", "")


#: ``lab doctor``'s ``ocp_controller`` and ``lab status`` call the controller's ticks failing once
#: this many in a row hit a tick-wide failure: its schedule or cancel list unreadable, its Jobs
#: unlistable (``consecutive_failed_ticks`` on ``/healthz`` and a job's record, F16).
FAILED_TICKS_WARN = 3
PROXY_TICK_HINT = ("the controller's API calls are going through the egress proxy — see "
                   "LAB_OCP_HTTPS_PROXY / NO_PROXY in the guide")
SCHEDULE_TICK_HINT = "check the schedule: lab openshift window show / window set"
LOGS_TICK_HINT = "check the controller's logs: kubectl logs deploy/lab-controller"
#: How a connection through a proxy that failed reads in the client's error (urllib3's
#: ``ProxyError('Unable to connect to proxy', OSError('Tunnel connection failed: 403 ...'))``),
#: lower-cased. Not the bare word "proxy": a service-proxy transport error, or any message that
#: merely mentions one, is not the egress proxy (Task 25 review).
_PROXY_ERROR_SHAPES = ("unable to connect to proxy", "proxyerror", "tunnel connection failed")
#: The longest last-tick error the laptop repeats (the controller's own cap; an older or foreign
#: controller may send more).
TICK_ERROR_SHOWN_MAX = 300


def failing_ticks(count: Any, error: Any) -> tuple[int, str] | None:
    """``(count, last error)`` when the controller says its last ``count`` >=
    :data:`FAILED_TICKS_WARN` ticks failed tick-wide; ``None`` otherwise -- and from a controller
    older than these fields, which sends neither.

    The error is masked here, then cut to :data:`TICK_ERROR_SHOWN_MAX`, whatever the controller
    did (FR-J1): this controller masks its own, an older or foreign one may not, and everything
    downstream -- ``lab doctor``, the ``lab status`` stderr line, the manifest's
    ``controller_problem`` -- prints or stores this text."""
    if isinstance(count, bool) or not isinstance(count, int) or count < FAILED_TICKS_WARN:
        return None
    if not (isinstance(error, str) and error.strip()):
        return count, "the controller did not say why"
    return count, mask_text(error)[:TICK_ERROR_SHOWN_MAX]


def tick_failure_hint(error: str) -> str:
    """What to do about failing ticks whose last error is ``error``: the egress proxy when the
    error has a failed proxy connection's shape (:data:`_PROXY_ERROR_SHAPES`), the schedule when
    the controller could not read or parse it, else the controller's logs."""
    low = error.lower()
    if any(shape in low for shape in _PROXY_ERROR_SHAPES):
        return PROXY_TICK_HINT
    if low.startswith("schedule unreadable"):
        return SCHEDULE_TICK_HINT
    return LOGS_TICK_HINT


def kubeconfig_present() -> bool:
    """Whether a kubeconfig file exists where the Kubernetes client looks (``KUBECONFIG``'s
    paths, else ``~/.kube/config``), without reading it: "this machine has no cluster" and "its
    cluster login is broken" are different news."""
    raw = os.environ.get("KUBECONFIG", "~/.kube/config")
    return any(Path(p).expanduser().is_file() for p in raw.split(os.pathsep) if p.strip())


class ControllerUnavailable(LabError):
    """The controller could not be reached (502/503/504, no Service, no answer). ``reply`` is
    the answer's JSON object when there was one (a stalled controller's 503 ``/healthz`` says
    since when it has not ticked)."""

    reply: dict[str, Any] | None = None


class ControllerError(LabError):
    """The controller answered with an error. ``status`` is the HTTP status; ``reply`` the
    answer's JSON object, when there was one."""

    reply: dict[str, Any] | None = None

    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(message if status is None else f"HTTP {status}: {message}")
        self.status = status


class WorkloadBroken(ControllerError):
    """The controller cannot load the workload (its 503 says ``"broken": true``): final news,
    not an outage -- unlike :class:`ControllerUnavailable`, waiting does not help (I-3)."""


class WorkloadsUnsupported(LabError):
    """The controller has no ``/v1/workloads`` routes (older than workloads, or started without
    them): an upgrade fixes it, not a retry."""


class CancelResult(NamedTuple):
    outcome: ReleaseOutcome
    detail: str
    #: The ``lab-segment`` numbers of the segment Jobs the cancel released (``()``: none, or
    #: unlabelled): which segment a recorded release is about, whatever the manifest last saw.
    segments: tuple[int, ...] = ()


# ---------------------------------------------------------------- error mapping


def _chain(exc: BaseException) -> list[BaseException]:
    """``exc`` and what it was raised from or while handling, outermost first."""
    out: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and len(out) < 8 and all(cur is not e for e in out):
        out.append(cur)
        cur = cur.__cause__ or cur.__context__
    return out


def _is_transport_error(exc: BaseException) -> bool:
    """No HTTP answer at all: a socket/TLS/pool failure, or the client's status-0 ApiException.

    kubernetes (36) wraps a TLS or websocket failure as ``ApiException(status=0, reason=...)``
    and then ``ApiClient.__call_api`` trips over that exception's empty body, so what reaches us
    is an ``AttributeError`` raised while handling it: the ApiException is looked for along the
    chain."""
    if isinstance(exc, (OSError, TimeoutError)):
        return True
    root = type(exc).__module__.split(".")[0]
    if root in ("urllib3", "http", "ssl", "socket", "requests"):
        return True
    return any(type(e).__name__ == "ApiException" and not getattr(e, "status", None)
               for e in _chain(exc))


#: Libraries whose own exceptions are the network's doing (the HTTP stack under kubernetes).
_NETWORK_MODULES = frozenset({"websocket", "urllib3", "http", "ssl", "socket", "requests"})


def _is_api_exception(exc: BaseException) -> bool:
    """A kubernetes ``ApiException`` or a subclass of it: the client raises
    ``ServiceException`` (5xx), ``NotFoundException``, ``UnauthorizedException`` and
    ``ForbiddenException`` for those statuses, never the base class. Matched by name along the
    class hierarchy, so this module needs no ``kubernetes`` import."""
    return any(c.__name__ == "ApiException" for c in type(exc).__mro__)


def _is_network_error(exc: BaseException) -> bool:
    """Whether ``exc`` -- or anything it was raised from *or* while handling -- is the network's
    doing: an answer from the API server (a kubernetes ``ApiException`` or subclass with an HTTP
    status), an ``OSError`` (``TimeoutError`` and ``socket.timeout`` included), or an exception of
    the websocket/HTTP stack itself.

    A **status-0** ``ApiException`` is not an answer: it is how kubernetes wraps a failure that
    had none (``portforward_call`` wraps whatever creating the websocket raised; ``rest.py`` a TLS
    error), raised while handling that failure. It is judged by what it wraps: a socket or
    websocket error is the network's, a ``TypeError`` is a bug.

    Both links are followed: urllib3's ``MaxRetryError`` is *caused by* a never-raised
    ``ProtocolError`` (a dead end) and carries the real ``RemoteDisconnected`` only as its
    *context*. Anything else is a bug, not an outage -- and must not read as "the controller is
    unavailable", which ``lab wait`` treats as no news and would poll on silently."""
    seen: list[BaseException] = []
    todo: list[BaseException] = [exc]
    while todo and len(seen) < 16:
        e = todo.pop(0)
        if any(e is x for x in seen):
            continue
        seen.append(e)
        if isinstance(e, OSError):
            return True
        if _is_api_exception(e):
            status = getattr(e, "status", None)
            if isinstance(status, int) and not isinstance(status, bool) and status > 0:
                return True  # the API server answered
        elif type(e).__module__.split(".")[0] in _NETWORK_MODULES:
            return True
        todo += [x for x in (e.__cause__, e.__context__) if x is not None]
    return False


def _bug(what: str, exc: BaseException) -> LabError:
    """A failure that is not the network's: say what failed and how, never "unavailable"."""
    detail = str(exc)[:200]
    return LabError(f"{what} failed: {type(exc).__name__}" + (f": {detail}" if detail else ""))


def _body_json(raw: Any) -> Any:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _error_from(status: int, raw_body: Any, reason: str, what: str, *, needs: str) -> LabError:
    """Map a non-2xx answer to the error kind the backend acts on. ``needs`` names the RBAC
    permission the request used (``get on secrets``), so a 403 says what is missing."""
    body = _body_json(raw_body)
    from_api_server = isinstance(body, dict) and body.get("kind") == "Status"
    if isinstance(body, dict):
        message = str(body.get("message") or body.get("error") or reason or "")
    else:
        message = str(reason or "")
    message = message[:300] or f"HTTP {status}"
    if status in (401, 403):
        if not from_api_server and isinstance(body, dict) and "error" in body:
            return OcpAuthError(
                f"the lab controller rejected the lab token ({what}: {message}); its Secret may "
                "have been replaced -- the next lab command re-reads it"
            )
        if status == 403:
            return OcpAuthError(
                f"the cluster forbade {what} (HTTP 403 {message}) -- you need {needs} in this "
                "namespace"
            )
        return OcpAuthError(
            f"the cluster refused {what} (HTTP 401 {message}) -- your login is missing or has "
            "expired"
        )
    if status == 429:  # the API server throttling us: come back later, nothing is wrong
        return ControllerUnavailable(f"the cluster is throttling requests ({what}: HTTP 429)")
    if status >= 500 and isinstance(body, dict) and body.get("broken") is True:
        return WorkloadBroken(status, f"{what}: {message}")  # deliberate: no retry helps
    if status >= 500:  # the proxy's 502/503/504, or the controller's own 500
        down = ControllerUnavailable(
            f"the lab controller is unavailable ({what}: HTTP {status} {message})"
        )
        down.reply = body if isinstance(body, dict) else None
        return down
    if status == 404 and from_api_server:
        return ControllerUnavailable(
            f"no lab controller answers in this namespace ({what}: {message}); "
            "run `lab openshift setup`"
        )
    err = ControllerError(status, f"{what}: {message}")
    err.reply = body if isinstance(body, dict) else None
    return err


#: How a controller without workloads answers a workload route: no such route (GET/PUT on an
#: older one; any verb on one started without them), and 405 for a POST on an older one.
_NO_WORKLOADS = {(404, "no such route"), (404, "this controller does not serve workloads"),
                 (405, "method not allowed")}


def _kube_call_error(exc: BaseException, what: str, *, needs: str) -> LabError:
    """A ``kubernetes`` API call's exception -> our error kinds (auth / unavailable / other)."""
    if _is_transport_error(exc):
        return ControllerUnavailable(f"the cluster did not answer {what}: {type(exc).__name__}")
    status = getattr(exc, "status", None)
    if isinstance(status, int) and status > 0:
        return _error_from(status, getattr(exc, "body", None), str(getattr(exc, "reason", "")),
                           what, needs=needs)
    return LabError(f"{what} failed: {type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- transports

_T = TypeVar("_T")


class Response(Protocol):
    """The controller's answer, whatever its status. ``read``/``stream`` consume the body;
    ``close`` (idempotent) releases the response and whatever carried it, and callers call it in
    a ``finally`` -- also when the body was not read to the end."""

    status: int
    reason: str
    headers: Mapping[str, str]

    def read(self) -> bytes: ...

    def stream(self, chunk: int) -> Iterator[bytes]: ...

    def close(self) -> None: ...


class Transport(Protocol):
    """How a request reaches the controller. ``path`` is controller-relative (``/v1/jobs/<id>``),
    query string included. Any HTTP answer from the controller comes back as a
    :class:`Response`; a :class:`~lab.core.LabError` raised here is the transport's own verdict;
    any other exception means "no answer" and is classified by :class:`ControllerClient` (an
    API-server refusal through :meth:`permission`)."""

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> Response: ...

    def permission(self, method: str) -> str:
        """The RBAC permission a request with ``method`` needs, as a 403 should name it."""
        ...


def _close_quietly(*things: Any) -> None:
    for thing in things:
        close = getattr(thing, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 — releasing is best-effort; nothing to report
                pass


class _ProxyResponse:
    """A urllib3 response from ``call_api(..., _preload_content=False)``."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self.status = int(getattr(raw, "status", 200) or 200)
        self.reason = str(getattr(raw, "reason", "") or "")
        self.headers: Mapping[str, str] = dict(getattr(raw, "headers", None) or {})

    def read(self) -> bytes:
        data = self._raw.data
        return data.encode() if isinstance(data, str) else bytes(data or b"")

    def stream(self, chunk: int) -> Iterator[bytes]:
        return iter(self._raw.stream(chunk))

    def close(self) -> None:
        _release(self._raw)


class ProxyTransport:
    """Through the API server's service proxy (``LAB_OCP_TRANSPORT=proxy``): needs
    ``services/proxy`` and an API server that can reach pod IPs."""

    def __init__(self, api: Any, namespace: str) -> None:
        self.api = api
        self.namespace = namespace

    def permission(self, method: str) -> str:
        # The RBAC verb the API server checks on the proxy subresource for this HTTP method.
        return f"{'update' if method == 'PUT' else method.lower()} on services/proxy"

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> Response:
        resource, _, qs = path.partition("?")
        header_params = dict(headers or {})
        payload: Any = body
        if body is not None and "json" in header_params.get("Content-Type", "").lower():
            payload = json.loads(body)  # the client serialises a JSON body itself
        resource_path = (f"/api/v1/namespaces/{quote(self.namespace, safe='')}/services/"
                         f"http:{SERVICE}:{PORT}/proxy{resource}")
        query = parse_qsl(qs, keep_blank_values=True)
        bound = (min(_CONNECT_TIMEOUT, timeout), timeout)
        if callable(getattr(self.api, "param_serialize", None)):
            # kubernetes >= 37 split the old call_api in two, and its call_api neither takes
            # the old arguments (a TypeError: the proxy never worked on 37) nor raises on a
            # non-2xx status -- which reaches ControllerClient as a Response, mapped the same.
            method_, url, header_params, payload, post_params = self.api.param_serialize(
                method=method, resource_path=resource_path, query_params=query,
                header_params=header_params, body=payload, auth_settings=["BearerToken"])
            reply = self.api.call_api(method_, url, header_params=header_params, body=payload,
                                      post_params=post_params, _request_timeout=bound)
            return _ProxyResponse(reply.response)  # the urllib3 response, unread
        raw = self.api.call_api(
            resource_path,
            method,
            query_params=query,
            header_params=header_params,
            body=payload,
            auth_settings=["BearerToken"],
            _preload_content=False,
            _request_timeout=bound,
        )
        return _ProxyResponse(raw)


def _proxy_thread(tunnel: Any) -> threading.Thread | None:
    """The thread running ``tunnel``'s proxy loop; kubernetes keeps no handle to it, so it is
    found by its target (a bound method of this very PortForward). ``None`` -- a response with
    no tunnel -- has none: matched by identity, it would find any thread whose target has no
    ``__self__``, the main thread among them, and the close would join it (L-5)."""
    if tunnel is None:
        return None
    for t in threading.enumerate():
        if getattr(getattr(t, "_target", None), "__self__", None) is tunnel:
            return t
    return None


def _close_tunnel(tunnel: Any) -> None:
    """Close a port-forward *completely*.

    ``PortForward.close`` closes only our end of its socket pair; its proxy thread then closes
    the websocket -- unless the far end closed first (it does, after ``Connection: close``), in
    which case the thread just exits and leaves the websocket's TLS socket open in a reference
    cycle until some later GC pass. So: close our end, let the proxy thread finish (at most
    websocket-client's 3 s close handshake), then shut the websocket down if it is still open.
    """
    if tunnel is None:
        return
    _close_quietly(tunnel)
    proxy = _proxy_thread(tunnel)
    if proxy is not None and proxy is not threading.current_thread():
        proxy.join(_REAP_TIMEOUT)
        if proxy.is_alive():
            return  # still mid-close: never pull the socket out from under it
    shutdown = getattr(getattr(tunnel, "websocket", None), "shutdown", None)
    if callable(shutdown):
        try:
            shutdown()  # idempotent; a no-op when the proxy thread already closed it
        except Exception:  # noqa: BLE001 — best-effort, like every release here
            pass


class _TunnelResponse:
    """An ``http.client`` response read off a port-forward; owns the connection and the tunnel.

    ``read(amt)`` in ``http.client`` ends a short Content-Length body *silently*, so
    :meth:`stream` checks the length itself: a cut-off download is an error, never a short file.
    """

    def __init__(self, resp: http.client.HTTPResponse, conn: http.client.HTTPConnection,
                 tunnel: Any) -> None:
        self._resp = resp
        self._conn = conn
        self._tunnel = tunnel
        self._closed = False
        self.status = int(resp.status)
        self.reason = str(resp.reason or "")
        self.headers: Mapping[str, str] = {k.lower(): v for k, v in resp.getheaders()}

    def read(self) -> bytes:
        try:
            return self._resp.read()  # no amt: a short body raises IncompleteRead
        finally:
            self.close()

    def stream(self, chunk: int) -> Iterator[bytes]:
        try:
            while data := self._resp.read(chunk):
                yield data
            if self._resp.length:  # EOF with bytes still owed
                raise http.client.IncompleteRead(b"", self._resp.length)
        finally:
            self.close()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            _close_quietly(self._resp, self._conn)
            _close_tunnel(self._tunnel)


def _bounded(fn: Callable[[], _T], timeout: float, *, discard: Callable[[_T], None]) -> _T:
    """``fn()`` on a daemon thread, given up on after ``timeout`` s (:class:`TimeoutError`).

    ``kubernetes.stream``'s port-forward builds its WebSocket with no timeout at all, so an API
    server that accepts the connection and never answers the upgrade (a VPN dropping mid-
    handshake) would otherwise hang the caller -- ``lab wait`` included -- forever. A result that
    arrives after we gave up is ``discard``-ed on that thread, so abandoning it leaks nothing.
    """
    lock = threading.Lock()
    done = threading.Event()
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            out = fn()
        except BaseException as exc:  # noqa: BLE001 — handed to the caller below
            with lock:
                box["exc"] = exc
            done.set()
            return
        with lock:
            late = bool(box.get("abandoned"))
            if not late:
                box["out"] = out
        if late:
            try:
                discard(out)
            except Exception:  # noqa: BLE001 — nobody is left to tell
                pass
        done.set()

    threading.Thread(target=run, name="lab-ocp-portforward-open", daemon=True).start()
    done.wait(timeout)
    with lock:
        if "out" in box:
            return cast(_T, box["out"])
        if "exc" in box:
            raise box["exc"]
        box["abandoned"] = True
    raise TimeoutError(f"no answer within {timeout:g}s")


_HANDSHAKE = re.compile(r"Handshake status (\d{3})")


def _open_failure(exc: BaseException) -> tuple[int | None, str]:
    """(HTTP status, reason text) of a failed port-forward open.

    ``portforward_call`` wraps every failure as ``ApiException(status=0, reason=str(error))``,
    so a refused upgrade's status lives only in that text (``Handshake status 403 ...``); and
    what reaches us is an ``AttributeError`` raised while handling it (see
    :func:`_is_transport_error`). Both are read off the chain."""
    status: int | None = None
    reason = ""
    for e in _chain(exc):
        for attr in ("status", "status_code"):  # ApiException; websocket-client's own
            v = getattr(e, attr, None)
            if status is None and isinstance(v, int) and not isinstance(v, bool) and v > 0:
                status = v
        r = getattr(e, "reason", None)
        if not reason and isinstance(r, str):
            reason = r
    if status is None and (m := _HANDSHAKE.search(reason)):
        status = int(m.group(1))
    return status, reason


def _failure_detail(reason: str) -> str:
    """A short cause for a failed handshake: the status line plus the API server's ``message``,
    or the underlying error's text (an errno, a TLS failure). Response headers are dropped."""
    parts = reason.split(" -+-+- ")  # websocket-client: "<status> -+-+- <headers> -+-+- <body>"
    detail = parts[0]
    if len(parts) >= 3:
        body = _body_json(parts[-1])
        if isinstance(body, dict) and body.get("message"):
            detail = f"{detail}: {body['message']}"
    return detail[:300]


def _pod_running(pod: Any) -> bool:
    """Running and not being deleted, Ready or not."""
    meta, status = getattr(pod, "metadata", None), getattr(pod, "status", None)
    return not getattr(meta, "deletion_timestamp", None) and (
        getattr(status, "phase", None) == "Running")


def _pod_ready(pod: Any) -> bool:
    """Running, not being deleted, and every container ready."""
    if not _pod_running(pod):
        return False
    containers = getattr(getattr(pod, "status", None), "container_statuses", None) or []
    return bool(containers) and all(getattr(c, "ready", False) for c in containers)


def _exchange(conn: http.client.HTTPConnection, method: str, path: str, body: bytes | None,
              headers: dict[str, str]) -> http.client.HTTPResponse:
    """One HTTP/1.1 request; the body goes with a Content-Length, written in ``_CHUNK`` pieces."""
    conn.putrequest(method, path, skip_accept_encoding=True)
    for name, value in headers.items():
        conn.putheader(name, value)
    conn.putheader("Connection", "close")
    if body is not None:
        conn.putheader("Content-Length", str(len(body)))
    try:
        conn.endheaders()
        view = memoryview(body or b"")
        for i in range(0, len(view), _CHUNK):
            conn.send(view[i:i + _CHUNK])
    except (BrokenPipeError, ConnectionResetError):
        # The controller answers some refusals (409, 413) and closes before reading the body:
        # its answer may already be here.
        try:
            return conn.getresponse()
        except Exception:  # noqa: BLE001 — no answer after all: the write error stands
            pass
        raise
    return conn.getresponse()


class PortForwardTransport:
    """Through a ``pods/portforward`` tunnel to the Running controller pod (the default).

    API server -> kubelet -> the pod's network namespace: independent of whether the API server
    can route to pod IPs, and of NetworkPolicy. Needs ``list`` on pods and ``create`` on
    ``pods/portforward``. Each request opens its own tunnel and sends ``Connection: close`` --
    one websocket handshake per request (TLS + upgrade + the kubelet dial, a few round trips),
    which is noise next to ``lab``'s request rates and keeps a dead tunnel from ever being
    reused. The pod's name is looked up once per transport and listed again, once, when a
    tunnel to it will not open (a rollout replaced it).
    """

    def __init__(self, api: Any, namespace: str, *, selector: str = CONTROLLER_SELECTOR,
                 port: int = PORT, ready_only: bool = True) -> None:
        self.api = api
        self.namespace = namespace
        self.selector = selector
        self.port = port
        # False: any Running pod not being deleted, Ready or not (the doctor's health read: a
        # stalled controller is NotReady because its /healthz is 503).
        self.ready_only = ready_only
        self._pod: str | None = None

    def permission(self, method: str) -> str:
        return "create on pods/portforward"

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> Response:
        tunnel = self._open(timeout)
        conn: http.client.HTTPConnection | None = None
        try:
            sock = tunnel.socket(self.port)
            sock.settimeout(timeout)
            conn = http.client.HTTPConnection("lab-controller", self.port)  # never connects
            conn.sock = sock
            resp = _exchange(conn, method, path, body, dict(headers or {}))
        except BaseException as exc:
            _close_quietly(conn)
            _close_tunnel(tunnel)
            if isinstance(exc, Exception) and _is_transport_error(exc):
                raise ControllerUnavailable(self._broke(tunnel, exc)) from None
            raise
        return _TunnelResponse(resp, conn, tunnel)

    def _broke(self, tunnel: Any, exc: BaseException) -> str:
        """The cause, with the kubelet's error-channel text when it sent one (``connection
        refused``: nothing listens on the port)."""
        try:
            remote = tunnel.error(self.port)
        except Exception:  # noqa: BLE001
            remote = None
        why = f"{type(exc).__name__}: {str(remote)[:200]}" if remote else type(exc).__name__
        return f"the port-forward to the lab controller broke ({why})"

    def _open(self, timeout: float) -> Any:
        cached = self._pod
        if cached is not None:
            try:
                return self._connect(cached, timeout)
            except ControllerUnavailable:
                self._pod = None  # the pod may have been replaced: look it up again, once
        pod = self._find_pod(timeout)
        tunnel = self._connect(pod, timeout)
        self._pod = pod
        return tunnel

    def _find_pod(self, timeout: float = _TIMEOUT) -> str:
        """The Ready controller pod's name, listed within ``timeout`` (never longer than an
        ordinary request: a transfer's long timeout is for its body, not for this)."""
        from kubernetes import client

        try:
            listed = client.CoreV1Api(self.api).list_namespaced_pod(
                self.namespace, label_selector=self.selector,
                _request_timeout=(min(_CONNECT_TIMEOUT, timeout), min(_TIMEOUT, timeout)))
        except Exception as exc:  # noqa: BLE001 — mapped; never a controller-level answer
            if isinstance(exc, LabError):
                raise  # already ours: unchanged
            what = "finding the lab-controller pod"
            err = _kube_call_error(exc, what, needs="list on pods")
            if isinstance(err, OcpAuthError):
                raise err from None
            if not _is_network_error(exc):
                raise _bug(what, exc) from None
            raise ControllerUnavailable(str(err)) from None
        usable = _pod_ready if self.ready_only else _pod_running
        ready = sorted(str(name) for p in (getattr(listed, "items", None) or [])
                       if usable(p) and (name := getattr(p.metadata, "name", None)))
        if not ready:
            raise ControllerUnavailable(
                f"no running lab-controller pod in {self.namespace} — {_NO_POD_HINT}")
        return ready[0]

    def _connect(self, pod: str, timeout: float) -> Any:
        from kubernetes import client
        from kubernetes.stream import portforward

        def open_tunnel() -> Any:
            # A throwaway ApiClient on the same configuration (same credentials):
            # kubernetes.stream swaps the client's ``request`` (``call_api`` from kubernetes 37)
            # for the length of the handshake, which would hijack any other call made on a
            # shared one meanwhile -- ``results --to`` opens several tunnels at once.
            core = client.CoreV1Api(client.ApiClient(configuration=self.api.configuration))
            return portforward(core.connect_get_namespaced_pod_portforward, pod, self.namespace,
                               ports=str(self.port))

        limit = min(timeout, _OPEN_TIMEOUT)
        try:
            return _bounded(open_tunnel, limit, discard=_close_tunnel)
        except Exception as exc:  # noqa: BLE001 — classified below
            raise self._open_error(exc, pod, limit) from None

    def _open_error(self, exc: BaseException, pod: str, limit: float) -> LabError:
        if isinstance(exc, LabError):
            return exc
        if not _is_network_error(exc):
            return _bug(f"opening a port-forward to the lab controller pod {pod}", exc)
        status, reason = _open_failure(exc)
        if status == 401:
            return OcpAuthError("the cluster refused the port-forward to the lab controller "
                                "(HTTP 401) -- your login is missing or has expired")
        if status == 403:
            return OcpAuthError(
                "the cluster forbade the port-forward to the lab controller (HTTP 403) -- you "
                f"need create on pods/portforward in namespace {self.namespace}")
        if isinstance(exc, TimeoutError):
            why = f"no answer within {limit:g}s"
        elif reason:  # ApiException: a refused handshake, or the socket/TLS error's own text
            why = _failure_detail(reason)
            if status and not why.startswith("Handshake status"):
                why = f"HTTP {status} {why}"
        else:
            why = f"{type(exc).__name__}: {str(exc)[:200]}" if str(exc) else type(exc).__name__
        return ControllerUnavailable(
            f"could not open a port-forward to the lab controller pod {pod} ({why})")


def transport_kind() -> str:
    """``LAB_OCP_TRANSPORT``: ``portforward`` (the default) or ``proxy``."""
    raw = (os.environ.get("LAB_OCP_TRANSPORT") or "").strip()
    kind = raw.lower() or TRANSPORTS[0]
    if kind not in TRANSPORTS:
        raise LabError(f"LAB_OCP_TRANSPORT={raw[:40]!r} is not a transport: use portforward "
                       "(the default: a pods/portforward tunnel) or proxy (the API server's "
                       "service proxy)")
    return kind


def make_transport(api: Any, namespace: str, kind: str | None = None) -> Transport:
    """The transport ``LAB_OCP_TRANSPORT`` names (``kind`` overrides it), over ``api``."""
    kind = kind or transport_kind()
    if kind == "proxy":
        return ProxyTransport(api, namespace)
    return PortForwardTransport(api, namespace)


# ---------------------------------------------------------------- the client


class ControllerClient:
    """One method per controller route, over a :class:`Transport`. ``api`` is a
    ``kubernetes.client.ApiClient`` (or a test stand-in). Without a ``transport`` it uses the
    service proxy, as it always did; :func:`default_client` and :func:`controller_client` pass
    the one ``LAB_OCP_TRANSPORT`` picks."""

    def __init__(self, api: Any, namespace: str, token: str, *,
                 transport: Transport | None = None, context: str | None = None,
                 api_host: str = "") -> None:
        self.api = api
        self.namespace = namespace
        self._token = token
        self.transport: Transport = (transport if transport is not None
                                     else ProxyTransport(api, namespace))
        # Where this client goes: the kubeconfig context it was built from (``None``: unknown)
        # and the API server's host. A submit records both, so the job's later commands go
        # back to the same cluster (I3).
        self.context = context
        self.api_host = api_host

    def __repr__(self) -> str:  # never the token
        return (f"ControllerClient(namespace={self.namespace!r}, "
                f"transport={type(self.transport).__name__})")

    def _call(
        self,
        method: str,
        path: str,
        *,
        what: str,
        query: list[tuple[str, str]] | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
        timeout: float = _TIMEOUT,
    ) -> Response:
        """One request; returns the (unread) response on 2xx, raises our error kinds."""
        headers = {"X-Lab-Token": self._token, "Accept": "application/json"}
        needs = self.transport.permission(method)
        if content_type is not None:
            headers["Content-Type"] = content_type
        target = f"/{path}?{urlencode(query)}" if query else f"/{path}"
        try:
            resp = self.transport.request(method, target, body=body, headers=headers,
                                          timeout=timeout)
        except (OcpAuthError, ControllerUnavailable) as exc:  # the transport's own verdict
            raise type(exc)(f"{what}: {exc}") from None
        except LabError:
            raise
        except Exception as exc:  # noqa: BLE001 — mapped below; never re-raised raw
            raise _kube_call_error(exc, what, needs=needs) from None
        status = resp.status
        if not 200 <= status < 300:
            try:
                raw: bytes | None = resp.read()
            except Exception:  # noqa: BLE001 — the status alone still says what happened
                raw = None
            finally:
                resp.close()
            raise _error_from(status, raw, resp.reason, what, needs=needs)
        return resp

    def _json(self, method: str, path: str, *, what: str, **kw: Any) -> Any:
        resp = self._call(method, path, what=what, **kw)
        try:
            raw = resp.read()
        except Exception as exc:  # noqa: BLE001 — a body cut off mid-read is no answer
            raise ControllerUnavailable(f"{what}: the reply was cut off "
                                        f"({type(exc).__name__})") from None
        finally:
            resp.close()
        if not raw:
            return None
        data = _body_json(raw)
        if data is None:
            raise ControllerError(None, f"{what}: the controller's reply is not JSON")
        return data

    # ------------------------------------------------------------ routes

    def healthz(self, *, timeout: float = _TIMEOUT) -> dict[str, Any]:
        out: dict[str, Any] = self._json("GET", "healthz", what="the controller health check",
                                         timeout=timeout)
        return out

    def upload_bundle(self, job_id: str, data: bytes) -> None:
        """``PUT /v1/jobs/{id}/bundle`` with a Content-Length (the controller refuses chunked).

        The bundle is sent from memory (the proxy's ``call_api`` cannot send a file object); it
        is capped at :data:`MAX_BUNDLE_BYTES` here, before anything is sent, and the controller
        streams it to its volume. The controller may answer 409 (the job id
        exists) before reading the body, which can reach us as a connection reset: so a
        transport failure re-reads the job — present means 409, absent means a real network
        blip, retried once.
        """
        if len(data) > MAX_BUNDLE_BYTES:
            raise LabError(
                f"the code bundle is {len(data) / (1 << 20):.0f} MiB; the controller accepts at "
                f"most {MAX_BUNDLE_BYTES >> 20} MiB — keep data out of the repo (git-ignore it, "
                "or read it from a --mount)"
            )
        what = f"uploading the code of {job_id}"
        for attempt in (1, 2):
            try:
                self._json("PUT", f"v1/jobs/{job_id}/bundle", what=what, body=data,
                           content_type="application/octet-stream", timeout=_TRANSFER_TIMEOUT)
                return
            except ControllerUnavailable as unavailable:
                try:
                    self.record(job_id)
                except ControllerError as exc:
                    if exc.status != 404:
                        raise
                    if attempt == 1:
                        continue  # the job is not there: a real blip, retried once
                    raise unavailable from None
                raise ControllerError(
                    409, f"job {job_id} already exists on the controller; its code cannot change"
                ) from None

    def put_spec(self, spec: OcpJobSpec) -> None:
        """``PUT /v1/jobs/{id}/spec`` -- accepts the job (201)."""
        self._json("PUT", f"v1/jobs/{spec.job_id}/spec",
                   what=f"submitting the spec of {spec.job_id}",
                   body=spec.model_dump_json().encode(), content_type="application/json")

    def record(self, job_id: str, *, timeout: float = _TIMEOUT) -> dict[str, Any]:
        """The controller's record of ``job_id``. ``timeout`` bounds each step of the request,
        the transport's own setup included (a best-effort caller passes a short one)."""
        out: dict[str, Any] = self._json("GET", f"v1/jobs/{job_id}",
                                         what=f"reading the state of {job_id}", timeout=timeout)
        return out

    def logs(self, job_id: str, tail: int | None, *, timeout: float = _TIMEOUT) -> list[str]:
        """The last ``tail`` lines (all: ``None``). ``timeout`` bounds the whole request, the
        transport's own setup included (``lab status`` asks for its last line with a short
        one)."""
        n = MAX_LOG_TAIL if tail is None else max(0, min(int(tail), MAX_LOG_TAIL))
        if n == 0:
            return []
        out = self._json("GET", f"v1/jobs/{job_id}/logs", what=f"reading the logs of {job_id}",
                         query=[("tail", str(n))], timeout=timeout)
        return [str(x) for x in (out or {}).get("lines", [])]

    def metrics(
        self, job_id: str, names: Iterable[str] | None, since_step: int | None, *,
        limit: int | None = None, page_size: int = METRICS_PAGE,
    ) -> list[dict[str, Any]]:
        """The job's metric points (``names``, ``since_step`` exclusive) in file order, read in
        pages of at most ``page_size`` (the controller never holds the whole file: I6) and
        joined -- what one unpaged read returned. Pages follow the controller's
        ``next_offset``, which stays exact when steps go backwards (a resumed run). ``limit``
        stops once that many points are in. A page that makes no progress ends it; an older
        controller (no ``truncated``) answers in one page."""
        base: list[tuple[str, str]] = []
        if since_step is not None:
            base.append(("since_step", str(int(since_step))))
        wanted = [n for n in (names or []) if n]
        if wanted:
            base.append(("names", ",".join(wanted)))
        points: list[dict[str, Any]] = []
        offset = 0
        while True:
            query = [*base, ("max_points", str(page_size)), ("offset", str(offset))]
            out = self._json("GET", f"v1/jobs/{job_id}/metrics",
                             what=f"reading the metrics of {job_id}", query=query) or {}
            points += [p for p in out.get("points", []) if isinstance(p, dict)]
            if limit is not None and len(points) >= limit:
                return points[:limit]
            nxt = out.get("next_offset")
            if (out.get("truncated") is not True or not isinstance(nxt, int)
                    or isinstance(nxt, bool) or nxt <= offset):
                return points
            offset = nxt

    def files(self, job_id: str, include_checkpoints: bool) -> list[dict[str, Any]]:
        # The controller hashes every listed file before answering: a large checkpoint/ takes a
        # while, so this gets the transfer timeout, not the ordinary one.
        out = self._json("GET", f"v1/jobs/{job_id}/files", what=f"listing the files of {job_id}",
                         query=[("include_checkpoints", "1" if include_checkpoints else "0")],
                         timeout=_TRANSFER_TIMEOUT)
        return [f for f in (out or []) if isinstance(f, dict)]

    def download(self, job_id: str, path: str, dest: Path) -> None:
        """Stream ``jobs/<id>/<path>`` into ``dest`` (temp file + rename: a cut-off transfer
        never leaves a partial file under the final name).

        The two ways this fails are kept apart: the stream breaking is
        :class:`ControllerUnavailable` (retry later), while this machine failing to write (a full
        disk, a read-only directory) is a :class:`LabError` naming the local path — retrying the
        controller would not help, and calling it a network problem would send someone looking
        in the wrong place.
        """
        what = f"downloading {path} of {job_id}"
        resp = self._call("GET", f"v1/jobs/{job_id}/files/{quote(path, safe='/')}", what=what,
                          timeout=_TRANSFER_TIMEOUT)
        _save(resp, Path(dest), what)

    def schedule(self, *, timeout: float = _TIMEOUT) -> dict[str, Any]:
        out: dict[str, Any] = self._json("GET", "v1/schedule", what="reading the window schedule",
                                         timeout=timeout)
        return out

    def storage(self) -> dict[str, Any]:
        out: dict[str, Any] = self._json("GET", "v1/storage",
                                         what="reading the volume's free space")
        return out

    def list_jobs(self, *, sizes: bool = False, records: bool = False,
                  timeout: float = _TIMEOUT) -> list[dict[str, Any]]:
        """Every job on the volume: ``{job_id, state, terminal_at, bytes}``. ``bytes`` is ``None``
        unless ``sizes`` (``lab openshift gc``), and then only finished jobs are sized -- which
        walks their files on the volume, so that caller passes a long ``timeout``. With
        ``records`` each row also carries ``record``, what :meth:`record` returns for that job
        (``lab wait``, S-4); a controller older than that sends rows without it."""
        query = [("sizes", "1")] if sizes else []
        if records:
            query.append(("records", "1"))
        out: list[dict[str, Any]] = self._json(
            "GET", "v1/jobs", what="listing the volume's jobs", query=query or None,
            timeout=timeout)
        return out

    def delete_job(self, job_id: str) -> None:
        """Remove a *finished* job's directory; the controller refuses (409) any other."""
        self._json("DELETE", f"v1/jobs/{quote(job_id, safe='')}", what=f"deleting job {job_id}")

    # ------------------------------------------------------------ workloads

    def _wl_json(self, method: str, path: str, *, what: str, **kw: Any) -> Any:
        """:meth:`_json` for a ``/v1/workloads`` route. A controller that has no such route says
        so as :class:`WorkloadsUnsupported`, naming its version and the fix (M-7)."""
        return self._wl(lambda: self._json(method, path, what=what, **kw))

    def _wl(self, call: Callable[[], _T]) -> _T:
        """``call`` (a request to a ``/v1/workloads`` route), with a controller that has no such
        route said as :class:`WorkloadsUnsupported`."""
        try:
            return call()
        except ControllerError as exc:
            said = (exc.reply or {}).get("error")
            if (exc.status, said) not in _NO_WORKLOADS:
                raise
        try:
            version = self.healthz(timeout=_VERSION_PROBE_TIMEOUT).get("lab_version")
        except Exception:  # noqa: BLE001 -- the version is a courtesy; the verdict stands
            version = None
        which = f"lab {version}" if isinstance(version, str) and version else (
            "lab version unknown")
        raise WorkloadsUnsupported(
            f"the controller ({which}) does not serve workloads; upgrade it with "
            "`lab openshift setup`")

    def workload_upload_bundle(self, wid: str, data: bytes) -> None:
        """``PUT /v1/workloads/{id}/bundle``: the code every item of the workload runs. A lost
        reply is retried once with the same bytes, as the jobs upload is: an upload no create
        has claimed yet is replaceable, and one that has is refused (409), never replaced."""
        if len(data) > MAX_BUNDLE_BYTES:
            raise LabError(
                f"the code bundle is {len(data) / (1 << 20):.0f} MiB; the controller accepts at "
                f"most {MAX_BUNDLE_BYTES >> 20} MiB — keep data out of the repo (git-ignore it, "
                "or read it from a --mount)"
            )
        for attempt in (1, 2):
            try:
                self._wl_json("PUT", f"v1/workloads/{quote(wid, safe='')}/bundle",
                              what=f"uploading the code of {wid}", body=data,
                              content_type="application/octet-stream",
                              timeout=_TRANSFER_TIMEOUT)
                return
            except ControllerUnavailable:
                # A controller without workloads refuses before reading the body, which can
                # reach us as a reset: a small read says so (WorkloadsUnsupported) if it is that.
                with contextlib.suppress(ControllerError, ControllerUnavailable):
                    self.workload_status(wid)
                if attempt == 2:
                    raise

    def workload_create(self, spec: WorkloadSpec) -> dict[str, Any]:
        """``PUT /v1/workloads/{id}``: 201 created, 200 replay of the same request id."""
        out: dict[str, Any] = self._wl_json(
            "PUT", f"v1/workloads/{quote(spec.workload_id, safe='')}",
            what=f"creating workload {spec.workload_id}",
            body=spec.model_dump_json().encode(), content_type="application/json")
        return out

    def workload_append(self, wid: str, request: dict[str, Any], digest: str) -> dict[str, Any]:
        out: dict[str, Any] = self._wl_json(
            "POST", f"v1/workloads/{quote(wid, safe='')}/append",
            what=f"appending to workload {wid}",
            body=json.dumps({"request": request, "digest": digest}).encode(),
            content_type="application/json")
        return out

    def workload_seal(self, wid: str) -> dict[str, Any]:
        out: dict[str, Any] = self._wl_json(
            "POST", f"v1/workloads/{quote(wid, safe='')}/seal", what=f"sealing workload {wid}")
        return out

    def workload_status(self, wid: str) -> dict[str, Any]:
        out: dict[str, Any] = self._wl_json(
            "GET", f"v1/workloads/{quote(wid, safe='')}", what=f"reading workload {wid}")
        return out

    def workload_items(
        self, wid: str, *, states: list[str] | None = None, group: str | None = None,
        limit: int | None = None, cursor: str | None = None,
    ) -> dict[str, Any]:
        query: list[tuple[str, str]] = []
        if states:
            query.append(("state", ",".join(states)))
        if group:
            query.append(("group", group))
        if limit is not None:
            query.append(("limit", str(limit)))
        if cursor:
            query.append(("cursor", cursor))
        out: dict[str, Any] = self._wl_json(
            "GET", f"v1/workloads/{quote(wid, safe='')}/items",
            what=f"reading the items of workload {wid}", query=query or None)
        return out

    def workload_manifest(self, wid: str, *, limit: int | None = None,
                          cursor: str | None = None) -> dict[str, Any]:
        """One page of the manifest: its header, ``items`` and ``next_cursor`` (``None``: the
        last page). An older controller ignores the page and answers every item."""
        query: list[tuple[str, str]] = []
        if limit is not None:
            query.append(("limit", str(limit)))
        if cursor:
            query.append(("cursor", cursor))
        out: dict[str, Any] = self._wl_json(
            "GET", f"v1/workloads/{quote(wid, safe='')}/manifest",
            what=f"reading the manifest of workload {wid}", query=query or None)
        return out

    def workload_list(self) -> list[dict[str, Any]]:
        out: dict[str, Any] = self._wl_json("GET", "v1/workloads", what="listing workloads")
        rows: list[dict[str, Any]] = out["workloads"]
        return rows

    def _workload_control(self, wid: str, verb: str, what: str,
                          body: dict[str, Any] | None = None) -> dict[str, Any]:
        out: dict[str, Any] = self._wl_json(
            "POST", f"v1/workloads/{quote(wid, safe='')}/{verb}", what=f"{what} workload {wid}",
            **({} if body is None else {"body": json.dumps(body).encode(),
                                        "content_type": "application/json"}))
        return out

    def workload_pause(self, wid: str) -> dict[str, Any]:
        """``POST .../pause``: no new claims; running items are told to stop. Idempotent."""
        return self._workload_control(wid, "pause", "pausing")

    def workload_resume(self, wid: str) -> dict[str, Any]:
        return self._workload_control(wid, "resume", "resuming")

    def workload_cancel(self, wid: str) -> dict[str, Any]:
        return self._workload_control(wid, "cancel", "cancelling")

    def workload_retry(self, wid: str, keys: list[str] | None) -> dict[str, Any]:
        """``POST .../retry``: the failed items ``keys`` names (``None``: every failed item)
        back to the queue with a fresh attempt budget."""
        return self._workload_control(wid, "retry", "retrying the failed items of",
                                      {"keys": keys})

    def workload_file(self, wid: str, rel_path: str, dest: Path) -> None:
        """Stream ``GET /v1/workloads/<wid>/files/<rel_path>`` into ``dest`` (temp file + rename,
        as :meth:`download`). The controller serves only an accepted result's committed files;
        anything else is its 404 (a :class:`ControllerError`), and nothing is written."""
        what = f"downloading {rel_path} of workload {wid}"
        resp = self._wl(lambda: self._call(
            "GET", f"v1/workloads/{quote(wid, safe='')}/files/{quote(rel_path, safe='/')}",
            what=what, timeout=_TRANSFER_TIMEOUT))
        _save(resp, Path(dest), what)

    def egress(self, hosts: Iterable[str] = ()) -> dict[str, Any]:
        """``{index, detail}``: whether the controller reaches its package index. With ``hosts``
        (``scheme://host[:port]``, at most 10), also ``hosts: [{host, reachable, detail}]`` --
        absent from an older controller's reply, which ignores the parameter."""
        query = [("host", h) for h in hosts]
        out: dict[str, Any] = self._json("GET", "v1/probe/egress", what="running the egress probe",
                                         query=query or None)
        return out


def _stream(resp: Response, what: str) -> Iterable[bytes]:
    """The response body in chunks; a transfer that breaks is :class:`ControllerUnavailable`."""
    chunks = iter(resp.stream(_CHUNK))
    while True:
        try:
            chunk = next(chunks)
        except StopIteration:
            return
        except Exception as exc:  # noqa: BLE001 — classified: only transport errors are mapped
            if _is_transport_error(exc):
                raise ControllerUnavailable(f"{what}: the download was cut off "
                                            f"({type(exc).__name__})") from None
            raise
        yield chunk


def _save(resp: Response, dest: Path, what: str) -> None:
    """Stream ``resp``'s body into ``dest`` through a temp file and a rename (a cut-off transfer
    never leaves a partial file under the final name); always closes ``resp``. The stream
    breaking is :class:`ControllerUnavailable` (:func:`_stream`); this machine failing to write
    is a :class:`LabError` naming the local path."""
    tmp: str | None = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".part")
        with os.fdopen(fd, "wb") as f:
            for chunk in _stream(resp, what):
                f.write(chunk)
        os.replace(tmp, dest)
        tmp = None
    except OSError as exc:  # the network side is already ControllerUnavailable (_stream)
        raise LabError(f"cannot write {dest} on this machine ({what}): "
                       f"{type(exc).__name__}: {exc}") from None
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        resp.close()  # also when the body was not read to the end


def _release(resp: Any) -> None:
    release = getattr(resp, "release_conn", None)
    if callable(release):
        try:
            release()
        except Exception:  # noqa: BLE001 — returning a connection to the pool is best-effort
            pass


# ---------------------------------------------------------------- the real thing

_TOKENS: dict[tuple[str | None, str], str] = {}  # (context, namespace) -> token, this process


def forget_token() -> None:
    """Drop the cached controller token(s): the next client re-reads the Secret."""
    _TOKENS.clear()


def ocp_context() -> str | None:
    return (os.environ.get("LAB_OCP_CONTEXT") or "").strip() or None


def current_context() -> str | None:
    """The kubeconfig's current-context *name*, read now; ``None`` when it cannot be read (the
    caller's next kubeconfig read reports why) or there is none. Commands pin it by name so that
    a machine-global switch of the current context mid-command cannot split them (R29)."""
    try:
        from kubernetes import config
    except ImportError:
        return None  # _api() names the missing extra
    try:
        _contexts, active = config.list_kube_config_contexts()
    except Exception:  # noqa: BLE001 — ConfigException and friends; reported by the next read
        return None
    name = (active or {}).get("name")
    return str(name) if name else None


def api_host(api: Any) -> str:
    """The API server's ``host[:port]`` from a client's configuration (:func:`host_only`)."""
    return host_only(str(getattr(getattr(api, "configuration", None), "host", "") or ""))


def host_only(url: str) -> str:
    """``host[:port]`` of an API server URL: no scheme, no path, no query and no userinfo -- a
    kubeconfig server URL may carry credentials, and this is printed. Idempotent on a bare
    ``host:port``; ``""`` when there is none or it does not parse."""
    raw = url.strip()
    try:
        parts = urlsplit(raw if "://" in raw else f"//{raw}")
        host, port = parts.hostname, parts.port
    except ValueError:
        return ""
    if not host:
        return ""
    host = f"[{host}]" if ":" in host else host
    return f"{host}:{port}" if port else host


def cluster_host(context: str | None) -> str:
    """The API server host the kubeconfig ``context`` points at (:func:`api_host`)."""
    return api_host(_api(context))


def _require_extra() -> None:
    try:
        import kubernetes  # noqa: F401 — only to say which extra is missing
    except ImportError:
        raise LabError(
            "--backend openshift needs the `openshift` extra (the Kubernetes client): "
            'uv add "laboratory[openshift] @ git+https://github.com/spicysauce1955-stack/'
            'laboratory@vX.Y.Z"'
        ) from None


def _api(context: str | None) -> Any:
    """The kubeconfig's ApiClient. A missing kubeconfig or context means "not logged in"."""
    from lab.openshift import kube

    _require_extra()
    try:
        return kube.api_client(context=context)
    except Exception as exc:  # noqa: BLE001 — ConfigException, FileNotFoundError, ...
        if isinstance(exc, LabError):
            raise
        raise OcpAuthError(
            f"cannot load the kubeconfig{f' context {context!r}' if context else ''} "
            f"({type(exc).__name__})"
        ) from None


def ocp_namespace(context: str | None = None) -> str:
    """``LAB_OCP_NAMESPACE``, else the kubeconfig context's namespace."""
    explicit = (os.environ.get("LAB_OCP_NAMESPACE") or "").strip()
    if explicit:
        return explicit
    from kubernetes import config

    try:
        contexts, active = config.list_kube_config_contexts()
    except Exception as exc:  # noqa: BLE001
        raise OcpAuthError(f"cannot read the kubeconfig ({type(exc).__name__})") from None
    chosen = next((c for c in contexts or [] if c.get("name") == context), None) if context \
        else active
    ns = ((chosen or {}).get("context") or {}).get("namespace")
    if not ns:
        raise LabError(
            "no OpenShift namespace: set LAB_OCP_NAMESPACE in .env, or select one with "
            "`oc project <namespace>`"
        )
    return str(ns)


def read_token(api: Any, namespace: str) -> str:
    from kubernetes import client

    try:
        secret = client.CoreV1Api(api).read_namespaced_secret(TOKEN_SECRET, namespace)
    except Exception as exc:  # noqa: BLE001 — mapped; the reply body holds no token on error
        err = _kube_call_error(exc, f"reading Secret {TOKEN_SECRET}", needs="get on secrets")
        if isinstance(err, ControllerError) and err.status == 404:
            raise LabError(
                f"no Secret {TOKEN_SECRET} in namespace {namespace}: run `lab openshift setup`"
            ) from None
        raise err from None
    raw = (getattr(secret, "data", None) or {}).get(TOKEN_KEY)
    if not raw:
        raise LabError(f"Secret {TOKEN_SECRET} has no {TOKEN_KEY!r}: re-run `lab openshift setup`")
    try:
        return base64.b64decode(raw).decode().strip()
    except ValueError:
        raise LabError(f"Secret {TOKEN_SECRET} is not readable: re-run `lab openshift setup`"
                       ) from None


def controller_client(api: Any, namespace: str) -> ControllerClient:
    """A client for ``namespace`` over an already-built ``api``, on the transport
    ``LAB_OCP_TRANSPORT`` picks; the token is read from its Secret (uncached; the operator
    commands call this once)."""
    transport = make_transport(api, namespace)  # a bad LAB_OCP_TRANSPORT fails before any call
    return ControllerClient(api, namespace, read_token(api, namespace), transport=transport)


def _client_on(api: Any, context: str | None, namespace: str, kind: str) -> ControllerClient:
    key = (context, namespace)
    token = _TOKENS.get(key)
    if token is None:
        token = _TOKENS[key] = read_token(api, namespace)
    return ControllerClient(api, namespace, token, transport=make_transport(api, namespace, kind),
                            context=context, api_host=api_host(api))


def default_client(context: str | None = None) -> ControllerClient:
    """A client over the researcher's kubeconfig (``context`` when given -- a context pinned
    once for a whole command, so its preflight and its submit cannot split across a switch,
    final2 M9 -- else ``LAB_OCP_CONTEXT``, else the current one, pinned by name) and namespace
    (``LAB_OCP_NAMESPACE``, else the context's), on the transport ``LAB_OCP_TRANSPORT`` picks
    (default: port-forward). The controller token is read from its Secret once per process and
    cached; it is never logged. It knows its ``context`` and ``api_host``: a submit records them
    for the job's later commands (:func:`client_for_job`)."""
    kind = transport_kind()  # a bad value fails before the kubeconfig is even read
    context = context or ocp_context() or current_context()
    api = _api(context)
    return _client_on(api, context, ocp_namespace(context), kind)


class JobTarget(NamedTuple):
    """The cluster a job was submitted to, as its manifest recorded it (I3)."""

    context: str
    namespace: str
    api_host: str | None


def _kube_context_names() -> set[str]:
    _require_extra()
    from kubernetes import config

    try:
        contexts, _active = config.list_kube_config_contexts()
    except Exception as exc:  # noqa: BLE001 — ConfigException and friends
        raise OcpAuthError(f"cannot read the kubeconfig ({type(exc).__name__})") from None
    return {str(c.get("name")) for c in contexts or [] if c.get("name")}


def job_api(job_id: str, target: JobTarget) -> tuple[str, Any]:
    """``(context, ApiClient)`` for the cluster ``job_id`` was submitted to: the recorded
    context if it is still in the kubeconfig and still points at the recorded API host, else
    ``LAB_OCP_CONTEXT`` if that one does. Anything else is refused (:class:`OcpContextError`) before any
    call is made: a job-scoped command -- a cancel above all -- must never act on whatever
    cluster the machine-global current context points at now (R29/I3). With no host recorded
    the context alone is checked."""
    want = target.api_host or ""
    candidates = [target.context]
    override = ocp_context()
    if override and override != target.context:
        candidates.append(override)
    names = _kube_context_names()
    why: list[str] = []
    for ctx in candidates:
        if ctx not in names:
            why.append(f"your kubeconfig has no context {ctx!r}")
            continue
        api = _api(ctx)
        host = api_host(api)
        if want and host != want:
            why.append(f"your kubeconfig context {ctx!r} now points at {host or 'an unknown host'}")
            continue
        return ctx, api
    raise OcpContextError(
        f"job {job_id} was submitted to {want or 'a cluster'} through kubeconfig context "
        f"{target.context!r}, namespace {target.namespace}; {'; '.join(why)} -- fix the "
        f"kubeconfig, or set LAB_OCP_CONTEXT to a context that points at "
        f"{want or 'that cluster'}"
    )


def client_for_job(job_id: str, target: JobTarget) -> ControllerClient:
    """A controller client for the cluster and namespace ``job_id`` was submitted to
    (:func:`job_api` checks it), on the transport ``LAB_OCP_TRANSPORT`` picks."""
    kind = transport_kind()
    context, api = job_api(job_id, target)
    return _client_on(api, context, target.namespace, kind)


# ---------------------------------------------------------------- preflight helpers
#
# Small, single-purpose kubernetes calls for ``lab doctor`` (``lab.openshift.checks``). Each takes
# the connection :func:`connect` returns and raises our error kinds; the checks never import
# ``kubernetes`` themselves, and tests stub these.


class Conn(NamedTuple):
    api: Any
    namespace: str
    context: str | None
    host: str  # the API server's host[:port] (:func:`api_host`); never a token


def connect(context: str | None = None) -> Conn:
    """The researcher's kubeconfig + namespace, without reading the controller token. The
    context is ``context`` when given (pinned for the command: :func:`default_client`), else
    pinned by name now (:func:`current_context`), so ``lab doctor`` names the one it checked
    even when ``LAB_OCP_CONTEXT`` is unset."""
    context = context or ocp_context() or current_context()
    api = _api(context)
    return Conn(api, ocp_namespace(context), context, api_host(api))


def _reason(exc: BaseException) -> str:
    return str(getattr(exc, "reason", "") or type(exc).__name__)[:200]


def self_subject_review(conn: Conn) -> str:
    """The username the cluster knows us as (SelfSubjectReview); raises :class:`OcpAuthError`
    when the login is missing or expired."""
    from kubernetes import client

    try:
        review = client.AuthenticationV1Api(conn.api).create_self_subject_review(
            client.V1SelfSubjectReview())
    except Exception as exc:  # noqa: BLE001
        status = getattr(exc, "status", None)
        if status == 401:  # the one answer that proves the login is bad
            raise OcpAuthError(f"the cluster refused your login (HTTP 401): {_reason(exc)}"
                               ) from None
        if isinstance(status, int) and status > 0:  # 403 custom RBAC, 404 cluster < 1.27, ...
            raise LabError(f"the cluster answered HTTP {status} to a SelfSubjectReview") from None
        raise _kube_call_error(exc, "asking who you are", needs="a valid login") from None
    user = getattr(getattr(getattr(review, "status", None), "user_info", None), "username", None)
    return str(user or "unknown")


def access_review(conn: Conn, verb: str, resource: str, *, group: str = "",
                  subresource: str = "") -> bool:
    """Whether the cluster would allow ``verb`` on ``resource`` in the namespace (SelfSubject
    AccessReview). Raises when the review itself cannot be made."""
    from kubernetes import client

    attrs = client.V1ResourceAttributes(namespace=conn.namespace, verb=verb, group=group,
                                        resource=resource, subresource=subresource or None)
    body = client.V1SelfSubjectAccessReview(
        spec=client.V1SelfSubjectAccessReviewSpec(resource_attributes=attrs))
    try:
        out = client.AuthorizationV1Api(conn.api).create_self_subject_access_review(body)
    except Exception as exc:  # noqa: BLE001
        raise _kube_call_error(exc, "checking your permissions", needs="a valid login") from None
    return bool(getattr(getattr(out, "status", None), "allowed", False))


def gpu_nodes(conn: Conn) -> list[tuple[str, int]]:
    """``(nvidia.com/gpu.product, nvidia.com/gpu capacity)`` for every node that has the label."""
    from kubernetes import client

    try:
        items = client.CoreV1Api(conn.api).list_node().items
    except Exception as exc:  # noqa: BLE001
        raise _kube_call_error(exc, "listing nodes", needs="list on nodes") from None
    out: list[tuple[str, int]] = []
    for node in items:
        labels = getattr(node.metadata, "labels", None) or {}
        product = labels.get("nvidia.com/gpu.product")
        if not product:
            continue
        cap = str((getattr(node.status, "capacity", None) or {}).get("nvidia.com/gpu", "0"))
        out.append((str(product), int(cap) if cap.isdigit() else 0))
    return out


def namespace_quotas(conn: Conn) -> list[dict[str, Any]]:
    """The namespace's ResourceQuotas: ``{name, scopes, selector, hard, used}`` (raw quantity
    strings; ``selector`` is ``[{scope_name, operator}]``)."""
    from kubernetes import client

    try:
        items = client.CoreV1Api(conn.api).list_namespaced_resource_quota(conn.namespace).items
    except Exception as exc:  # noqa: BLE001
        raise _kube_call_error(exc, "reading resource quotas",
                               needs="list on resourcequotas") from None
    out: list[dict[str, Any]] = []
    for q in items:
        spec = getattr(q, "spec", None)
        status = getattr(q, "status", None)
        out.append({
            "name": str(q.metadata.name),
            "scopes": [str(x) for x in getattr(spec, "scopes", None) or []],
            "selector": [
                {"scope_name": str(getattr(e, "scope_name", "")),
                 "operator": str(getattr(e, "operator", ""))}
                for e in getattr(getattr(spec, "scope_selector", None), "match_expressions", None)
                or []],
            "hard": {str(k): str(v) for k, v in (getattr(status, "hard", None) or {}).items()},
            "used": {str(k): str(v) for k, v in (getattr(status, "used", None) or {}).items()},
        })
    return out


def pvc_phase(conn: Conn, name: str) -> tuple[str, list[str]] | None:
    """``(phase, access_modes)`` of a PVC, ``None`` when it does not exist."""
    from kubernetes import client

    try:
        pvc = client.CoreV1Api(conn.api).read_namespaced_persistent_volume_claim(
            name, conn.namespace)
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "status", None) == 404:  # before mapping: _error_from turns a Status 404
            return None  # into "controller unavailable"
        raise _kube_call_error(exc, f"reading PVC {name}",
                               needs="get on persistentvolumeclaims") from None
    modes = list(getattr(getattr(pvc, "spec", None), "access_modes", None) or [])
    return str(getattr(getattr(pvc, "status", None), "phase", "") or ""), [str(m) for m in modes]


def secret_exists(conn: Conn, name: str) -> bool:
    """Whether Secret ``name`` exists in the namespace. Its data is never parsed or kept: the
    reply is read unparsed (``_preload_content=False``) and released at once. ``False`` only for
    a 404; any other failure raises."""
    from kubernetes import client

    try:
        resp = client.CoreV1Api(conn.api).read_namespaced_secret(
            name, conn.namespace, _preload_content=False)
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, "status", None) == 404:  # before mapping, as pvc_phase does
            return False
        raise _kube_call_error(exc, f"reading Secret {name}", needs="get on secrets") from None
    _close_quietly(resp)
    _release(resp)
    return True


def read_configmap(conn: Conn, name: str) -> dict[str, str] | None:
    """A ConfigMap's data, ``None`` if absent (read from the API server, not the controller)."""
    from lab.openshift import kube

    return kube.real_kube_ops_from(conn.api, conn.namespace).read_configmap(name)


def controller_health(conn: Conn, *, timeout: float = 15.0) -> tuple[int, dict[str, Any] | None]:
    """``(HTTP status, JSON body)`` of ``/healthz`` on a Running ``lab-controller`` pod, Ready or
    not, through a port-forward (no token: ``/healthz`` needs none). For ``lab doctor``: a
    controller whose tick has stalled answers 503 and is NotReady, so the ordinary client --
    Ready pods only -- cannot ask it why. Raises our error kinds when it cannot be asked."""
    transport = PortForwardTransport(conn.api, conn.namespace, ready_only=False)
    what = "asking the lab controller's /healthz"
    try:
        resp = transport.request("GET", "/healthz", headers={"Accept": "application/json"},
                                 timeout=timeout)
    except LabError:
        raise
    except Exception as exc:  # noqa: BLE001 — mapped, as ControllerClient does
        raise _kube_call_error(exc, what, needs=transport.permission("GET")) from None
    try:
        raw: bytes | None = resp.read()
    except Exception:  # noqa: BLE001 — the status alone still says something
        raw = None
    finally:
        resp.close()
    body = _body_json(raw)
    return resp.status, body if isinstance(body, dict) else None


def controller_for(conn: Conn) -> ControllerClient:
    """A controller client over an existing connection (reads the token Secret)."""
    return controller_client(conn.api, conn.namespace)


# ---------------------------------------------------------------- cancel


def _worst(outcomes: Iterable[ReleaseOutcome]) -> ReleaseOutcome:
    seen = set(outcomes)
    for bad in ("failed", "unknown", "in_progress"):
        if bad in seen:
            return bad
    return "confirmed"


def cancel_via_api_detailed(job_id: str, *, target: JobTarget | None = None) -> CancelResult:
    """Cancel ``job_id`` through the Kubernetes API (:func:`cancel_on_cluster`): on the cluster
    and namespace it was submitted to when ``target`` is given (refused, before anything is
    written, when the kubeconfig no longer reaches it: :func:`job_api`), else with the
    researcher's kubeconfig (``LAB_OCP_CONTEXT``/``LAB_OCP_NAMESPACE``)."""
    if target is not None:
        _context, api = job_api(job_id, target)
        return cancel_on_cluster(api, target.namespace, job_id)
    context = ocp_context()
    api = _api(context)
    return cancel_on_cluster(api, ocp_namespace(context), job_id)


def cancel_on_cluster(
    api: Any,
    namespace: str,
    job_id: str,
    *,
    wait_s: float = 60.0,
    poll_s: float = 2.0,
) -> CancelResult:
    """Cancel through the Kubernetes API, so it works with the controller down.

    1. Add ``job_id`` to ConfigMap ``lab-cancel`` (created if missing;
       :func:`lab.openshift.kube.write_cancel_mark`) -- **first**, so the controller can never
       start the job again. If this fails nothing else is done, and the error propagates: the job
       is not cancelled.
    2. Delete every Job labelled ``lab-job-id=<job_id>`` (foreground) and wait, within ``wait_s``
       in total, for their pods to go -- :func:`lab.openshift.controller.release_detailed`'s
       semantics per Job; the worst outcome wins. A Job that appears after the first listing
       (a tick that read the cancel list just before our mark) is released too.

    ``confirmed`` with no Jobs at all means nothing held a GPU. Pods still there after
    ``wait_s`` are ``in_progress``: deleted, inside their termination grace (a job that ignores
    SIGTERM keeps its pod for all of it), which the caller records with an allowance (I4).
    """
    from kubernetes import client

    from lab.openshift import kube
    from lab.openshift.controller import release_detailed

    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    ops = kube._RealKubeOps(api, namespace)
    try:
        ops.mark_cancelled(job_id, stamp)
    except kube.CancelMarkError as exc:
        raise _kube_call_error(exc.cause, f"recording the cancel of {job_id}",
                               needs=f"{exc.verb} on configmaps") from None

    batch = client.BatchV1Api(api)
    deadline = time.monotonic() + max(0.0, wait_s)
    released: set[str] = set()
    segments: set[int] = set()
    outcomes: list[ReleaseOutcome] = []
    details: list[str] = []
    for _ in range(3):  # the first listing, plus re-checks for a Job created during the cancel
        try:
            resp = batch.list_namespaced_job(namespace, label_selector=f"lab-job-id={job_id}",
                                             _request_timeout=kube.API_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 — cannot list: cannot confirm
            err = _kube_call_error(exc, f"listing the Jobs of {job_id}", needs="list on jobs")
            if isinstance(err, OcpAuthError) and not released:
                raise err from None
            outcomes.append("unknown")
            details.append(str(err))
            break
        items = list(getattr(resp, "items", None) or [])
        names = sorted({str(j.metadata.name) for j in items} - released)
        if not names:
            break
        for j in items:
            raw = str((getattr(j.metadata, "labels", None) or {}).get("lab-segment", ""))
            if str(j.metadata.name) in names and raw.isdigit():
                segments.add(int(raw))
        for name in names:
            released.add(name)
            r = release_detailed(ops, name, wait_s=max(0.0, deadline - time.monotonic()),
                                 poll_s=poll_s, lingering="in_progress")
            outcomes.append(r.outcome)
            details.append(r.detail)
    if not released and not details:
        return CancelResult("confirmed", "no segment Job existed; nothing held a GPU")
    return CancelResult(_worst(outcomes), "; ".join(details)[:1000], tuple(sorted(segments)))


def cancel_via_api(job_id: str) -> ReleaseOutcome:
    """:func:`cancel_via_api_detailed`'s outcome alone."""
    return cancel_via_api_detailed(job_id).outcome
