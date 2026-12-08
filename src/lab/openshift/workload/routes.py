"""``/v1/workloads``: the controller's HTTP face of :class:`WorkloadService`.

Pure routing: ``handle`` is given the request's pieces and callbacks for the body and the reply,
so it imports nothing from the server (which maps :class:`WorkloadError` to its own refusal).

Two credentials. Every route takes the admin token (``X-Lab-Token``, checked by the server) --
except the six worker routes (:func:`is_worker_route`), which the server lets through untouched
and which take only the workload's worker token (``X-Lab-Worker-Token``, checked here before
the body is read, then ``check_worker`` with the body's worker id): the admin token is no worker
token there (403), and a worker token is no admin token anywhere else (401).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lab.openshift.workload.model import (
    AppendRequest,
    ItemState,
    WorkloadSpec,
    check_workload_id,
)
from lab.openshift.workload.service import (
    CLAIM_WAIT_MAX_S,
    ITEMS_PAGE_DEFAULT,
    WorkloadError,
    WorkloadService,
)

MAX_APPEND_BYTES = 64 << 20
MAX_SPEC_BYTES = 1 << 20
MAX_BUNDLE_BYTES = 512 << 20
#: A worker call's body: a complete lists every result file (about 150 bytes each).
MAX_WORKER_BYTES = 4 << 20
WORKER_VERBS = frozenset({"claim", "heartbeat", "checkpoint", "release", "complete", "fail"})


def is_worker_route(method: str, parts: list[str]) -> bool:
    """``POST /v1/workloads/<wid>/<verb>`` for the six worker verbs, exactly: the only requests
    the server passes on without the admin token. ``handle`` authenticates them itself."""
    return (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "workloads"]
            and parts[3] in WORKER_VERBS)


class _AppendBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request: AppendRequest
    digest: str | None = None


class _RetryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keys: list[str] | None = None


class _WorkerBody(BaseModel):
    # Unknown fields are refused: a misspelled ``checkpointed`` read as False would fail an
    # item after two windows.
    model_config = ConfigDict(extra="forbid")

    worker_id: str


class _ClaimBody(_WorkerBody):
    max_items: int = Field(default=1, ge=1)  # one item a claim in v1, whatever is asked
    wait_s: float = Field(default=CLAIM_WAIT_MAX_S, ge=0, allow_inf_nan=False)


class _LeaseBody(_WorkerBody):
    lease_id: str


class _ReleaseBody(_LeaseBody):
    checkpointed: bool = False
    reason: str | None = None


class _CompleteBody(_LeaseBody):
    #: The committed ``result.json``'s listing, ``{name: {"sha256", "bytes"}}``: the service
    #: checks it and keeps only the digest it renders to (P2-R20).
    files: dict[str, Any]


class _FailBody(_LeaseBody):
    reason: str


_WORKER_BODIES: dict[str, type[_WorkerBody]] = {
    "claim": _ClaimBody, "heartbeat": _LeaseBody, "checkpoint": _LeaseBody,
    "release": _ReleaseBody, "complete": _CompleteBody, "fail": _FailBody}


def error_body(e: WorkloadError) -> dict[str, Any]:
    """The JSON a refusal is answered with: ``{"error": ...}``, plus ``"broken": true`` for a
    workload the controller cannot load, so a client can tell that 503 from an outage."""
    return {"error": e.message, **({"broken": True} if e.broken else {})}


def _invalid(what: str, e: ValidationError) -> WorkloadError:
    msg = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
    return WorkloadError(400, f"invalid {what}: {msg}")


def _first(query: dict[str, list[str]], key: str) -> str | None:
    raw = (query.get(key) or [""])[0]
    return raw or None


def _states(raw: str | None) -> set[ItemState] | None:
    if raw is None:
        return None
    out: set[ItemState] = set()
    for name in raw.split(","):
        try:
            out.add(ItemState(name))
        except ValueError:
            raise WorkloadError(400, f"unknown item state {name!r}") from None
    return out


def _limit(raw: str | None) -> int:
    if raw is None:
        return ITEMS_PAGE_DEFAULT
    try:
        return int(raw)
    except ValueError:
        raise WorkloadError(400, "limit must be an integer") from None


def handle(
    service: WorkloadService | None,
    method: str,
    parts: list[str],
    query: dict[str, list[str]],
    *,
    body: Callable[[int], bytes],
    chunks: Callable[[int], Iterator[bytes]],
    respond: Callable[[int, Any], None],
    admin: bool,
    worker_token: str | None = None,
    send_file: Callable[[Path], None] | None = None,
) -> None:
    """Serve ``parts`` (which start ``["v1", "workloads"]``). Refusals raise WorkloadError.

    ``admin``: the request carried the admin token. A worker route is authenticated by
    ``worker_token`` alone; any other route requires ``admin`` (the server checks it first --
    this is the second check). ``send_file`` streams a file as the reply (the server's own,
    chunked); without it the files route is not served."""
    if service is None:
        raise WorkloadError(404, "this controller does not serve workloads")
    if not is_worker_route(method, parts) and not admin:
        raise WorkloadError(401, "missing or invalid token")
    rest = parts[2:]
    if not rest:
        if method != "GET":
            raise WorkloadError(405, "method not allowed")
        respond(200, {"workloads": service.list_workloads()})
        return
    wid = rest[0]
    try:
        check_workload_id(wid)
    except ValueError:
        raise WorkloadError(400, "not a workload id") from None
    sub = rest[1:]
    if method == "GET" and len(sub) > 1 and sub[0] == "files" and send_file is not None:
        # An accepted result's file (``service.result_file`` confines it). The server split
        # the path after its one decode, so an encoded "/" or ".." is a part here, and refused.
        send_file(service.result_file(wid, "/".join(sub[1:])))
        return
    if len(rest) > 3 or len(sub) > 1:
        raise WorkloadError(404, "no such route")
    verb = sub[0] if sub else ""
    route = (method, verb)

    if route == ("PUT", "bundle"):
        service.put_bundle(wid, chunks(MAX_BUNDLE_BYTES))
        respond(204, None)
    elif route == ("PUT", ""):
        try:
            spec = WorkloadSpec.model_validate_json(body(MAX_SPEC_BYTES))
        except ValidationError as e:
            raise _invalid("spec", e) from None
        if spec.workload_id != wid:
            raise WorkloadError(400, f"spec workload_id {spec.workload_id} is not {wid}")
        respond(*service.create(spec))
    elif route == ("POST", "append"):
        try:
            req = _AppendBody.model_validate_json(body(MAX_APPEND_BYTES))
        except ValidationError as e:
            raise _invalid("append request", e) from None
        status, receipt = service.append(wid, req.request, client_digest=req.digest)
        respond(status, receipt.model_dump(mode="json"))
    elif route == ("POST", "seal"):
        respond(*service.seal(wid))
    elif route == ("GET", ""):
        respond(200, service.status(wid))
    elif route == ("GET", "items"):
        respond(200, service.items(
            wid, states=_states(_first(query, "state")), group=_first(query, "group"),
            limit=_limit(_first(query, "limit")), cursor=_first(query, "cursor")))
    elif route == ("GET", "manifest"):
        respond(200, service.manifest(wid, limit=_limit(_first(query, "limit")),
                                      cursor=_first(query, "cursor")))
    elif method == "POST" and verb in WORKER_VERBS:
        service.check_worker_token(wid, worker_token or "")  # no body read without a token
        respond(200, _worker(service, wid, verb, body(MAX_WORKER_BYTES), worker_token))
    elif route == ("POST", "pause"):
        respond(200, service.pause(wid))
    elif route == ("POST", "resume"):
        respond(200, service.resume(wid))
    elif route == ("POST", "cancel"):
        respond(200, service.cancel(wid))
    elif route == ("POST", "retry"):
        try:
            retry = _RetryBody.model_validate_json(body(MAX_SPEC_BYTES) or b"{}")
        except ValidationError as e:
            raise _invalid("retry request", e) from None
        respond(200, service.retry(wid, retry.keys))
    else:
        raise WorkloadError(404, "no such route")


def _worker(service: WorkloadService, wid: str, verb: str, raw: bytes,
            token: str | None) -> dict[str, Any]:
    """One worker call (its token already checked): its body, then its caller
    (``check_worker``: the token again and a live worker id), then the operation."""
    try:
        req = _WORKER_BODIES[verb].model_validate_json(raw)
    except ValidationError as e:
        raise _invalid(f"{verb} request", e) from None
    service.check_worker(wid, token or "", req.worker_id)
    wkr = req.worker_id
    if isinstance(req, _ClaimBody):
        return service.claim(wid, wkr, wait_s=req.wait_s)
    if not isinstance(req, _LeaseBody):  # every other verb's body names its lease
        raise WorkloadError(404, "no such route")
    if isinstance(req, _ReleaseBody):
        return service.release(wid, wkr, req.lease_id, checkpointed=req.checkpointed,
                               reason=req.reason)
    if isinstance(req, _CompleteBody):
        return service.complete(wid, wkr, req.lease_id, req.files)
    if isinstance(req, _FailBody):
        return service.fail(wid, wkr, req.lease_id, req.reason)
    if verb == "heartbeat":
        return service.heartbeat(wid, wkr, req.lease_id)
    return service.checkpoint(wid, wkr, req.lease_id)


__all__ = ["MAX_APPEND_BYTES", "MAX_WORKER_BYTES", "WORKER_VERBS", "error_body", "handle",
           "is_worker_route"]
