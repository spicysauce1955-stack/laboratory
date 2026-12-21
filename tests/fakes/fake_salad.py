"""An in-memory SaladCloud (Container Engine) organization for fleet tests, shaped like a
``requests`` session: the adapter calls ``request(method, url, params=, json=, headers=,
timeout=)`` and reads ``status_code`` and ``json()`` off the reply. Records every call; never
touches the network.

Shapes follow the public OpenAPI (``0.9.0-alpha.17``, copied under
``.superpowers/sdd/2026-12-20-multi-provider-fleet/refs/raw/reference_saladcloud-api_*.md``) and
the docs read for ``research/19-multi-provider-fleet/salad.md``; nothing here was read off a live
account (the Salad spike G1 is deferred), so every choice below the documented shapes is the
fake's own, and says so:

* ``GET /organizations/{org}/gpu-classes`` -> ``{"items": [GpuClass]}``, prices as *strings*
  per priority. The class names (``RTX 4090 (24 GB)``) are the plan's spelling, not a live read.
* ``POST /organizations/{org}/availability/sce-gpu-availability`` -> ``available_gpu_<priority>``
  counts, summed over the classes asked about.
* ``GET /organizations/{org}/quotas`` -> ``container_groups_quotas.container_replicas_quota`` /
  ``container_replicas_used`` (used: every group not stopped counts its replicas, plus
  ``quota_used_elsewhere``).
* ``GET|POST /organizations/{org}/projects/{project}/containers`` -> ``{"items": [...]}`` (no
  pagination: the operation defines none) / 201 with the group.
* ``GET .../containers/{name}/instances`` -> ``{"instances": [...]}``; ``POST .../stop`` 202;
  ``DELETE .../containers/{name}`` 202 (the group leaves the listing at once here -- on Salad
  the delete is asynchronous); 404 for a group that is not there.
* Errors are problem+json with a ``type`` naming the cause (``name_conflict``,
  ``replicas_quota_exceeded``, ``no_credits_available``, ``invalid_gpu_option``,
  ``container_group_update_exception`` -- the troubleshooting page's table). A group name is
  never reusable, even after its delete. A command element where ``curl``/``wget``/``perl``
  comes right after ``;``, ``|`` or ``||`` is refused with ``container_group_update_exception``
  (the documented security filter). Unknown fields in a create body are a 400: the fake is
  stricter than the schema says, to catch a misspelt field.

Instance lifecycle (the fake's model, G1 settles the real one): a created group gets one
instance, ``running`` -- or ``allocating`` for ever when its class is in ``never_allocate``. A
stop clears the instances and the group reads ``stopped``. With ``restart_policy: never`` (the
provisional value) a simulated worker that ends leaves the group ``stopped`` with no instance.

With a ``world`` (``test_fleet_loop.World``) a create starts a simulated worker from the boot
script, fetched from R2 through the pre-signed URL in the container's command, as a Salad box
does at boot.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

ORG = "lab-org"
PROJECT = "lab-proj"
PRIORITIES = ("batch", "low", "medium", "high")
_DEFAULT_AVAILABLE = {p: 5 for p in PRIORITIES}
_NAME = re.compile(r"[a-z][a-z0-9-]{0,61}[a-z0-9]")
#: The documented security filter: curl, wget or perl right after ``;``, ``|`` or ``||``.
_FILTERED = re.compile(r"(?:;|\|\|?)\s*(?:curl|wget|perl)\b")

#: Fields a create body may carry (ContainerGroupPrototype / CreateContainer /
#: CreateContainerResourceRequirements); anything else is a 400 here.
CREATE_FIELDS = frozenset({
    "autostart_policy", "container", "country_codes", "display_name", "liveness_probe", "name",
    "networking", "queue_autoscaler", "queue_connection", "readiness_probe", "replicas",
    "restart_policy", "scaling-actions", "scheduled-scaling-enabled", "startup_probe",
})
CONTAINER_FIELDS = frozenset({
    "command", "environment_variables", "image", "image_caching", "logging", "priority",
    "registry_authentication", "resources",
})
RESOURCE_FIELDS = frozenset({"cpu", "gpu_classes", "memory", "shm_size", "storage_amount"})

_TITLES = {400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
           409: "Conflict", 429: "Too Many Requests", 500: "Internal Server Error",
           502: "Bad Gateway", 503: "Service Unavailable"}

# Class ids: fixed uuids, so a test can name them.
U4090 = "a0000000-0000-4000-8000-000000004090"
U4090_LAPTOP = "a0000000-0000-4000-8000-00000004090a"
U4080S = "a0000000-0000-4000-8000-000000004080"
U3090 = "a0000000-0000-4000-8000-000000003090"
U5090 = "a0000000-0000-4000-8000-000000005090"
UAMD = "a0000000-0000-4000-8000-0000000a7900"
USD = "a0000000-0000-4000-8000-0000000005d0"
UMULTI = "a0000000-0000-4000-8000-000000001070"


def gpu_class(uuid: str, name: str, prices: dict[str, str], *, gpu_count: int = 1,
              min_ram: int = 1024, max_ram: int = 61440, min_vcpu: int = 1, max_vcpu: int = 16,
              max_storage: int = 250 * 1024**3, high_demand: bool = False) -> dict[str, Any]:
    """One GpuClass row as ``list_gpu_classes`` serves it (prices are strings)."""
    return {
        "id": uuid, "name": name, "gpu_class_type": "community", "gpu_count": gpu_count,
        "is_high_demand": high_demand,
        "prices": [{"priority": p, "price": v} for p, v in prices.items()],
        "min_ram": min_ram, "max_ram": max_ram, "min_vcpu": min_vcpu, "max_vcpu": max_vcpu,
        "min_storage": 1024**3, "max_storage": max_storage,
    }


def real_classes() -> list[dict[str, Any]]:
    """A slice of the price list (salad.com/pricing, read 2026-12-20), in the plan's class-name
    spelling: the cards the fleet can use, a laptop part, and the rows it must never offer."""
    return [
        gpu_class(U4090, "RTX 4090 (24 GB)",
                  {"high": "0.440", "medium": "0.347", "low": "0.253", "batch": "0.160"}),
        gpu_class(U4090_LAPTOP, "RTX 4090 Laptop (16 GB)",
                  {"high": "0.235", "medium": "0.190", "low": "0.145", "batch": "0.100"}),
        gpu_class(U4080S, "RTX 4080 SUPER (16 GB)",
                  {"high": "0.270", "medium": "0.217", "low": "0.163", "batch": "0.110"}),
        gpu_class(U3090, "RTX 3090 (24 GB)",
                  {"high": "0.200", "medium": "0.163", "low": "0.127", "batch": "0.090"}),
        gpu_class(U5090, "RTX 5090 (32 GB)",
                  {"high": "0.600", "medium": "0.483", "low": "0.367", "batch": "0.250"}),
        gpu_class(UAMD, "AMD RX 7900 XTX (24GB)",
                  {"high": "0.300", "medium": "0.250", "low": "0.200", "batch": "0.150"}),
        gpu_class(USD, "Stable Diffusion Compatible",
                  {"high": "0.150", "medium": "0.120", "low": "0.090", "batch": "0.050"}),
        gpu_class(UMULTI, "GTX 1070, 1080, 1080Ti (8 GB)",
                  {"high": "0.080", "medium": "0.060", "low": "0.040", "batch": "0.015"}),
    ]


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


def problem(status: int, detail: str, type_: str | None = None) -> FakeResponse:
    """An RFC 9457 problem+json error reply; ``type_`` names the cause, as Salad's do."""
    body: dict[str, Any] = {"detail": detail, "status": status,
                            "title": _TITLES.get(status, "Error")}
    if type_ is not None:
        body["type"] = type_
    return FakeResponse(status, body)


class CreateThenRaise:
    """A scripted create: the group is made, then the reply is lost to ``exc``."""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc


class FakeSalad:
    """The organization. ``script[route]`` is a queue the next calls to that route consume, one
    item each: an ``int`` (that status, a problem body from ``details``/``types`` or a
    default), a :class:`FakeResponse`, an exception (raised: no answer, nothing happened), or a
    :class:`CreateThenRaise` (the create happens, then the reply is lost). Routes: ``classes``,
    ``availability``, ``quotas``, ``list``, ``create``, ``get``, ``instances``, ``stop``,
    ``start``, ``delete``."""

    def __init__(self, *, org: str = ORG, project: str = PROJECT,
                 classes: list[dict[str, Any]] | None = None,
                 available: dict[str, dict[str, int]] | None = None,
                 quota: int = 10, world: Any = None,
                 clock: Callable[[], float] | None = None) -> None:
        self.org, self.project = org, project
        self.classes = classes if classes is not None else real_classes()
        #: class uuid -> {priority: available count}; a class not here has 5 at every priority.
        self.available = available if available is not None else {}
        #: priorities whose ``available_gpu_<p>`` the availability reply leaves out
        self.unknown_priorities: set[str] = set()
        self.quota = quota
        self.quota_used_elsewhere = 0
        self.world = world
        self.clock = clock
        self.groups: dict[str, dict[str, Any]] = {}  # name -> ContainerGroup, oldest first
        self.instances: dict[str, list[dict[str, Any]]] = {}
        self.used_names: set[str] = set()  # never reusable, even after a delete
        self.never_allocate: set[str] = set()  # class uuids whose instances never allocate
        self.credits = True
        self.script: dict[str, list[Any]] = {}
        self.details: dict[int, str] = {}
        self.types: dict[int, str] = {}
        self.calls: list[dict[str, Any]] = []
        self.call_times: list[float] = []
        self.next_n = 0
        self.workers: dict[str, Any] = {}  # group name -> SimWorker (with a world)

    # -- the session interface ----------------------------------------------------------------
    def request(self, method: str, url: str, *, params: dict[str, Any] | None = None,
                json: Any = None, headers: dict[str, str] | None = None,
                timeout: Any = None, **kw: Any) -> FakeResponse:
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.netloc == "api.salad.com", url
        path = parts.path
        assert path.startswith("/api/public/"), url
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
            return problem(item, self.details.get(item, _TITLES.get(item, "error")),
                           self.types.get(item))
        if not call["headers"].get("Salad-Api-Key"):
            return problem(401, "missing api key")
        reply = self._serve(route, path, call)
        if isinstance(item, CreateThenRaise):
            raise item.exc
        return reply

    # -- helpers for tests --------------------------------------------------------------------
    def add_group(self, name: str, *, uuid: str = U4090, priority: str = "batch",
                  status: str = "running", instance_state: str | None = "running",
                  command: list[str] | None = None, **extra: Any) -> dict[str, Any]:
        """A group already in the project (made by someone, some run)."""
        self.next_n += 1
        row = self._group_row(name, uuid=uuid, priority=priority, image="img",
                              command=command or ["bash", "-c", "echo boot"],
                              env={}, storage=50 * 1024**3)
        row["current_state"]["status"] = status
        row.update(extra)
        self.groups[name] = row
        self.used_names.add(name)
        self.instances[name] = ([] if instance_state is None
                                else [self._instance_row(self.next_n, instance_state)])
        self._count(name)
        return row

    def set_state(self, name: str, *, status: str | None = None,
                  instance_state: str | None = None, instances: int | None = None) -> None:
        if status is not None:
            self.groups[name]["current_state"]["status"] = status
        if instances == 0:
            self.instances[name] = []
        if instance_state is not None:
            if not self.instances[name]:
                self.next_n += 1
                self.instances[name] = [self._instance_row(self.next_n, instance_state)]
            for i in self.instances[name]:
                i["state"] = instance_state
        self._count(name)

    def calls_to(self, route: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if self._route(c["method"], c["path"]) == route]

    def listed(self) -> list[str]:
        return list(self.groups)

    def replicas_used(self) -> int:
        return self.quota_used_elsewhere + sum(
            int(g["replicas"]) for g in self.groups.values()
            if g["current_state"]["status"] not in ("stopped",))

    # -- the routes ---------------------------------------------------------------------------
    def _route(self, method: str, path: str) -> str:
        rest = path.removeprefix("/api/public")
        if not rest.startswith("/organizations/"):
            return "other"
        if re.fullmatch(r"/organizations/[^/]+/gpu-classes", rest) and method == "GET":
            return "classes"
        if re.fullmatch(r"/organizations/[^/]+/quotas", rest) and method == "GET":
            return "quotas"
        if (re.fullmatch(r"/organizations/[^/]+/availability/sce-gpu-availability", rest)
                and method == "POST"):
            return "availability"
        m = re.fullmatch(r"/organizations/[^/]+/projects/[^/]+/containers(/[^/]+)?(/[^/]+)?",
                         rest)
        if m is None:
            return "other"
        name, tail = m.group(1), m.group(2)
        if name is None:
            return {"GET": "list", "POST": "create"}.get(method, "other")
        if tail is None:
            return {"GET": "get", "DELETE": "delete"}.get(method, "other")
        if tail == "/instances" and method == "GET":
            return "instances"
        if tail in ("/stop", "/start") and method == "POST":
            return tail[1:]
        return "other"

    def _scope(self, path: str) -> FakeResponse | None:
        """404 for another organization or project than this one's."""
        bits = path.removeprefix("/api/public/organizations/").split("/")
        if bits[0] != self.org:
            return problem(404, "organization not found")
        if len(bits) > 2 and bits[1] == "projects" and bits[2] != self.project:
            return problem(404, "project not found")
        return None

    def _serve(self, route: str, path: str, call: dict[str, Any]) -> FakeResponse:
        for name, w in list(self.workers.items()):  # a worker that ended left its group
            if not getattr(w, "alive", True):
                self.workers.pop(name)
                self.worker_ended(name)
        miss = self._scope(path)
        if miss is not None:
            return miss
        if route == "classes":
            return FakeResponse(200, {"items": [json_copy(c) for c in self.classes]})
        if route == "quotas":
            return FakeResponse(200, {"container_groups_quotas": {
                "container_replicas_quota": self.quota,
                "container_replicas_used": self.replicas_used(),
                "max_container_group_reallocations_per_minute": 10,
                "max_container_group_recreates_per_minute": 10,
                "max_container_group_restarts_per_minute": 10,
            }})
        if route == "availability":
            return self._availability(call["json"])
        if route == "list":
            return FakeResponse(200, {"items": [json_copy(g) for g in self.groups.values()]})
        if route == "create":
            return self._create(call["json"])
        name = path.rstrip("/").split("/containers/", 1)[1].split("/", 1)[0]
        if name not in self.groups:
            return problem(404, "The container group could not be found.")
        if route == "get":
            return FakeResponse(200, json_copy(self.groups[name]))
        if route == "instances":
            return FakeResponse(200, {"instances": [dict(i) for i in self.instances[name]]})
        if route == "stop":
            self.groups[name]["current_state"]["status"] = "stopped"
            self.instances[name] = []
            self._kill(name)
            self._count(name)
            return FakeResponse(202)
        if route == "start":
            self.groups[name]["current_state"]["status"] = "running"
            return FakeResponse(202)
        if route == "delete":
            del self.groups[name]
            self.instances.pop(name, None)
            self._kill(name)
            return FakeResponse(202)
        return problem(404, "not found")

    def _availability(self, body: Any) -> FakeResponse:
        if not isinstance(body, dict) or not isinstance(body.get("gpu_classes"), list) \
                or not body["gpu_classes"]:
            return problem(400, "gpu_classes must name at least one class")
        known = {c["id"] for c in self.classes}
        if any(u not in known for u in body["gpu_classes"]):
            return problem(400, "unknown gpu class")
        out: dict[str, int] = {}
        for p in PRIORITIES:
            if p not in self.unknown_priorities:  # absent: "unknown, not zero" (the docs)
                out[f"available_gpu_{p}"] = sum(
                    self.available.get(u, _DEFAULT_AVAILABLE).get(p, 0)
                    for u in body["gpu_classes"])
        out["on_call_gpu"] = 0
        return FakeResponse(200, out)

    def _create(self, body: Any) -> FakeResponse:
        if not isinstance(body, dict):
            return problem(400, "body must be an object")
        extra = set(body) - CREATE_FIELDS
        if extra:
            return problem(400, f"unknown fields {sorted(extra)}")
        for f in ("name", "container", "replicas", "restart_policy", "autostart_policy"):
            if f not in body:
                return problem(400, f"{f} is required")
        name, c = body["name"], body["container"]
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            return problem(400, f"invalid name {name!r}")
        if not isinstance(c, dict) or set(c) - CONTAINER_FIELDS:
            return problem(400, "invalid container")
        res = c.get("resources")
        if not isinstance(res, dict) or set(res) - RESOURCE_FIELDS or "image" not in c \
                or "cpu" not in res or "memory" not in res:
            return problem(400, "invalid container resources")
        if body["restart_policy"] not in ("always", "on_failure", "never"):
            return problem(400, "invalid restart_policy")
        if c.get("priority") not in (None, *PRIORITIES):
            return problem(400, "invalid priority")
        cmd = c.get("command") or []
        if len(cmd) > 100 or any(not isinstance(e, str) or not 1 <= len(e) <= 1000
                                 for e in cmd):
            return problem(400, "command: at most 100 items, each 1-1000 characters")
        for v in (c.get("environment_variables") or {}).values():
            if not isinstance(v, str) or not 1 <= len(v) <= 1000:
                return problem(400, "environment variable values are 1-1000 characters")
        if any(_FILTERED.search(e) for e in cmd):
            return problem(400, "the command was rejected by a security filter",
                           "container_group_update_exception")
        if name in self.used_names:
            return problem(400, "the name is already used in this project", "name_conflict")
        if not self.credits:
            return problem(400, "no credits available", "no_credits_available")
        classes = {cl["id"]: cl for cl in self.classes}
        uuids = res.get("gpu_classes") or []
        if any(u not in classes for u in uuids):
            return problem(400, "a GPU class is no longer available",
                           "gpu_class_no_longer_available")
        storage = res.get("storage_amount", 1024**3)
        if storage % 1024**3 or not 1 <= storage // 1024**3 <= 250:
            return problem(400, "disk space must be a whole number of GB from 1 to 250",
                           "invalid_storage_option")
        for u in uuids:
            if not classes[u]["min_ram"] <= res["memory"] <= classes[u]["max_ram"]:
                return problem(400, f"class {classes[u]['name']} needs more RAM",
                               "invalid_ram_option")
        if self.replicas_used() + int(body["replicas"]) > self.quota:
            return problem(400, "replica quota exceeded", "created_replicas_quota_exceeded")
        self.next_n += 1
        uuid = uuids[0] if uuids else ""
        row = self._group_row(name, uuid=uuid, priority=c.get("priority") or "high",
                              image=c["image"], command=cmd,
                              env=c.get("environment_variables") or {}, storage=storage)
        row["restart_policy"] = body["restart_policy"]
        row["autostart_policy"] = body["autostart_policy"]
        row["replicas"] = body["replicas"]
        self.groups[name] = row
        self.used_names.add(name)
        state = "allocating" if uuid in self.never_allocate else "running"
        self.instances[name] = ([self._instance_row(self.next_n, state)]
                                if body["autostart_policy"] and body["replicas"] else [])
        if not body["autostart_policy"]:
            row["current_state"]["status"] = "stopped"
        self._count(name)
        if self.world is not None and state == "running":
            self._start_worker(name, cmd, classes.get(uuid, {}).get("name", ""))
        return FakeResponse(201, json_copy(row))

    def _start_worker(self, name: str, cmd: list[str], class_name: str) -> None:
        from test_fleet_loop import SimWorker

        assert cmd[:2] == ["bash", "-c"], cmd
        m = re.match(r"u=('(?:[^']|'\\'')*'|[^;\s]+);", cmd[2])
        assert m is not None, "the command fetches no URL"
        url = shlex.split(m.group(1))[0]
        script = self.world.s3.fetch_url(url).decode()
        w = SimWorker(self.world, f"salad:{name}", script)  # type: ignore[arg-type]
        w.gpu = re.sub(r"\s*\(.*\)$", "", class_name)
        self.workers[name] = w
        self.world.workers[f"salad:{name}"] = w

    def _kill(self, name: str) -> None:
        w = self.workers.pop(name, None)
        if w is not None:
            w.alive = False

    def worker_ended(self, name: str) -> None:
        """A simulated worker exited: with ``restart_policy: never`` (provisional) the group is
        left ``stopped`` with no instance."""
        if name in self.groups:
            self.groups[name]["current_state"]["status"] = "stopped"
            self.instances[name] = []
            self._count(name)

    def _count(self, name: str) -> None:
        counts = {"allocating_count": 0, "creating_count": 0, "running_count": 0,
                  "stopping_count": 0}
        for i in self.instances.get(name, []):
            key = f"{i['state']}_count"
            if key in counts:
                counts[key] += 1
        self.groups[name]["current_state"]["instance_status_counts"] = counts

    def _group_row(self, name: str, *, uuid: str, priority: str, image: str,
                   command: list[str], env: dict[str, str], storage: int) -> dict[str, Any]:
        return {
            "id": f"0000{self.next_n:04d}-0000-4000-8000-{self.next_n:012d}",
            "name": name, "display_name": name, "organization_name": self.org,
            "project_name": self.project,
            "container": {
                "image": image, "command": list(command), "environment_variables": dict(env),
                "resources": {"cpu": 2, "memory": 4096, "gpu_classes": [uuid] if uuid else [],
                              "storage_amount": storage, "shm_size": 64},
                "size": 123456789, "hash": "sha256:" + "0" * 64,
                # Where create puts it; whether a listed group carries it here or beside
                # ``container`` is not live-verified (G1), so the adapter reads both.
                "priority": priority,
            },
            "replicas": 1, "restart_policy": "never",
            "autostart_policy": True, "country_codes": [], "pending_change": False,
            "create_time": "2026-12-20T13:00:00Z", "update_time": "2026-12-20T13:00:00Z",
            "version": 1, "scheduled-scaling-enabled": False, "scaling-actions": [],
            "current_state": {
                "status": "running", "description": None,
                "start_time": "2026-12-20T13:00:00Z", "finish_time": "2026-12-20T13:00:00Z",
                "instance_status_counts": {},
            },
        }

    @staticmethod
    def _instance_row(n: int, state: str) -> dict[str, Any]:
        return {
            "id": f"1111{n:04d}-0000-4000-8000-{n:012d}",
            "machine_id": f"2222{n:04d}-0000-4000-8000-{n:012d}",
            "state": state, "ready": state == "running", "started": state == "running",
            "update_time": "2026-12-20T13:01:00Z", "version": 1, "deletion_cost": 0,
            "ssh_ip": "192.0.2.10", "ssh_port": 22,
        }


def json_copy(x: Any) -> Any:
    return json.loads(json.dumps(x))


# ----------------------------------------------------------------- the fleet watcher, for the gate


def heartbeat(at: datetime, *, bucket: str = "bkt", org: str | None = ORG,
              project: str | None = PROJECT,
              providers: tuple[str, ...] = ("vast", "runpod", "salad")) -> dict[str, Any]:
    """A fleet watcher's heartbeat as ``lab.fleet.watch`` writes it (``coverage_for`` plus
    ``at`` and ``lab_version``), dated ``at``."""
    return {"watcher_id": "lab-fleet-watcher-test", "bucket": bucket,
            "providers": list(providers), "salad_org": org, "salad_project": project,
            "at": at.isoformat().replace("+00:00", "Z"), "lab_version": "0.15.1"}


def install_watcher(world: Any, make: Callable[[datetime], bytes | None]) -> list[float]:
    """A fleet watcher in the simulated ``world``: every read of its heartbeat
    (``fleet/_watcher/heartbeat.json``) finds what ``make`` returns for the world's wall time
    then -- ``None``: no heartbeat at all. Returns the world times (``world.t``) of those reads,
    to count them."""
    from lab.fleet.coord import WATCHER_HEARTBEAT_KEY

    reads: list[float] = []
    get = world.s3.get_object

    def get_object(Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803 — boto's names
        if Key == WATCHER_HEARTBEAT_KEY:
            reads.append(world.t)
            body = make(datetime.fromtimestamp(world.true_wall(), timezone.utc))
            if body is None:
                world.s3.blobs.pop(Key, None)
            else:
                world.s3.blobs[Key] = body
        return get(Bucket=Bucket, Key=Key)  # type: ignore[no-any-return]

    world.s3.get_object = get_object
    return reads


def keep_watcher_alive(world: Any, **kw: Any) -> list[float]:
    """A fleet watcher that is always alive and covers this run's bucket and Salad scope
    (:func:`heartbeat`'s defaults, overridable by ``kw``): each read finds a heartbeat written
    just then."""
    return install_watcher(world, lambda now: json.dumps(heartbeat(now, **kw)).encode())
