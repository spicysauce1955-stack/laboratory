"""``/v1/workloads``: the controller's HTTP face of :class:`WorkloadService`.

Pure routing: ``handle`` is given the request's pieces and callbacks for the body and the reply,
so it imports nothing from the server (which maps :class:`WorkloadError` to its own refusal).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from lab.openshift.workload.model import (
    AppendRequest,
    ItemState,
    WorkloadSpec,
    check_workload_id,
)
from lab.openshift.workload.service import ITEMS_PAGE_DEFAULT, WorkloadError, WorkloadService

MAX_APPEND_BYTES = 64 << 20
MAX_SPEC_BYTES = 1 << 20
MAX_BUNDLE_BYTES = 512 << 20


class _AppendBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request: AppendRequest
    digest: str | None = None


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
) -> None:
    """Serve ``parts`` (which start ``["v1", "workloads"]``). Refusals raise WorkloadError."""
    if service is None:
        raise WorkloadError(404, "this controller does not serve workloads")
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
    else:
        raise WorkloadError(404, "no such route")


__all__ = ["MAX_APPEND_BYTES", "error_body", "handle"]
