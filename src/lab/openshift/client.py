"""The laptop's client for the in-cluster controller's HTTP API (:mod:`lab.openshift.server`).

Requests go through the Kubernetes API server's **service proxy** with the researcher's own
kubeconfig credentials — there is no Route or Ingress — and carry the controller's shared token
in ``X-Lab-Token`` (read once per process from Secret ``lab-controller-token``). The generated
``connect_*_service_proxy`` methods cannot carry a request body, so every call goes through
``ApiClient.call_api`` with ``_preload_content=False`` and is decoded here.

Errors come back as three :class:`~lab.core.LabError` kinds the backend acts on differently:

* :class:`OcpAuthError` -- the API server refused us (401/403: the ``oc login`` token expired, or
  the user lacks ``services/proxy``), or the controller refused the lab token. Always names
  ``oc login``. A one-shot ``lab status`` reports it; ``lab wait`` treats it as "no news yet".
* :class:`ControllerUnavailable` -- the proxy answered 502/503/504, the ``lab-controller``
  Service does not exist, or there was no answer at all. Status falls back to the recorded state.
* :class:`ControllerError` -- the controller answered with any other error (``status`` set).

Like :mod:`lab.openshift.kube`, this module imports ``kubernetes`` only **inside function
bodies**, so it imports without the ``openshift`` extra. The token is never logged, never put in
an exception message, and never written anywhere.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple
from urllib.parse import quote

from lab.core import LabError

if TYPE_CHECKING:
    from lab.openshift.objects import OcpJobSpec

SERVICE = "lab-controller"
PORT = 8080
TOKEN_SECRET = "lab-controller-token"
TOKEN_KEY = "token"
CANCEL_CONFIGMAP = "lab-cancel"
#: The controller refuses a larger bundle (``server.MAX_BUNDLE_BYTES``); refuse it before sending.
MAX_BUNDLE_BYTES = 512 << 20
#: ``/logs?tail=`` is clamped to this by the controller; it is what "the whole log" can mean.
MAX_LOG_TAIL = 100_000
_TIMEOUT = (10.0, 60.0)  # (connect, read) seconds for an ordinary request
_TRANSFER_TIMEOUT = (10.0, 900.0)  # bundle uploads and file downloads
_CHUNK = 1 << 20

ReleaseOutcome = Literal["confirmed", "failed", "unknown"]

_LOGIN_HINT = "log in again: oc login"


class OcpAuthError(LabError):
    """The cluster or the controller refused our credentials. The message always says how to
    fix it (``oc login``), and never carries the token."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail if _LOGIN_HINT in detail else f"{detail} ({_LOGIN_HINT})")


class ControllerUnavailable(LabError):
    """The controller could not be reached (502/503/504, no Service, no answer)."""


class ControllerError(LabError):
    """The controller answered with an error. ``status`` is the HTTP status."""

    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(message if status is None else f"HTTP {status}: {message}")
        self.status = status


class CancelResult(NamedTuple):
    outcome: ReleaseOutcome
    detail: str


# ---------------------------------------------------------------- error mapping


def _is_transport_error(exc: BaseException) -> bool:
    """No HTTP answer at all: a socket/TLS/pool failure, or the client's status-0 ApiException."""
    if isinstance(exc, (OSError, TimeoutError)):
        return True
    root = type(exc).__module__.split(".")[0]
    if root in ("urllib3", "http", "ssl", "socket", "requests"):
        return True
    status = getattr(exc, "status", None)
    return type(exc).__name__ == "ApiException" and not status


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
    if status >= 500:  # the proxy's 502/503/504, or the controller's own 500
        return ControllerUnavailable(
            f"the lab controller is unavailable ({what}: HTTP {status} {message})"
        )
    if status == 404 and from_api_server:
        return ControllerUnavailable(
            f"no lab controller answers in this namespace ({what}: {message}); "
            "run `lab openshift setup`"
        )
    return ControllerError(status, f"{what}: {message}")


def _kube_call_error(exc: BaseException, what: str, *, needs: str) -> LabError:
    """A ``kubernetes`` API call's exception -> our error kinds (auth / unavailable / other)."""
    if _is_transport_error(exc):
        return ControllerUnavailable(f"the cluster did not answer {what}: {type(exc).__name__}")
    status = getattr(exc, "status", None)
    if isinstance(status, int) and status > 0:
        return _error_from(status, getattr(exc, "body", None), str(getattr(exc, "reason", "")),
                           what, needs=needs)
    return LabError(f"{what} failed: {type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- the client


class ControllerClient:
    """One method per controller route. ``api`` is a ``kubernetes.client.ApiClient`` (or a test
    stand-in with the same ``call_api``)."""

    def __init__(self, api: Any, namespace: str, token: str) -> None:
        self.api = api
        self.namespace = namespace
        self._token = token

    def __repr__(self) -> str:  # never the token
        return f"ControllerClient(namespace={self.namespace!r})"

    def _proxy_path(self, path: str) -> str:
        return (f"/api/v1/namespaces/{quote(self.namespace, safe='')}/services/"
                f"http:{SERVICE}:{PORT}/proxy/{path}")

    def _call(
        self,
        method: str,
        path: str,
        *,
        what: str,
        query: list[tuple[str, str]] | None = None,
        body: Any = None,
        content_type: str | None = None,
        timeout: tuple[float, float] = _TIMEOUT,
    ) -> Any:
        """One request; returns the raw (unread) response on 2xx, raises our error kinds."""
        headers = {"X-Lab-Token": self._token, "Accept": "application/json"}
        # The RBAC verb the API server checks on the proxy subresource for this HTTP method.
        needs = f"{'update' if method == 'PUT' else method.lower()} on services/proxy"
        if content_type is not None:
            headers["Content-Type"] = content_type
        try:
            resp = self.api.call_api(
                self._proxy_path(path),
                method,
                query_params=query or [],
                header_params=headers,
                body=body,
                auth_settings=["BearerToken"],
                _preload_content=False,
                _request_timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001 — mapped below; never re-raised raw
            raise _kube_call_error(exc, what, needs=needs) from None
        status = int(getattr(resp, "status", 200) or 200)
        if not 200 <= status < 300:
            raw = getattr(resp, "data", None)
            _release(resp)
            raise _error_from(status, raw, "", what, needs=needs)
        return resp

    def _json(self, method: str, path: str, *, what: str, **kw: Any) -> Any:
        resp = self._call(method, path, what=what, **kw)
        try:
            raw = resp.data
        except Exception as exc:  # noqa: BLE001 — a body cut off mid-read is no answer
            raise ControllerUnavailable(f"{what}: the reply was cut off "
                                        f"({type(exc).__name__})") from None
        finally:
            _release(resp)
        if not raw:
            return None
        data = _body_json(raw)
        if data is None:
            raise ControllerError(None, f"{what}: the controller's reply is not JSON")
        return data

    # ------------------------------------------------------------ routes

    def healthz(self) -> dict[str, Any]:
        out: dict[str, Any] = self._json("GET", "healthz", what="the controller health check")
        return out

    def upload_bundle(self, job_id: str, data: bytes) -> None:
        """``PUT /v1/jobs/{id}/bundle`` with a Content-Length (the controller refuses chunked).

        The kubernetes client cannot send a file object through ``call_api``, so the bundle is
        sent from memory; it is capped at :data:`MAX_BUNDLE_BYTES` here, before anything is sent,
        and the controller streams it to its volume. The controller may answer 409 (the job id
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
                   body=spec.model_dump(mode="json"), content_type="application/json")

    def record(self, job_id: str) -> dict[str, Any]:
        out: dict[str, Any] = self._json("GET", f"v1/jobs/{job_id}",
                                         what=f"reading the state of {job_id}")
        return out

    def logs(self, job_id: str, tail: int | None) -> list[str]:
        n = MAX_LOG_TAIL if tail is None else max(0, min(int(tail), MAX_LOG_TAIL))
        if n == 0:
            return []
        out = self._json("GET", f"v1/jobs/{job_id}/logs", what=f"reading the logs of {job_id}",
                         query=[("tail", str(n))])
        return [str(x) for x in (out or {}).get("lines", [])]

    def metrics(
        self, job_id: str, names: Iterable[str] | None, since_step: int | None
    ) -> list[dict[str, Any]]:
        query: list[tuple[str, str]] = []
        if since_step is not None:
            query.append(("since_step", str(int(since_step))))
        wanted = [n for n in (names or []) if n]
        if wanted:
            query.append(("names", ",".join(wanted)))
        out = self._json("GET", f"v1/jobs/{job_id}/metrics",
                         what=f"reading the metrics of {job_id}", query=query)
        return [p for p in (out or {}).get("points", []) if isinstance(p, dict)]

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
        dest = Path(dest)
        tmp: str | None = None
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.",
                                       suffix=".part")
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
            _release(resp)

    def schedule(self) -> dict[str, Any]:
        out: dict[str, Any] = self._json("GET", "v1/schedule", what="reading the window schedule")
        return out

    def storage(self) -> dict[str, Any]:
        out: dict[str, Any] = self._json("GET", "v1/storage",
                                         what="reading the volume's free space")
        return out

    def list_jobs(self) -> list[dict[str, Any]]:
        """Every job on the volume: ``{job_id, state, terminal_at, bytes}`` (``lab openshift gc``)."""
        out: list[dict[str, Any]] = self._json("GET", "v1/jobs", what="listing the volume's jobs")
        return out

    def delete_job(self, job_id: str) -> None:
        """Remove a *finished* job's directory; the controller refuses (409) any other."""
        self._json("DELETE", f"v1/jobs/{quote(job_id, safe='')}", what=f"deleting job {job_id}")

    def egress(self) -> dict[str, Any]:
        out: dict[str, Any] = self._json("GET", "v1/probe/egress", what="running the egress probe")
        return out


def _stream(resp: Any, what: str) -> Iterable[bytes]:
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


def _api(context: str | None) -> Any:
    """The kubeconfig's ApiClient. A missing kubeconfig or context means "not logged in"."""
    from lab.openshift import kube

    try:
        import kubernetes  # noqa: F401 — only to say which extra is missing
    except ImportError:
        raise LabError(
            "--backend openshift needs the `openshift` extra (the Kubernetes client): "
            'uv add "laboratory[openshift] @ git+https://github.com/spicysauce1955-stack/'
            'laboratory@vX.Y.Z"'
        ) from None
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
    """A client for ``namespace`` over an already-built ``api``; the token is read from its
    Secret (uncached; the operator commands call this once)."""
    return ControllerClient(api, namespace, read_token(api, namespace))


def default_client() -> ControllerClient:
    """A client over the researcher's kubeconfig (``LAB_OCP_CONTEXT``, else the current one) and
    namespace (``LAB_OCP_NAMESPACE``, else the context's). The controller token is read from its
    Secret once per process and cached; it is never logged."""
    context = ocp_context()
    api = _api(context)
    namespace = ocp_namespace(context)
    key = (context, namespace)
    token = _TOKENS.get(key)
    if token is None:
        token = _TOKENS[key] = read_token(api, namespace)
    return ControllerClient(api, namespace, token)


# ---------------------------------------------------------------- cancel


def _worst(outcomes: Iterable[ReleaseOutcome]) -> ReleaseOutcome:
    seen = set(outcomes)
    if "failed" in seen:
        return "failed"
    if "unknown" in seen:
        return "unknown"
    return "confirmed"


def cancel_via_api_detailed(job_id: str) -> CancelResult:
    """Cancel ``job_id`` through the Kubernetes API with the researcher's kubeconfig
    (``LAB_OCP_CONTEXT``/``LAB_OCP_NAMESPACE``): :func:`cancel_on_cluster`."""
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

    1. Add ``job_id`` to ConfigMap ``lab-cancel`` (created if missing) -- **first**, so the
       controller can never start the job again. If this fails nothing else is done, and the
       error propagates: the job is not cancelled.
    2. Delete every Job labelled ``lab-job-id=<job_id>`` (foreground) and wait, within ``wait_s``
       in total, for their pods to go -- :func:`lab.openshift.controller.release_detailed`'s
       three-state semantics per Job; the worst outcome wins. A Job that appears after the
       first listing (a tick that read the cancel list just before our mark) is released too.

    ``confirmed`` with no Jobs at all means nothing held a GPU.
    """
    from kubernetes import client

    from lab.openshift import kube
    from lab.openshift.controller import release_detailed

    core = client.CoreV1Api(api)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        core.patch_namespaced_config_map(CANCEL_CONFIGMAP, namespace, {"data": {job_id: stamp}})
    except Exception as exc:  # noqa: BLE001
        err = _kube_call_error(exc, f"recording the cancel of {job_id}",
                               needs="patch on configmaps")
        if not (isinstance(err, ControllerError) and err.status == 404):
            raise err from None
        try:
            core.create_namespaced_config_map(namespace, {
                "apiVersion": "v1", "kind": "ConfigMap",
                "metadata": {"name": CANCEL_CONFIGMAP, "namespace": namespace},
                "data": {job_id: stamp},
            })
        except Exception as exc2:  # noqa: BLE001
            raise _kube_call_error(exc2, f"recording the cancel of {job_id}",
                                   needs="create on configmaps") from None

    ops = kube._RealKubeOps(api, namespace)
    batch = client.BatchV1Api(api)
    deadline = time.monotonic() + max(0.0, wait_s)
    released: set[str] = set()
    outcomes: list[ReleaseOutcome] = []
    details: list[str] = []
    for _ in range(3):  # the first listing, plus re-checks for a Job created during the cancel
        try:
            resp = batch.list_namespaced_job(namespace, label_selector=f"lab-job-id={job_id}")
        except Exception as exc:  # noqa: BLE001 — cannot list: cannot confirm
            err = _kube_call_error(exc, f"listing the Jobs of {job_id}", needs="list on jobs")
            if isinstance(err, OcpAuthError) and not released:
                raise err from None
            outcomes.append("unknown")
            details.append(str(err))
            break
        names = sorted({str(j.metadata.name) for j in (getattr(resp, "items", None) or [])}
                       - released)
        if not names:
            break
        for name in names:
            released.add(name)
            r = release_detailed(ops, name, wait_s=max(0.0, deadline - time.monotonic()),
                                 poll_s=poll_s)
            outcomes.append(r.outcome)
            details.append(r.detail)
    if not released and not details:
        return CancelResult("confirmed", "no segment Job existed; nothing held a GPU")
    return CancelResult(_worst(outcomes), "; ".join(details)[:1000])


def cancel_via_api(job_id: str) -> ReleaseOutcome:
    """:func:`cancel_via_api_detailed`'s outcome alone."""
    return cancel_via_api_detailed(job_id).outcome
