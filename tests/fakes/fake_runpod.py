"""An in-memory RunPod REST v2 account for fleet tests, shaped like a ``requests`` session: the
adapter calls ``request(method, url, params=, json=, headers=, timeout=)`` and reads
``status_code`` and ``json()`` off the reply. Records every call; never touches the network.

Shapes follow the v2 OpenAPI spec and the live L1 spike (research/19-multi-provider-fleet/
runpod-l1-spike.md, refs/phase1.log): ``{"gpus": [...]}`` for the catalog (``price.{community,
secure}``, ``availability``, the per-cloud ``community``/``secure`` flags; a price of 0 is "not
sold in that cloud"), ``{"pods": [...], "pagination": {"nextCursor", "hasNextPage"}}`` for the
pod listing (newest first), problem+json errors (``{"detail", "status", "title"}``), 201 with
the pod on a create, 204 on a delete, 404 ``"pod not found"`` for a pod that is gone, the
``Idempotency-Key`` replaying the first create's pod (a different body under the same key is a
409), unknown body fields a 422, and the out-of-stock 400 word for word.

With a ``world`` (``test_fleet_loop.World``) a create starts a simulated worker from the boot
script (``entrypoint[2]``), and a pod whose worker ended itself is gone from the listing, as
``restarts {NEVER, terminateOnExit}`` removes it on RunPod.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

OUT_OF_STOCK = ("There are no longer any instances available with the requested "
                "specifications. Please refresh and try again.")

#: Fields a create body may carry (CreatePodRequest); anything else is a 422, as on RunPod.
CREATE_FIELDS = frozenset({
    "name", "image", "cloud", "cpu", "dataCenterIds", "globalNetworking", "gpu", "mounts",
    "startJupyter", "startSsh", "templateId", "queue", "stopAt", "restarts", "args", "cmd",
    "entrypoint", "disk", "env", "ports", "registry",
})

_TITLES = {400: "Bad Request", 401: "Unauthorized", 402: "Payment Required", 403: "Forbidden",
           404: "Not Found", 409: "Conflict", 413: "Content Too Large",
           422: "Unprocessable Entity", 429: "Too Many Requests",
           500: "Internal Server Error", 502: "Bad Gateway", 503: "Service Unavailable"}


def gpu_row(gid: str, *, community: float, secure: float, availability: str = "HIGH",
            manufacturer: str = "NVIDIA", in_community: bool = True, in_secure: bool = True,
            name: str | None = None, memory: int = 24) -> dict[str, Any]:
    """One catalog row as ``GET /v2/catalog/gpus?include=AVAILABILITY&product=POD`` serves it
    (refs/catalog_*.json): ``availability`` is the stock in the cloud the read asked for."""
    return {
        "availability": availability, "community": in_community, "id": gid,
        "manufacturer": manufacturer,
        "maxCount": {"community": 8 if in_community else 0, "secure": 8 if in_secure else 0},
        "memory": memory, "name": name or gid.replace("NVIDIA GeForce ", ""), "pool": None,
        "price": {"community": community, "secure": secure},
        "secure": in_secure,
    }


def real_catalog() -> dict[str, list[dict[str, Any]]]:
    """A slice of the catalog read live on 2026-12-20 (refs/catalog_*.json), per cloud."""
    return {
        "COMMUNITY": [
            gpu_row("AMD Instinct MI300X OAM", community=0.5, secure=2.39, availability="NONE",
                    manufacturer="AMD", in_community=False, memory=192),
            gpu_row("NVIDIA GeForce RTX 3070", community=0.13, secure=0, availability="LOW",
                    in_secure=False, memory=8),
            gpu_row("NVIDIA GeForce RTX 4090", community=0.34, secure=0.89, availability="LOW"),
            gpu_row("NVIDIA GeForce RTX 5090", community=0.69, secure=1.39, availability="NONE",
                    memory=32),
            gpu_row("NVIDIA L4", community=0.44, secure=0.69, availability="NONE",
                    in_community=False),
            gpu_row("unknown", community=0, secure=0, availability="NONE",
                    manufacturer="UNKNOWN", in_community=False, in_secure=False),
        ],
        "SECURE": [
            gpu_row("AMD Instinct MI300X OAM", community=0.5, secure=2.39, availability="HIGH",
                    manufacturer="AMD", in_community=False, memory=192),
            gpu_row("NVIDIA GeForce RTX 3070", community=0.13, secure=0, availability="NONE",
                    in_secure=False, memory=8),
            gpu_row("NVIDIA GeForce RTX 4090", community=0.34, secure=0.89, availability="HIGH"),
            gpu_row("NVIDIA GeForce RTX 5090", community=0.69, secure=1.39, availability="LOW",
                    memory=32),
            gpu_row("NVIDIA L4", community=0.44, secure=0.69, availability="MEDIUM",
                    in_community=False),
            gpu_row("unknown", community=0, secure=0, availability="NONE",
                    manufacturer="UNKNOWN", in_community=False, in_secure=False),
        ],
    }


class FakeResponse:
    def __init__(self, status_code: int, body: Any = None,
                 headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no JSON body")  # what requests raises on an empty body
        return self._body

    @property
    def text(self) -> str:
        return "" if self._body is None else json.dumps(self._body)


def problem(status: int, detail: str) -> FakeResponse:
    """An RFC 9457 problem+json error reply, as RunPod sends them."""
    return FakeResponse(status, {"detail": detail, "status": status,
                                 "title": _TITLES.get(status, "Error")})


class CreateThenRaise:
    """A scripted create: the pod is made, then the reply is lost to ``exc`` (a timeout after
    the server acted)."""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc


class FakeRunPod:
    """The account. ``script[route]`` is a queue the next calls to that route consume, one item
    each: an ``int`` (that status, a problem body from ``details`` or a default), a
    :class:`FakeResponse`, an exception (raised: the reply is lost and nothing happened), or a
    :class:`CreateThenRaise` (the create happens, then the reply is lost). Routes: ``catalog``,
    ``list``, ``create``, ``get``, ``patch``, ``delete``, ``billing``."""

    def __init__(self, *, catalog: dict[str, list[dict[str, Any]]] | None = None,
                 page_size: int = 1000, world: Any = None,
                 clock: Callable[[], float] | None = None) -> None:
        self.catalog = catalog if catalog is not None else real_catalog()
        self.page_size = page_size
        self.world = world
        self.clock = clock
        self.pods: dict[str, dict[str, Any]] = {}  # pod id -> row, oldest first
        self.idem: dict[str, tuple[str, str]] = {}  # Idempotency-Key -> (body json, pod id)
        self.out_of_stock: set[tuple[str, str]] = set()  # (gpu id, cloud)
        self.script: dict[str, list[Any]] = {}
        self.details: dict[int, str] = {}
        self.billing: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []
        self.call_times: list[float] = []
        self.next_n = 0
        self.workers: dict[str, Any] = {}  # pod id -> SimWorker (with a world)

    # -- the session interface ----------------------------------------------------------------
    def request(self, method: str, url: str, *, params: dict[str, Any] | None = None,
                json: Any = None, headers: dict[str, str] | None = None,
                timeout: Any = None, **kw: Any) -> FakeResponse:
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.netloc == "api.runpod.io", url
        path = parts.path
        assert path.startswith("/v2/"), url
        call = {"method": method, "path": path, "params": dict(params or {}), "json": json,
                "headers": dict(headers or {}), "timeout": timeout}
        self.calls.append(call)
        if self.clock is not None:
            self.call_times.append(self.clock())
        route = self._route(method, path)
        queue = self.script.get(route)
        item = queue.pop(0) if queue else None
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, FakeResponse):
            return item
        if isinstance(item, int):
            return problem(item, self.details.get(item, _TITLES.get(item, "error")))
        reply = self._serve(route, method, path, call)
        if isinstance(item, CreateThenRaise):
            raise item.exc
        return reply

    # -- helpers for tests --------------------------------------------------------------------
    def add_pod(self, pid: str, name: str, *, status: str = "RUNNING", cost: Any = 0.34,
                **extra: Any) -> dict[str, Any]:
        row = self._pod_row(pid, name, image="img", cloud="COMMUNITY",
                            gpu_id="NVIDIA GeForce RTX 4090", cost=cost, disk=50,
                            entrypoint=["bash", "-c", "echo boot"], stop_at=None)
        row["status"] = status
        row.update(extra)
        self.pods[pid] = row
        return row

    def calls_to(self, route: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if self._route(c["method"], c["path"]) == route]

    def listed(self) -> list[str]:
        """Pod ids the listing serves: a pod whose worker ended itself is gone."""
        return [p for p in self.pods
                if p not in self.workers or getattr(self.workers[p], "alive", True)]

    # -- the routes ---------------------------------------------------------------------------
    @staticmethod
    def _route(method: str, path: str) -> str:
        if path == "/v2/catalog/gpus" and method == "GET":
            return "catalog"
        if path == "/v2/pods":
            return {"GET": "list", "POST": "create"}.get(method, "other")
        if path.startswith("/v2/pods/") and path.count("/") == 3:
            return {"GET": "get", "PATCH": "patch", "DELETE": "delete"}.get(method, "other")
        if path == "/v2/billing/pods" and method == "GET":
            return "billing"
        return "other"

    def _serve(self, route: str, method: str, path: str, call: dict[str, Any]) -> FakeResponse:
        if route == "catalog":
            p = call["params"]
            if p.get("include") != "AVAILABILITY" or p.get("product") != "POD":
                return problem(400, "include=AVAILABILITY requires product")
            return FakeResponse(200, {"gpus": [dict(r) for r in
                                               self.catalog.get(p.get("cloud", "SECURE"), [])]})
        if route == "list":
            return self._list(call["params"])
        if route == "create":
            return self._create(call)
        if route == "billing":
            pod = call["params"].get("podId")
            recs = [r for r in self.billing if pod is None or r.get("podId") == pod]
            return FakeResponse(200, {"records": recs, "metadata": {"recordCount": len(recs)}})
        pid = path.rsplit("/", 1)[1]
        if pid not in self.listed():
            return problem(404, "pod not found")
        if route == "get":
            return FakeResponse(200, dict(self.pods[pid]))
        if route == "patch":
            body = call["json"] or {}
            if set(body) - {"stopAt"}:
                return problem(422, "additional properties not allowed")
            if self.pods[pid]["status"] == "EXITED":
                return problem(400, "stopAt is rejected on a stopped pod")
            self.pods[pid]["stopAt"] = body["stopAt"]
            return FakeResponse(200, dict(self.pods[pid]))
        if route == "delete":
            del self.pods[pid]
            w = self.workers.pop(pid, None)
            if w is not None:
                w.alive = False
            return FakeResponse(204)
        return problem(404, "not found")

    def _list(self, params: dict[str, Any]) -> FakeResponse:
        newest_first = list(reversed(self.listed()))
        limit = min(int(params.get("limit", 1000)), self.page_size)
        start = int(params["cursor"]) if "cursor" in params else 0
        page = newest_first[start:start + limit]
        more = start + limit < len(newest_first)
        return FakeResponse(200, {
            "pods": [dict(self.pods[p]) for p in page],
            "pagination": {"nextCursor": str(start + limit) if more else None,
                           "hasNextPage": more},
        })

    def _create(self, call: dict[str, Any]) -> FakeResponse:
        body = call["json"]
        if not isinstance(body, dict):
            return problem(422, "body must be an object")
        if len(json.dumps(body)) > 102400:
            return problem(413, "request body too large")
        extra = set(body) - CREATE_FIELDS
        if extra:
            return problem(422, f"$: additional properties {sorted(extra)} not allowed")
        if "name" not in body or "image" not in body or "gpu" not in body:
            return problem(422, "name, image and gpu are required")
        key = call["headers"].get("Idempotency-Key")
        text = json.dumps(body, sort_keys=True)
        if key is not None and key in self.idem:
            seen, pid = self.idem[key]
            if seen != text:
                return problem(409, "Idempotency-Key reused with a different body")
            return FakeResponse(201, dict(self.pods[pid]))
        gid, cloud = body["gpu"].get("id"), body.get("cloud", "SECURE")
        row = next((r for r in self.catalog.get(cloud, []) if r["id"] == gid), None)
        if row is None:
            return problem(422, f"Unknown GPU type: {gid}")
        if (gid, cloud) in self.out_of_stock:
            return problem(400, OUT_OF_STOCK)
        self.next_n += 1
        pid = f"pod{self.next_n:011d}"
        pod = self._pod_row(pid, body["name"], image=body["image"], cloud=cloud, gpu_id=gid,
                            cost=row["price"][cloud.lower()], disk=body.get("disk", 50),
                            entrypoint=body.get("entrypoint"), stop_at=body.get("stopAt"))
        pod["restarts"].update(body.get("restarts") or {})
        self.pods[pid] = pod
        if key is not None:
            self.idem[key] = (text, pid)
        if self.world is not None:
            self._start_worker(pid, body)
        return FakeResponse(201, dict(pod))

    def _start_worker(self, pid: str, body: dict[str, Any]) -> None:
        from test_fleet_loop import SimWorker

        entry = body.get("entrypoint") or []
        assert entry[:2] == ["bash", "-c"], entry
        w = SimWorker(self.world, f"runpod:{pid}", entry[2])  # type: ignore[arg-type]
        w.gpu = body["gpu"]["id"].replace("NVIDIA GeForce ", "")
        self.workers[pid] = w
        self.world.workers[f"runpod:{pid}"] = w

    @staticmethod
    def _pod_row(pid: str, name: str, *, image: str, cloud: str, gpu_id: str, cost: Any,
                 disk: int, entrypoint: list[str] | None, stop_at: str | None) -> dict[str, Any]:
        args = json.dumps({"entrypoint": entrypoint or []})
        return {
            "id": pid, "name": name, "image": image, "args": args, "disk": disk, "ports": [],
            "env": {}, "registry": None, "status": "RUNNING",
            "actions": ["stop", "restart", "terminate"], "mounts": {},
            "gpu": {"id": gpu_id, "count": 1, "vcpuCount": 16, "memory": 62},
            "cloud": cloud, "dataCenterId": None, "cudaVersion": "13.0",
            "ssh": {"proxy": None, "direct": None}, "template": None, "cost": cost,
            "locked": False, "globalNetworking": {"enabled": False}, "runtime": None,
            "createdAt": "2026-12-20T11:23:21Z", "startedAt": "2026-12-20T11:23:22.275Z",
            "stopAt": stop_at, "entrypoint": entrypoint or [], "cmd": [],
            "restarts": {"policy": "ALWAYS", "max": None, "terminateOnExit": False,
                         "count": 0, "lastExitCode": None},
        }
