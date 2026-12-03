"""`lab doctor --cloud openshift` and the submit-time preflight (Task 10).

Nothing reaches a cluster: every kubernetes call sits behind a helper in ``lab.openshift.client``
and the tests replace those helpers (``tests/conftest.py`` refuses the real clients anyway).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from core_fixtures import make_repo
from fastmcp import Client
from typer.testing import CliRunner

import lab
from lab.backends.openshift import OpenShiftBackend
from lab.cli import app
from lab.core import Lab, LabError, resolve_backend_profile
from lab.doctor import (
    _NEVER_CACHE,
    _SHAPE_DEPENDENT,
    QUICK_CHECKS,
    run_checks,
    validate_doctor_cloud,
)
from lab.mcp_server import build_server
from lab.models import JobSpec, OpenShiftRequest, ResourceRequest
from lab.openshift import checks
from lab.openshift import client as ocp
from lab.openshift.client import ControllerUnavailable, OcpAuthError
from lab.openshift.schedule import Schedule, WindowRange, schedule_to_configmap

runner = CliRunner()
NS = "lab-ns"
CONN = ocp.Conn(api=object(), namespace=NS, context="ctx-1", host="https://api.cluster:6443")
GIB = 2**30


class FakeController:
    def __init__(self) -> None:
        self.health: dict[str, Any] | BaseException = {"ok": True, "lab_version": lab.__version__}
        self.store: dict[str, Any] | BaseException = {"free_bytes": 50 * GIB,
                                                      "total_bytes": 100 * GIB}
        # The egress probe's reply: a dict, an error, or a function of the hosts asked (E1).
        self.probe: Any = {"index": True, "detail": "pypi: HTTP 200"}
        self.asked: list[list[str]] = []  # the hosts each egress probe was asked about

    @staticmethod
    def _give(v: Any) -> Any:
        if isinstance(v, BaseException):
            raise v
        return v

    def healthz(self) -> dict[str, Any]:
        return self._give(self.health)  # type: ignore[no-any-return]

    def storage(self) -> dict[str, Any]:
        return self._give(self.store)  # type: ignore[no-any-return]

    def egress(self, hosts: Any = ()) -> dict[str, Any]:
        self.asked.append(list(hosts))
        if callable(self.probe):
            return self.probe(list(hosts))  # type: ignore[no-any-return]
        return self._give(self.probe)  # type: ignore[no-any-return]


class World:
    """What the stubbed helpers answer; tests tweak the attributes."""

    def __init__(self) -> None:
        sched = Schedule(tz="UTC", ranges=[WindowRange(start="20:00", end="06:00")],
                         gpu_caps={"H100": 4})
        self.configmap: dict[str, str] | None | BaseException = schedule_to_configmap(sched)
        self.review: str | BaseException = "alice"
        self.allowed: set[tuple[str, str, str]] | None = None  # None = everything
        self.reviews: list[tuple[str, str, str]] = []
        self.nodes: list[tuple[str, int]] | BaseException = [("NVIDIA-H100-80GB-HBM3", 8)]
        self.quotas: list[dict[str, Any]] | BaseException = []
        self.pvcs: dict[str, tuple[str, list[str]]] = {}
        self.secrets: dict[str, bool | BaseException] = {}  # name -> exists, or the error
        self.controller = FakeController()
        self.reads: list[str] = []
        # /healthz of any Running controller pod, Ready or not (ocp.controller_health)
        self.health_any: tuple[int, dict[str, Any] | None] | BaseException = ControllerUnavailable(
            "no running lab-controller pod")


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    w = World()

    def give(v: Any) -> Any:
        if isinstance(v, BaseException):
            raise v
        return v

    def access_review(conn: Any, verb: str, resource: str, *, group: str = "",
                      subresource: str = "") -> bool:
        key = (verb, resource, subresource)
        w.reviews.append(key)
        return w.allowed is None or key in w.allowed

    def read_configmap(conn: Any, name: str) -> Any:
        w.reads.append(name)
        return give(w.configmap)

    def pvc_phase(conn: Any, name: str) -> Any:
        return w.pvcs.get(name)

    monkeypatch.setattr(ocp, "connect", lambda: CONN)
    monkeypatch.setattr(ocp, "self_subject_review", lambda conn: give(w.review))
    monkeypatch.setattr(ocp, "access_review", access_review)
    monkeypatch.setattr(ocp, "read_configmap", read_configmap)
    monkeypatch.setattr(ocp, "gpu_nodes", lambda conn: give(w.nodes))
    monkeypatch.setattr(ocp, "namespace_quotas", lambda conn: give(w.quotas))
    monkeypatch.setattr(ocp, "pvc_phase", pvc_phase)
    monkeypatch.setattr(ocp, "secret_exists",
                        lambda conn, name: give(w.secrets.get(name, False)))
    monkeypatch.setattr(ocp, "controller_for", lambda conn: w.controller)
    monkeypatch.setattr(ocp, "controller_health", lambda conn: give(w.health_any))
    monkeypatch.delenv("LAB_OCP_TRANSPORT", raising=False)
    return w


def _res(accel: str | None = None, **kw: Any) -> ResourceRequest:
    return ResourceRequest(accelerators=accel, cloud="openshift", **kw)


def _run(name: str, res: ResourceRequest, ctx: dict[str, Any] | None = None):
    fn = dict(checks.OPENSHIFT_CHECKS)[name]
    return fn(res, {} if ctx is None else ctx)


# ------------------------------------------------------------------ login


def test_auth_error_is_fail_with_oc_login_fix(world: World) -> None:
    world.review = OcpAuthError("HTTP 401")
    r = _run("ocp_login", _res())
    assert r.status == "fail" and "oc login" in (r.fix or "")


def test_login_detail_names_context_and_host_never_a_token(world: World) -> None:
    r = _run("ocp_login", _res())
    assert r.status == "ok"
    assert "ctx-1" in r.detail and "api.cluster:6443" in r.detail and "alice" in r.detail


def test_login_publishes_the_project_that_keys_later_cache_entries(world: World) -> None:
    ctx: dict[str, Any] = {}
    _run("ocp_login", _res(), ctx)
    assert ctx["project"] == f"ctx-1/{NS}"


# ------------------------------------------------------------------ rights


def test_rights_portforward_default_needs_portforward_not_proxy(world: World) -> None:
    r = _run("ocp_rights", _res())
    assert r.status == "ok"
    assert ("create", "pods", "portforward") in world.reviews
    assert not any(k[1] == "services" for k in world.reviews)
    assert {("get", "secrets", ""), ("patch", "configmaps", ""), ("delete", "jobs", ""),
            ("list", "pods", "")} <= set(world.reviews)


def test_rights_proxy_transport_needs_services_proxy(world: World,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAB_OCP_TRANSPORT", "proxy")
    r = _run("ocp_rights", _res())
    assert r.status == "ok"
    assert ("get", "services", "proxy") in world.reviews
    assert ("create", "services", "proxy") in world.reviews
    assert ("create", "pods", "portforward") not in world.reviews


def test_rights_cover_the_job_listing_and_the_cancel_lists_create(world: World) -> None:
    """M5: `lab cancel` lists the job's segment Jobs and creates `lab-cancel` when it is missing;
    `lab reconcile` lists every lab Job. A login without those failed only at the worst time."""
    world.allowed = {("get", "secrets", ""), ("patch", "configmaps", ""), ("delete", "jobs", ""),
                     ("list", "pods", ""), ("create", "pods", "portforward")}
    r = _run("ocp_rights", _res())
    assert r.status == "fail"
    assert "list jobs" in r.detail and "create configmaps" in r.detail
    assert ("list", "jobs", "") in world.reviews and ("create", "configmaps", "") in world.reviews


def test_rights_denied_names_verb_and_resource(world: World) -> None:
    world.allowed = {("get", "secrets", "")}
    r = _run("ocp_rights", _res())
    assert r.status == "fail"
    assert "patch configmaps" in r.detail and "create pods/portforward" in r.detail


# ------------------------------------------------------------------ controller


def test_controller_unreachable_is_skip_not_fail(world: World) -> None:
    world.controller.health = ControllerUnavailable("no pod")
    r = _run("ocp_controller", _res())
    assert r.status == "skip" and "lab openshift setup" in r.detail


STALE_BODY = {"ok": False, "reason": "tick stale", "last_tick_at": "2026-12-02T10:00:00+00:00",
              "error": "tick stale: no tick completed since 2026-12-02T10:00:00+00:00"}


def test_a_controller_whose_tick_is_stale_is_a_warning_not_a_skip(world: World) -> None:
    """Task 18 #3: past ten ticks /healthz is 503 and the pod NotReady, so the client cannot
    reach it -- which read as "did not answer ... fix: lab openshift setup", milder than the
    3-tick warning and pointing at the wrong fix. The worst stall is now the clearest warning."""
    world.controller.health = ControllerUnavailable("the lab controller is unavailable (HTTP 503)")
    world.controller.health.reply = STALE_BODY  # type: ignore[union-attr]
    r = _run("ocp_controller", _res())
    assert r.status == "warn"
    assert r.detail.startswith("the controller is up but has not completed a tick since "
                               "2026-12-02T10:00:00+00:00")
    assert "setup" not in (r.fix or "") and "oc logs" in (r.fix or "")

    world.controller.health = ControllerUnavailable("no running lab-controller pod in ns")
    world.health_any = (503, STALE_BODY)  # NotReady: reached by the doctor's own health read
    r = _run("ocp_controller", _res())
    assert r.status == "warn" and "2026-12-02T10:00:00+00:00" in r.detail

    world.health_any = (503, {"ok": False, "reason": "tick stale", "last_tick_at": None})
    assert "since it started" in _run("ocp_controller", _res()).detail

    world.health_any = ControllerUnavailable("no running lab-controller pod")  # really down
    r = _run("ocp_controller", _res())
    assert r.status == "skip" and "lab openshift setup" in r.detail


def test_controller_version_skew_warns(world: World) -> None:
    world.controller.health = {"ok": True, "lab_version": "0.0.1"}
    assert _run("ocp_controller", _res()).status == "warn"


def test_controller_warns_when_its_ca_bundle_configmap_is_gone(world: World) -> None:
    """m-5: the CA volume is optional, so a ConfigMap deleted after setup no longer hangs pods
    -- their TLS fails instead. The controller reports it; the doctor names it."""
    world.controller.health = {"ok": True, "lab_version": lab.__version__,
                               "ca_bundle_missing": "trusted-ca"}
    r = _run("ocp_controller", _res())
    assert r.status == "warn"
    assert "LAB_OCP_CA_BUNDLE_CONFIGMAP trusted-ca is missing" in r.detail
    assert "inject-trusted-cabundle=true" in (r.fix or "")


def test_controller_ok_when_versions_match(world: World) -> None:
    assert _run("ocp_controller", _res()).status == "ok"


def test_controller_warns_when_its_last_tick_is_older_than_three_ticks(world: World) -> None:
    """I2: a controller can answer /healthz while its tick loop has stalled (nothing starts or
    stops); /healthz turns 503 only after ten ticks. The doctor says so after three."""
    from datetime import UTC, datetime, timedelta

    from lab.doctor import _NEVER_CACHE, _TTL_S

    now = datetime.now(UTC)
    world.controller.health = {"ok": True, "lab_version": lab.__version__,
                               "last_tick_at": (now - timedelta(seconds=20)).isoformat()}
    assert _run("ocp_controller", _res()).status == "ok"
    world.controller.health["last_tick_at"] = (now - timedelta(seconds=200)).isoformat()
    r = _run("ocp_controller", _res())
    assert r.status == "warn" and "last tick" in r.detail and "oc logs" in (r.fix or "")
    world.controller.health["last_tick_at"] = None  # starting: no tick yet, healthz still 200
    assert _run("ocp_controller", _res()).status == "ok"
    # A verdict about the tick loop must not be served from an hour-old cache.
    assert "ocp_controller" in _NEVER_CACHE or _TTL_S["ocp_controller"] <= 60


PROXY_TICK_ERROR = ("schedule unreadable: nothing started or stopped this tick: no answer: "
                    "('Unable to connect to proxy', OSError('Tunnel connection failed: 403 "
                    "Forbidden'))")


def test_controller_whose_ticks_keep_failing_warns_with_the_error_and_a_hint(
        world: World) -> None:
    """F16 (live): every tick failed to read the schedule through a refusing proxy and still
    completed, so last_tick_at stayed fresh and ocp_controller said ok. Three failed ticks in a
    row warn, naming the error -- and the egress proxy when the error mentions one."""
    from datetime import UTC, datetime

    fresh = datetime.now(UTC).isoformat()
    world.controller.health = {"ok": True, "lab_version": lab.__version__, "last_tick_at": fresh,
                               "consecutive_failed_ticks": 2, "last_tick_error": PROXY_TICK_ERROR}
    assert _run("ocp_controller", _res()).status == "ok"  # two could be a blip

    world.controller.health["consecutive_failed_ticks"] = 3
    r = _run("ocp_controller", _res())
    assert r.status == "warn"
    assert "last 3 ticks failed" in r.detail and PROXY_TICK_ERROR in r.detail
    assert r.fix == ("the controller's API calls are going through the egress proxy — see "
                     "LAB_OCP_HTTPS_PROXY / NO_PROXY in the guide")

    world.controller.health.update(consecutive_failed_ticks=7,
                                   last_tick_error="lab jobs unlistable: HTTP 500: etcd timeout")
    r = _run("ocp_controller", _res())
    assert r.status == "warn" and "etcd timeout" in r.detail
    assert r.fix == "check the controller's logs: kubectl logs deploy/lab-controller"

    # Failing ticks outrank a version skew (both warn; the one that stops every job is named).
    world.controller.health["lab_version"] = "0.0.1"
    assert "ticks failed" in _run("ocp_controller", _res()).detail
    # A stalled tick loop is said as before: the counts are then as old as its last tick.
    world.controller.health["last_tick_at"] = "2026-12-02T10:00:00+00:00"
    assert "last tick was" in _run("ocp_controller", _res()).detail
    world.controller.health["last_tick_at"] = fresh

    # A clean last tick, or a controller older than the fields: no such warning.
    world.controller.health = {"ok": True, "lab_version": lab.__version__, "last_tick_at": fresh,
                               "consecutive_failed_ticks": 0, "last_tick_error": None}
    assert _run("ocp_controller", _res()).status == "ok"
    world.controller.health = {"ok": True, "lab_version": lab.__version__, "last_tick_at": fresh}
    assert _run("ocp_controller", _res()).status == "ok"


@pytest.mark.parametrize(("error", "hint"), [
    (PROXY_TICK_ERROR, ocp.PROXY_TICK_HINT),
    ("lab jobs unlistable: no answer: ProxyError('Cannot connect to proxy.')", ocp.PROXY_TICK_HINT),
    ("cancel list unreadable: no answer: OSError('Tunnel connection failed: 407 Proxy "
     "Authentication Required')", ocp.PROXY_TICK_HINT),
    ("schedule unreadable: nothing started or stopped this tick: ValueError: bad window item "
     "'25:99-nonsense'", ocp.SCHEDULE_TICK_HINT),
    ("schedule unreadable: nothing started or stopped this tick: HTTP 403: configmaps "
     '"lab-schedule" is forbidden', ocp.SCHEDULE_TICK_HINT),
    # The word alone is not a proxy failure: a service-proxy error, a message naming one.
    ("lab jobs unlistable: HTTP 503: the service proxy has no endpoints", ocp.LOGS_TICK_HINT),
    ("cancel list unreadable: HTTP 500: etcd timeout (proxy=None)", ocp.LOGS_TICK_HINT),
    ("lab jobs unlistable: HTTP 500: etcd timeout", ocp.LOGS_TICK_HINT),
], ids=["proxy-refused", "ProxyError", "tunnel", "schedule-unparseable", "schedule-forbidden",
        "service-proxy", "mentions-proxy", "other"])
def test_tick_failure_hint_keys_on_a_proxy_connection_and_on_the_schedule(error: str,
                                                                          hint: str) -> None:
    """Task 25 review: the hint keyed on the bare word "proxy" (so a service-proxy error pointed
    at the egress proxy), and a schedule that cannot be read or parsed -- a config error, fixed
    with `window set` -- got the generic "check the logs"."""
    assert ocp.tick_failure_hint(error) == hint


def test_failing_ticks_re_masks_the_controllers_error() -> None:
    """FR-J1 regardless of the sender: an older or foreign controller's error is masked and cut
    here, before doctor, the status line or a manifest repeats it."""
    secret = "hunter2" + "Qz8" * 12
    raw = (f"schedule unreadable: no answer: https://lab:{secret}@proxy.example:3128 refused "
           + "x" * 500)
    n, text = ocp.failing_ticks(4, raw)  # type: ignore[misc]
    assert n == 4 and secret not in text and len(text) <= ocp.TICK_ERROR_SHOWN_MAX
    assert text.startswith("schedule unreadable: no answer: ")
    assert ocp.failing_ticks(4, PROXY_TICK_ERROR) == (4, PROXY_TICK_ERROR)  # nothing to mask
    assert ocp.failing_ticks(4, "  ") == (4, "the controller did not say why")
    assert ocp.failing_ticks(2, raw) is None


# ------------------------------------------------------------------ schedule


def test_schedule_check_fails_when_request_exceeds_cap(world: World) -> None:
    r = _run("ocp_schedule", _res("H100:8"))
    assert r.status == "fail"
    assert "H100 cap is 4" in r.detail and "asks for 8" in r.detail
    assert "--gpus H100=" in (r.fix or "")


def test_schedule_check_fails_without_schedule(world: World) -> None:
    world.configmap = None
    r = _run("ocp_schedule", _res("H100:1"))
    assert r.status == "fail" and "no hours set" in r.detail
    assert "lab openshift window set" in (r.fix or "")


def test_schedule_ok_within_cap_and_cpu_only_needs_a_window_too(world: World) -> None:
    """M1: a CPU-only job is windowed like any other (it needs no cap); with no hours set it
    would wait forever, so it fails the same way -- the old message said it ran outside them."""
    assert _run("ocp_schedule", _res("H100:4")).status == "ok"
    r = _run("ocp_schedule", _res())
    assert r.status == "ok" and "outside" not in r.detail and "window" in r.detail
    world.configmap = None
    r = _run("ocp_schedule", _res())
    assert r.status == "fail"
    assert r.detail == "no hours set: a CPU-only job still waits for a window"
    assert "lab openshift window set" in (r.fix or "")
    assert world.reads == ["lab-schedule"] * 3


def test_schedule_warns_when_no_window_in_the_next_week_is_long_enough(world: World) -> None:
    """F8b: windows that exist but are all shorter than the minimum slice (grace + 10 min) start
    nothing, ever: the job would wait until --expires. A warning, not a refusal -- the operator
    may be about to change them."""
    sched = Schedule(tz="UTC", ranges=[WindowRange(start="20:00", end="20:05")],
                     gpu_caps={"H100": 4}, grace_s=600)
    world.configmap = schedule_to_configmap(sched)
    for res in (_res("H100:1"), _res()):
        r = _run("ocp_schedule", res)
        assert r.status == "warn" and "20 min" in r.detail and "7 days" in r.detail
        assert "lab openshift window set" in (r.fix or "")


def test_schedule_unreadable_configmap_is_skip(world: World) -> None:
    world.configmap = ControllerUnavailable("api down")
    assert _run("ocp_schedule", _res("H100:1")).status == "skip"


# ------------------------------------------------------------------ gpu


def test_gpu_check_skips_when_nodes_forbidden(world: World) -> None:
    world.nodes = OcpAuthError("forbidden")
    r = _run("ocp_gpu", _res("H100:1"))
    assert r.status == "skip" and "trusting the family table" in r.detail


def test_gpu_check_fails_when_count_exceeds_largest_node(world: World) -> None:
    r = _run("ocp_gpu", _res("H100:16"))
    assert r.status == "fail" and "8" in r.detail and "16" in r.detail


def test_gpu_check_fails_when_model_absent(world: World) -> None:
    r = _run("ocp_gpu", _res("L4:1"))
    assert r.status == "fail" and "L4" in r.detail


def test_gpu_check_skips_when_a_matching_node_reports_no_capacity(world: World) -> None:
    """I1: a GPU node whose device plugin is restarting reports capacity 0 for a while; that is
    no verdict on whether the job fits."""
    world.nodes = [("NVIDIA-H100-80GB-HBM3", 0)]
    r = _run("ocp_gpu", _res("H100:1"))
    assert r.status == "skip" and "capacity 0" in r.detail
    world.nodes = [("NVIDIA-H100-80GB-HBM3", 0), ("NVIDIA-H100-80GB-HBM3", 2)]
    assert _run("ocp_gpu", _res("H100:2")).status == "ok"
    assert _run("ocp_gpu", _res("H100:4")).status == "skip"  # the 0 one may be an 8 again


def test_gpu_check_follows_this_machines_pod_overrides(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """C10: a time-sliced cluster labels its H100s ``...-SHARED``. With ``gpuProductLabelValues``
    mapping H100 there, the controller asks for those labels -- and so does ``ocp_gpu`` (else it
    would fail every submit for want of the plain label); a raw ``nodeAffinity`` is not judged."""
    world.nodes = [("NVIDIA-H100-80GB-HBM3-SHARED", 8)]
    assert _run("ocp_gpu", _res("H100:2")).status == "fail"  # without the override
    monkeypatch.setenv("LAB_OCP_POD_OVERRIDES", json.dumps(
        {"gpuProductLabelValues": {"H100": ["NVIDIA-H100-80GB-HBM3-SHARED"]}}))
    r = _run("ocp_gpu", _res("H100:2"))
    assert r.status == "ok" and "8 GPUs" in r.detail
    world.nodes = [("NVIDIA-H100-80GB-HBM3", 8)]
    r = _run("ocp_gpu", _res("H100:2"))
    assert r.status == "fail" and "as LAB_OCP_POD_OVERRIDES maps it" in r.detail
    monkeypatch.setenv("LAB_OCP_POD_OVERRIDES", json.dumps({"nodeAffinity": {
        "requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": []}}}))
    assert _run("ocp_gpu", _res("H100:2")).status == "skip"


def test_gpu_check_ok_and_cpu_only(world: World) -> None:
    assert _run("ocp_gpu", _res("H100:8")).status == "ok"
    world.nodes = OcpAuthError("forbidden")
    assert _run("ocp_gpu", _res()).status == "ok"


# ------------------------------------------------------------------ mounts


def _mount_res(*mounts: str) -> ResourceRequest:
    return _res(openshift=OpenShiftRequest(mounts=list(mounts)))


def test_mount_check_fails_for_missing_pvc_and_warns_rwo(world: World) -> None:
    world.pvcs = {"data": ("Bound", ["ReadWriteOnce"]), "pend": ("Pending", ["ReadWriteMany"])}
    r = _run("ocp_mounts", _mount_res("ghost:/mnt/g"))
    assert r.status == "fail" and "ghost" in r.detail
    pend = _run("ocp_mounts", _mount_res("pend:/mnt/p"))
    assert pend.status == "warn" and "WaitForFirstConsumer" in pend.detail
    w = _run("ocp_mounts", _mount_res("data:/mnt/d"))
    assert w.status == "warn" and "ReadWriteOnce" in w.detail
    world.pvcs["data"] = ("Bound", ["ReadWriteMany"])
    assert _run("ocp_mounts", _mount_res("data:/mnt/d:ro")).status == "ok"
    assert _run("ocp_mounts", _res()).status == "ok"


# ------------------------------------------------------------------ storage, egress


def test_storage_warns_below_ten_percent_and_skips_when_unreachable(world: World) -> None:
    assert _run("ocp_storage", _res()).status == "ok"
    world.controller.store = {"free_bytes": 5 * GIB, "total_bytes": 100 * GIB}
    assert _run("ocp_storage", _res()).status == "warn"
    world.controller.store = ControllerUnavailable("down")
    assert _run("ocp_storage", _res()).status == "skip"


def test_egress_false_fails_with_index_url_fix(world: World) -> None:
    world.controller.probe = {"index": False, "detail": "pypi: URLError: refused",
                              "definitive": True, "kind": "refused", "attempts": 1}
    r = _run("ocp_egress", _res())
    assert r.status == "fail" and "LAB_OCP_INDEX_URL" in (r.fix or "")
    world.controller.probe = ControllerUnavailable("down")
    assert _run("ocp_egress", _res()).status == "skip"


# ------------------------------------------------------------------ E1: uv.lock's hosts

#: A uv.lock as uv writes it: PyPI-locked packages (registry + files.pythonhosted.org), a git
#: dependency, a direct-URL one on its own port, and sources that fetch nothing (a path, the
#: project itself).
SAMPLE_LOCK = """\
version = 1
revision = 3
requires-python = ">=3.12"

[[package]]
name = "anyio"
version = "4.9.0"
source = { registry = "https://pypi.org/simple" }
dependencies = [{ name = "idna" }]
sdist = { url = "https://files.pythonhosted.org/packages/95/7d/anyio-4.9.0.tar.gz", size = 1 }
wheels = [
    { url = "https://files.pythonhosted.org/packages/a1/anyio-4.9.0-py3-none-any.whl" },
]

[[package]]
name = "idna"
version = "3.10"
source = { registry = "https://pypi.org/simple" }
wheels = [
    { url = "https://files.pythonhosted.org/packages/76/idna-3.10-py3-none-any.whl", size = 2 },
]

[[package]]
name = "laboratory"
version = "0.14.0"
source = { git = "https://github.com/spicysauce1955-stack/laboratory?tag=v0.14.0#01234567" }

[[package]]
name = "localpkg"
version = "0.1.0"
source = { path = "wheels/localpkg-0.1.0-py3-none-any.whl" }
wheels = [{ filename = "localpkg-0.1.0-py3-none-any.whl", hash = "sha256:dd" }]

[[package]]
name = "myproj"
version = "0.1.0"
source = { editable = "." }

[[package]]
name = "tool"
version = "1.0"
source = { url = "https://downloads.example.invalid:8443/tool-1.0-py3-none-any.whl" }
wheels = [{ url = "https://downloads.example.invalid:8443/tool-1.0-py3-none-any.whl" }]
"""
#: The hosts asked, in the order asked: those a frozen sync downloads from first (most used
#: first), then those named only as a package registry.
LOCK_HOSTS = ["https://files.pythonhosted.org", "https://downloads.example.invalid:8443",
              "https://github.com", "https://pypi.org"]
MIRROR_INDEX = "https://pypi.mirror.invalid/simple/"


def _lock_ctx(tmp_path: Path, text: str = SAMPLE_LOCK) -> dict[str, Any]:
    (tmp_path / "uv.lock").write_text(text)
    return {"repo": tmp_path}


#: How a controller at this version classifies a negative: definitive, and why (``kind``).
NXDOMAIN = {"definitive": True, "kind": "dns", "attempts": 1}
REFUSED = {"definitive": True, "kind": "refused", "attempts": 1}
TIMED_OUT_TWICE = {"definitive": False, "kind": "timeout", "attempts": 2}


def _reach(down: dict[str, str], *, index: bool = True,
           how: dict[str, dict[str, Any]] | None = None) -> Any:
    """A controller at this version: the hosts in ``down`` do not answer (with that detail),
    definitively (``REFUSED``) unless ``how`` says otherwise for the host."""
    def probe(hosts: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {"index": index, "detail": f"{MIRROR_INDEX}: HTTP 200",
                               **({"definitive": True, "kind": "reached", "attempts": 1}
                                  if index else REFUSED)}
        if hosts:
            out["hosts"] = [
                {"host": h, "reachable": h not in down, "detail": down.get(h, "HTTP 200"),
                 **((how or {}).get(h, REFUSED) if h in down
                    else {"definitive": True, "kind": "reached", "attempts": 1})}
                for h in hosts]
        return out
    return probe


def test_lock_hosts_are_every_host_a_frozen_sync_may_fetch_from() -> None:
    assert checks.lock_hosts(SAMPLE_LOCK) == [
        ("https://files.pythonhosted.org", ("sdist", "wheel")),
        ("https://downloads.example.invalid:8443", ("url", "wheel")),
        ("https://pypi.org", ("registry",)),
        ("https://github.com", ("git",)),
    ]
    assert checks.lock_hosts("version = 1\n") == []
    with pytest.raises(ValueError):
        checks.lock_hosts("lock\n")
    # Never a user name or password, never a non-HTTP source; a git+ prefix is the same host.
    odd = """\
[[package]]
name = "a"
version = "1"
source = { git = "ssh://git@github.com/o/a" }
[[package]]
name = "b"
version = "1"
source = { registry = "https://bob:pw@Mirror.Invalid/simple" }
[[package]]
name = "c"
version = "1"
source = { git = "git+https://git.mirror.invalid/o/c" }
sdist = { path = "c-1.tar.gz" }
"""
    assert checks.lock_hosts(odd) == [("https://git.mirror.invalid", ("git",)),
                                      ("https://mirror.invalid", ("registry",))]


def test_egress_fails_when_the_cluster_cannot_reach_what_the_lock_fetches(
        world: World, tmp_path: Path) -> None:
    """E1 (measured: a PyPI-locked project behind a mirror-only cluster sent 136 requests to
    files.pythonhosted.org, 12 to the mirror): the mirror answers, the lock's hosts do not. The
    controller is asked about every host in uv.lock; the check fails naming each one it cannot
    reach and what refers to it, and says both ways out."""
    world.controller.probe = _reach({
        "https://files.pythonhosted.org": "URLError: <urlopen error [Errno -2] Name or service "
                                          "not known>",
        "https://downloads.example.invalid:8443": "URLError: <urlopen error [Errno -2] Name or "
                                                  "service not known>",
        "https://pypi.org": "URLError: <urlopen error timed out>"},
        how={"https://files.pythonhosted.org": NXDOMAIN,
             "https://downloads.example.invalid:8443": NXDOMAIN,
             "https://pypi.org": TIMED_OUT_TWICE})
    r = _run("ocp_egress", _res(), _lock_ctx(tmp_path))
    assert world.controller.asked == [LOCK_HOSTS]
    assert r.status == "fail"
    assert r.detail == (
        "the cluster cannot reach https://files.pythonhosted.org (sdist, wheel: URLError: "
        "<urlopen error [Errno -2] Name or service not known>); "
        "https://downloads.example.invalid:8443 (url, wheel: URLError: <urlopen error [Errno -2] "
        "Name or service not known>) -- the project's uv.lock downloads from there: "
        "`uv sync --frozen` fetches every package from the URL the lock recorded, not from "
        "LAB_OCP_INDEX_URL; https://pypi.org (registry: URLError: <urlopen error timed out>; "
        "timeout on both attempts, 2 s apart -- a silent firewall drop looks like this; a "
        "submit only warns on it, since it may be transient) is not reachable, but uv.lock "
        "names it only as a package registry, which a frozen sync does not download from")
    assert r.fix == (
        "lock the project against the cluster's mirror -- in pyproject.toml `[[tool.uv.index]] "
        'name = "mirror" url = "<mirror>/simple" default = true`, then `uv lock`, so uv.lock '
        "records the mirror's URLs -- or set LAB_OCP_HTTPS_PROXY to an egress proxy and re-run "
        "`lab openshift setup`")

    world.controller.probe = _reach({"https://github.com": "URLError: refused"})
    r = _run("ocp_egress", _res(), _lock_ctx(tmp_path))
    assert r.status == "fail" and r.detail.startswith(
        "the cluster cannot reach https://github.com (git: URLError: refused)")
    assert (r.fix or "").endswith("; a git dependency is fetched from its own host whatever the "
                                  "index: publish it to the mirror and depend on it by version, "
                                  "or vendor its wheel")


def test_egress_is_ok_when_every_lock_host_answers(world: World, tmp_path: Path) -> None:
    world.controller.probe = _reach({})
    r = _run("ocp_egress", _res(), _lock_ctx(tmp_path))
    assert r.status == "ok"
    assert r.detail == (f"the package index is reachable ({MIRROR_INDEX}: HTTP 200), and so is "
                        f"every host uv.lock downloads from ({', '.join(LOCK_HOSTS)})")


def test_egress_without_a_lock_checks_the_index_as_before(world: World, tmp_path: Path) -> None:
    world.controller.probe = _reach({})
    r = _run("ocp_egress", _res(), {"repo": tmp_path})  # no uv.lock there
    assert world.controller.asked == [[]]
    assert (r.status, r.detail) == ("ok", f"the package index is reachable ({MIRROR_INDEX}: "
                                          "HTTP 200)")
    r = _run("ocp_egress", _res(), _lock_ctx(tmp_path, "lock\n"))  # not TOML: the index alone
    assert world.controller.asked[-1] == [] and r.status == "ok"
    assert r.detail.endswith("; uv.lock could not be read (TOMLDecodeError), so the hosts it "
                             "downloads from were not checked")


def test_egress_with_an_older_controller_checks_the_index_and_says_so(
        world: World, tmp_path: Path) -> None:
    """An older controller ignores the hosts and answers as it always did: the index's verdict
    stands (pass or fail), with a note that the lock's hosts were not checked."""
    world.controller.probe = {"index": True, "detail": f"{MIRROR_INDEX}: HTTP 200"}
    r = _run("ocp_egress", _res(), _lock_ctx(tmp_path))
    assert world.controller.asked == [LOCK_HOSTS] and r.status == "ok"
    assert r.detail == (f"the package index is reachable ({MIRROR_INDEX}: HTTP 200); the "
                        "controller predates the uv.lock host probe, so the hosts uv.lock "
                        "downloads from were not checked (re-run `lab openshift setup`)")
    # Its negative carries no classification: indeterminate (the preflight rule), a warning.
    world.controller.probe = {"index": False, "detail": f"{MIRROR_INDEX}: HTTP 503"}
    for quick in (True, False):
        r = _run("ocp_egress", _res(), {**_lock_ctx(tmp_path), "quick": quick})
        assert r.status == "warn" and "older than the probe's classification" in r.detail


def test_egress_index_and_lock_failures_are_both_said(world: World, tmp_path: Path) -> None:
    world.controller.probe = _reach({"https://github.com": "URLError: refused"}, index=False)
    r = _run("ocp_egress", _res(), _lock_ctx(tmp_path))
    assert r.status == "fail"
    assert r.detail.startswith("the controller cannot reach the package index (")
    assert "; the cluster cannot reach https://github.com (git: URLError: refused)" in r.detail
    assert (r.fix or "").startswith("set LAB_OCP_INDEX_URL to an internal mirror")
    assert "; and lock the project against the cluster's mirror" in (r.fix or "")


def test_egress_asks_about_ten_lock_hosts_at_most(world: World, tmp_path: Path) -> None:
    lock = "".join(f'[[package]]\nname = "p{i:02d}"\nversion = "1"\n'
                   f'source = {{ registry = "https://m{i:02d}.mirror.invalid/simple" }}\n'
                   for i in range(12))
    world.controller.probe = _reach({})
    r = _run("ocp_egress", _res(), _lock_ctx(tmp_path, lock))
    assert world.controller.asked == [[f"https://m{i:02d}.mirror.invalid" for i in range(10)]]
    assert r.status == "ok" and r.detail.endswith(
        "; 2 more host(s) in uv.lock not probed: https://m10.mirror.invalid, "
        "https://m11.mirror.invalid")


def test_submit_preflight_probes_the_lock_and_caches_a_pass_per_lock(
        world: World, tmp_path: Path) -> None:
    """``ocp_egress`` runs on submit (a job that cannot fetch its packages fails hours later, in
    a window). A pass is cached for this uv.lock; a re-lock is asked again; a fail blocks."""
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "uv.lock").write_text(SAMPLE_LOCK)
    world.controller.probe = _reach({})
    for _ in range(2):
        out = {r.name: r for r in run_checks("openshift", _res(), home=tmp_path, quick=True,
                                             repo=repo)}
        assert out["ocp_egress"].status == "ok"
    assert world.controller.asked == [LOCK_HOSTS]  # the second run was served from the cache

    (repo / "uv.lock").write_text(SAMPLE_LOCK.replace("https://github.com",
                                                      "https://git.mirror.invalid"))
    world.controller.probe = _reach({"https://git.mirror.invalid": "URLError: refused"})
    from lab.doctor import preflight

    blocking = preflight("openshift", _res(), home=tmp_path, repo=repo)
    assert [r.name for r in blocking] == ["ocp_egress"]
    assert "https://git.mirror.invalid" in world.controller.asked[-1]


def test_egress_an_indeterminate_answer_warns_on_submit_and_is_not_cached(
        world: World, tmp_path: Path) -> None:
    """The preflight rule (final2 I1): a host that timed out -- on both of the controller's
    attempts -- is not a definitive negative, so the submit's preflight (``quick``) warns and
    goes ahead; and the warning is not cached, so the next submit asks again."""
    from lab.doctor import NO_CACHE_CTX, preflight

    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "uv.lock").write_text(SAMPLE_LOCK)
    world.controller.probe = _reach({"https://files.pythonhosted.org": "TimeoutError: timed out"},
                                    how={"https://files.pythonhosted.org": TIMED_OUT_TWICE})
    ctx: dict[str, Any] = {**_lock_ctx(repo), "quick": True}
    r = _run("ocp_egress", _res(), ctx)
    assert r.status == "warn" and not r.blocking
    assert r.detail.startswith("the controller could not tell whether the cluster reaches "
                               "https://files.pythonhosted.org (sdist, wheel: TimeoutError: "
                               "timed out; timeout on both attempts, 2 s apart -- not a "
                               "definitive answer, so a submit goes ahead)")
    assert "again" in (r.fix or "") and ctx[NO_CACHE_CTX] == {"ocp_egress"}
    assert preflight("openshift", _res(), home=tmp_path, repo=repo) == []
    assert preflight("openshift", _res(), home=tmp_path, repo=repo) == []
    assert len(world.controller.asked) == 3  # never served from the cache


def test_explicit_doctor_fails_on_silence_that_repeated_across_both_attempts(
        world: World, tmp_path: Path) -> None:
    """A silent firewall drop reads as a timeout, every time: an explicit ``lab doctor`` (not the
    submit's preflight) fails on one that repeated across both attempts -- and says so. One
    attempt only (the bound left no room), an index 5xx (an answer), a registry host: warn."""
    world.controller.probe = _reach({"https://files.pythonhosted.org": "TimeoutError: timed out"},
                                    how={"https://files.pythonhosted.org": TIMED_OUT_TWICE})
    r = _run("ocp_egress", _res(), {**_lock_ctx(tmp_path), "quick": False})
    assert r.status == "fail"
    assert ("timeout on both attempts, 2 s apart -- a silent firewall drop looks like this; a "
            "submit only warns on it, since it may be transient") in r.detail
    assert (r.fix or "").startswith("lock the project against the cluster's mirror")

    once = {**TIMED_OUT_TWICE, "attempts": 1}
    world.controller.probe = _reach({"https://files.pythonhosted.org": "TimeoutError: timed out"},
                                    how={"https://files.pythonhosted.org": once})
    assert _run("ocp_egress", _res(), {**_lock_ctx(tmp_path), "quick": False}).status == "warn"

    world.controller.probe = {"index": False, "detail": f"{MIRROR_INDEX}: HTTP 503",
                              "definitive": False, "kind": "http_error", "attempts": 2}
    r = _run("ocp_egress", _res(), {"quick": False})
    assert r.status == "warn" and "http_error on both attempts" in r.detail


@pytest.mark.parametrize(("kind", "fix_starts"), [
    ("proxy_refused", "the egress proxy refused the connection (403/407)"),
    ("tls", "the certificate the pod was shown did not verify"),
    ("refused", "lock the project against the cluster's mirror"),
    ("dns", "lock the project against the cluster's mirror"),
])
def test_egress_the_remedy_matches_the_cause(world: World, tmp_path: Path, kind: str,
                                             fix_starts: str) -> None:
    world.controller.probe = _reach({"https://github.com": "URLError: no"},
                                    how={"https://github.com": {"definitive": True,
                                                                "kind": kind, "attempts": 1}})
    for quick in (True, False):  # definitive: a submit is refused too
        r = _run("ocp_egress", _res(), {**_lock_ctx(tmp_path), "quick": quick})
        assert r.status == "fail" and (r.fix or "").startswith(fix_starts), r.fix
    assert "LAB_OCP_CA_BUNDLE_CONFIGMAP" in checks._cause_fix("tls", index=False)


@pytest.mark.parametrize(("kind", "fix_starts"), [
    ("http_denied", "the index refuses an anonymous request"),
    ("http_not_found", "the index URL answers 404"),
    ("proxy_refused", "the egress proxy refused the connection"),
    ("dns", "set LAB_OCP_INDEX_URL to an internal mirror"),
])
def test_egress_the_index_remedy_matches_the_cause(world: World, kind: str,
                                                   fix_starts: str) -> None:
    world.controller.probe = {"index": False, "detail": f"{MIRROR_INDEX}: no",
                              "definitive": True, "kind": kind, "attempts": 1}
    r = _run("ocp_egress", _res(), {"quick": True})
    assert r.status == "fail" and (r.fix or "").startswith(fix_starts), r.fix


def test_egress_a_registry_only_host_is_reported_and_never_blocks(
        world: World, tmp_path: Path) -> None:
    """Task 28 I1: a frozen sync never contacts a package's ``registry`` (pypi.org): a proxy that
    allows files.pythonhosted.org but not pypi.org must not fail a project that installs fine."""
    world.controller.probe = _reach({"https://pypi.org": "URLError: Tunnel connection failed: "
                                                         "403 Forbidden"},
                                    how={"https://pypi.org": {"definitive": True,
                                                              "kind": "proxy_refused",
                                                              "attempts": 1}})
    for quick in (True, False):
        r = _run("ocp_egress", _res(), {**_lock_ctx(tmp_path), "quick": quick})
        assert r.status == "ok" and "names it only as a package registry" in r.detail


def test_egress_an_older_controllers_host_answer_is_indeterminate(
        world: World, tmp_path: Path) -> None:
    """A controller older than the classification sends ``reachable: false`` with no
    ``definitive``: a newer laptop reads it as indeterminate -- a warning, never a refusal."""
    def old(hosts: list[str]) -> dict[str, Any]:
        return {"index": True, "detail": f"{MIRROR_INDEX}: HTTP 200",
                "hosts": [{"host": h, "reachable": h != "https://github.com",
                           "detail": "URLError: timed out"} for h in hosts]}
    world.controller.probe = old
    for quick in (True, False):
        r = _run("ocp_egress", _res(), {**_lock_ctx(tmp_path), "quick": quick})
        assert r.status == "warn" and "https://github.com" in r.detail
        assert "older than the probe's classification" in r.detail


def test_submit_is_refused_before_upload_when_the_lock_cannot_be_fetched(
        world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n", "uv.lock": SAMPLE_LOCK})
    monkeypatch.chdir(repo)
    world.controller.probe = _reach({"https://files.pythonhosted.org": "URLError: no such name"},
                                    how={"https://files.pythonhosted.org": NXDOMAIN})
    home = repo / "runs"
    lab_ = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: _NoUpload()),
               repo=repo, home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest(accelerators="H100:1"))
    with pytest.raises(LabError, match=r"(?s)preflight refused.*cannot reach "
                                       r"https://files\.pythonhosted\.org"):
        lab_.submit(JobSpec(command="python exp.py", resources=res))
    assert not list(home.glob("2*")) and world.controller.asked == [LOCK_HOSTS]


# ------------------------------------------------------------------ quota


def test_quota_fails_when_gpu_request_exceeds_what_is_left(world: World) -> None:
    world.quotas = [{"name": "gpu-quota", 
                     "hard": {"requests.nvidia.com/gpu": "0"}, "used": {}}]
    r = _run("ocp_quota", _res("H100:1"))
    assert r.status == "fail"
    assert "allows at most 0 GPUs (quota gpu-quota)" in r.detail
    assert f"ask the cluster admins for a GPU quota in {NS}" == r.fix


def test_quota_gpu_counts_used(world: World) -> None:
    """I1: GPUs used *now* are transient -- the job waits for them -- so a request over what is
    free but within the hard limit only warns; only one over the hard limit can never fit."""
    q = {"name": "q", "hard": {"requests.nvidia.com/gpu": "4"},
         "used": {"requests.nvidia.com/gpu": "3"}}
    world.quotas = [q]
    assert _run("ocp_quota", _res("H100:1")).status == "ok"
    r = _run("ocp_quota", _res("H100:2"))
    assert r.status == "warn" and "1 more GPUs" in r.detail and "will wait" in r.detail
    r = _run("ocp_quota", _res("H100:5"))
    assert r.status == "fail" and "at most 4 GPUs" in r.detail


@pytest.mark.parametrize("key, res_kw, label", [
    ("limits.cpu", {"cpus": 8}, "CPU"),
    ("limits.memory", {"memory": "64GB"}, "memory"),
])
def test_quota_reads_a_limits_only_quota(world: World, key: str, res_kw: dict[str, Any],
                                         label: str) -> None:
    """final2 M4: a project template that sets only ``limits.cpu``/``limits.memory`` counts the
    segment pod too (its requests equal its limits): over the hard limit fails, as for
    ``requests.*``; within it, ok."""
    world.quotas = [{"name": "limits-only", "hard": {key: "4" if label == "CPU" else "32Gi"},
                     "used": {}}]
    r = _run("ocp_quota", _res("H100:1", **res_kw))
    assert r.status == "fail" and "quota limits-only allows at most" in r.detail, r.detail
    assert label in r.detail
    assert _run("ocp_quota", _res(None, cpus=1, memory="1GB")).status == "ok"


def test_quota_fully_used_gpus_warn_and_the_submit_goes_ahead(world: World) -> None:
    """I1 (R32 revisited): hard 4, used 4 by other running jobs, request 1 -> WARN, so the
    preflight on submit does not refuse a job that only has to wait for a free GPU."""
    from lab.doctor import blocking_failures

    world.quotas = [{"name": "q", "hard": {"requests.nvidia.com/gpu": "4"},
                     "used": {"requests.nvidia.com/gpu": "4"}}]
    r = _run("ocp_quota", _res("H100:1"))
    assert r.status == "warn" and "in use now" in r.detail and "will wait" in r.detail
    assert blocking_failures([r]) == []


def test_quota_hard_zero_fails(world: World) -> None:
    world.quotas = [{"name": "q", "hard": {"requests.nvidia.com/gpu": "0"}, "used": {}}]
    r = _run("ocp_quota", _res("H100:1"))
    assert r.status == "fail" and "at most 0 GPUs" in r.detail


def test_quota_scoped_gpu_shortfall_only_warns(world: World) -> None:
    world.quotas = [{"name": "q", "scopes": ["PriorityClass"], "hard": {"limits.nvidia.com/gpu": "0"},
                     "used": {}}]
    assert _run("ocp_quota", _res("H100:1")).status == "warn"


def test_quota_cpu_over_remaining_warns_and_cpu_job_skips_gpu_part(world: World) -> None:
    world.quotas = [{"name": "q", 
                     "hard": {"requests.cpu": "4", "requests.nvidia.com/gpu": "0"},
                     "used": {"requests.cpu": "3"}}]
    r = _run("ocp_quota", _res(cpus=2))
    assert r.status == "warn" and "CPU" in r.detail  # GPU quota of 0 is irrelevant to a CPU job
    assert _run("ocp_quota", _res(cpus=1)).status == "ok"


def test_quota_memory_over_remaining_warns_and_over_hard_fails(world: World) -> None:
    world.quotas = [{"name": "q", "hard": {"requests.memory": "16Gi"},
                     "used": {"requests.memory": "10Gi"}}]
    assert _run("ocp_quota", _res(memory="8GB")).status == "warn"
    r = _run("ocp_quota", _res(memory="32GB"))
    assert r.status == "fail" and "memory" in r.detail and "quota q" in r.detail


def test_quota_checks_the_gpu_pod_defaults_when_cpus_are_not_given(world: World) -> None:
    """I7: a GPU job's pods default to 4 CPUs and 16 GiB per GPU. Against a namespace quota of 3
    CPUs (the live sandbox's) such a pod could never be admitted -- it would wait forever on
    `exceeded quota` -- so the check counts the defaults and says how to ask for less."""
    world.quotas = [{"name": "compute-build", "scopes": ["Terminating"],
                     "hard": {"requests.cpu": "3", "requests.nvidia.com/gpu": "4"},
                     "used": {}}]
    r = _run("ocp_quota", _res("H100:1"))
    assert r.status == "fail" and "CPU" in r.detail and "4" in r.detail
    assert "--cpus" in (r.fix or "")
    assert _run("ocp_quota", _res("H100:1", cpus=2)).status == "ok"
    assert _run("ocp_quota", _res()).status == "ok"  # CPU-only: 1 CPU by default


@pytest.mark.parametrize("key, noun", [("count/jobs.batch", "Job"), ("count/pods", "pod")])
def test_quota_counts_the_job_and_pod_slots_a_segment_needs(world: World, key: str,
                                                            noun: str) -> None:
    """Task 18 #7: every segment is one Job with one pod. A quota that allows none can never run
    the job (with the create-refusal retry rule it would wait, visibly, until --expires): FAIL.
    One whose slots are all used now only means waiting: WARN."""
    for accel in ("H100:1", None):
        world.quotas = [{"name": "objects", "hard": {key: "0"}, "used": {}}]
        r = _run("ocp_quota", _res(accel))
        assert r.status == "fail" and f"allows no {noun}" in r.detail and key in r.detail
        world.quotas = [{"name": "objects", "hard": {key: "5"}, "used": {key: "5"}}]
        r = _run("ocp_quota", _res(accel))
        assert r.status == "warn" and f"will wait for a {noun} slot" in r.detail
        world.quotas = [{"name": "objects", "hard": {key: "5"}, "used": {key: "4"}}]
        assert _run("ocp_quota", _res(accel)).status == "ok"


def test_quota_unreadable_is_skip(world: World) -> None:
    world.quotas = OcpAuthError("forbidden")
    assert _run("ocp_quota", _res("H100:1")).status == "skip"
    world.quotas = [{"name": "q", "hard": {"requests.nvidia.com/gpu": "??"},
                     "used": {}}]
    assert _run("ocp_quota", _res("H100:1")).status == "skip"


def test_quota_none_is_ok(world: World) -> None:
    assert _run("ocp_quota", _res("H100:1")).status == "ok"


# ------------------------------------------------------------------ registry / doctor plumbing


def test_registry_order_quick_and_cache_sets() -> None:
    names = [n for n, _ in checks.OPENSHIFT_CHECKS]
    assert names == ["ocp_login", "ocp_rights", "ocp_controller", "ocp_schedule", "ocp_quota",
                     "ocp_storage", "ocp_gpu", "ocp_mounts", "ocp_secrets", "ocp_egress"]
    assert "ocp_rights" not in QUICK_CHECKS
    assert {"ocp_login", "ocp_controller", "ocp_schedule", "ocp_quota", "ocp_storage",
            "ocp_gpu", "ocp_mounts", "ocp_secrets", "ocp_egress"} <= set(QUICK_CHECKS)
    assert {"ocp_schedule", "ocp_quota", "ocp_secrets"} <= _NEVER_CACHE
    assert {"ocp_schedule", "ocp_quota", "ocp_gpu", "ocp_mounts"} <= _SHAPE_DEPENDENT
    assert validate_doctor_cloud("openshift") == "openshift"


def test_run_checks_quick_skips_the_rights_reviews(world: World, tmp_path: Path) -> None:
    out = run_checks("openshift", _res("H100:1"), home=tmp_path, quick=True)
    assert [r.name for r in out] == ["ocp_login", "ocp_controller", "ocp_schedule", "ocp_quota",
                                     "ocp_storage", "ocp_gpu", "ocp_mounts", "ocp_secrets",
                                     "ocp_egress"]
    assert all(r.status == "ok" for r in out), out


def test_run_checks_a_broken_check_is_skip(world: World, tmp_path: Path) -> None:
    world.nodes = RuntimeError("boom")
    out = {r.name: r for r in run_checks("openshift", _res("H100:1"), home=tmp_path, quick=True)}
    assert out["ocp_gpu"].status == "skip"


def test_schedule_verdict_is_not_served_from_cache(world: World, tmp_path: Path) -> None:
    def verdict() -> str:
        out = run_checks("openshift", _res("H100:4"), home=tmp_path, quick=True)
        return {r.name: r for r in out}["ocp_schedule"].status

    assert verdict() == "ok"
    world.configmap = None  # someone cleared the window
    assert verdict() == "fail"


# ------------------------------------------------------------------ CLI / MCP / submit


def test_doctor_cli_accepts_openshift(world: World, tmp_path: Path,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LAB_REPO_DIR", str(tmp_path))
    result = runner.invoke(app, ["doctor", "--cloud", "openshift", "--gpu", "H100:8", "--json"])
    assert result.exit_code == 1, result.output  # over the cap of 4
    view = json.loads(result.stdout)
    assert view["cloud"] == "openshift" and not view["ok"]
    assert [c["name"] for c in view["blocking"]] == ["ocp_schedule"]
    names = [c["name"] for c in view["checks"]]
    assert "ocp_rights" in names and "ocp_egress" in names  # the full run, not the quick subset

    ok = runner.invoke(app, ["doctor", "--cloud", "openshift", "--gpu", "H100:2", "--json"])
    assert ok.exit_code == 0, ok.output


def test_doctor_mcp_matches_cli_for_openshift(world: World, tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LAB_REPO_DIR", str(tmp_path))
    from lab.backends.local import LocalBackend

    home = tmp_path / "runs"
    lab_ = Lab(backend=LocalBackend(home=home, repo=tmp_path), repo=tmp_path, home=home)

    async def go() -> dict[str, Any]:
        async with Client(build_server(lab_)) as c:
            res = await c.call_tool("doctor", {"cloud": "openshift", "accelerators": "H100:2",
                                               "use_cache": False})
            assert res.structured_content is not None
            return res.structured_content

    out = asyncio.run(go())
    assert out["cloud"] == "openshift" and out["ok"] is True
    assert len(out["checks"]) == len(checks.OPENSHIFT_CHECKS) == 10


class _NoUpload:
    """A controller client that fails the test if anything is uploaded."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"controller call {name} after a refused preflight")


def test_submit_preflight_blocks_over_cap_request(world: World, tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    repo = make_repo(tmp_path, {"exp.py": "print(1)\n"})
    monkeypatch.chdir(repo)
    home = repo / "runs"
    lab_ = Lab(backend=OpenShiftBackend(home, repo, client_factory=lambda: _NoUpload()),
               repo=repo, home=home)
    _, res = resolve_backend_profile("openshift", ResourceRequest(accelerators="H100:8"))
    with pytest.raises(LabError, match=r"(?s)preflight refused.*H100 cap is 4"):
        lab_.submit(JobSpec(command="python exp.py", resources=res))
    assert not list((home).glob("2*"))  # no job was ever created


# ------------------------------------------------------------------ fix round 1


def _fake_kube(monkeypatch: pytest.MonkeyPatch, core: Any = None, auth: Any = None) -> None:
    from kubernetes import client as kc

    if core is not None:
        monkeypatch.setattr(kc, "CoreV1Api", lambda api: core)
    if auth is not None:
        monkeypatch.setattr(kc, "AuthenticationV1Api", lambda api: auth)


def _api_exc(status: int) -> Exception:
    from kubernetes.client.exceptions import ApiException

    body = json.dumps({"kind": "Status", "message": "not found", "code": status}).encode()
    # The response as either client reads it: kubernetes 37 takes `headers` and decodes `data`
    # (bytes), older clients call `getheaders()`.
    return ApiException(status=status, reason="x", http_resp=type(
        "R", (), {"status": status, "reason": "x", "data": body, "headers": {},
                  "getheaders": lambda s: {}})())


def test_pvc_phase_maps_a_status_404_to_absent_not_unavailable(
        monkeypatch: pytest.MonkeyPatch) -> None:
    class Core:
        def read_namespaced_persistent_volume_claim(self, name: str, ns: str) -> Any:
            raise _api_exc(404)

    _fake_kube(monkeypatch, core=Core())
    assert ocp.pvc_phase(CONN, "ghost") is None


def test_pvc_phase_other_errors_still_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    class Core:
        def read_namespaced_persistent_volume_claim(self, name: str, ns: str) -> Any:
            raise _api_exc(500)

    _fake_kube(monkeypatch, core=Core())
    with pytest.raises(LabError):
        ocp.pvc_phase(CONN, "x")


def test_mount_lost_fails_unknown_phase_skips(world: World) -> None:
    world.pvcs = {"lost": ("Lost", []), "blank": ("", [])}
    assert _run("ocp_mounts", _mount_res("lost:/mnt/l")).status == "fail"
    assert _run("ocp_mounts", _mount_res("blank:/mnt/b")).status == "skip"


@pytest.mark.parametrize("status,kind", [(401, OcpAuthError), (403, LabError), (404, LabError)])
def test_self_subject_review_distinguishes_401(monkeypatch: pytest.MonkeyPatch, status: int,
                                               kind: type) -> None:
    class Auth:
        def create_self_subject_review(self, body: Any) -> Any:
            raise _api_exc(status)

    _fake_kube(monkeypatch, auth=Auth())
    with pytest.raises(kind) as ei:
        ocp.self_subject_review(CONN)
    assert (type(ei.value) is OcpAuthError) == (status == 401)


def test_login_403_or_404_is_skip_but_still_publishes_the_project(world: World) -> None:
    world.review = LabError("the cluster answered HTTP 403 to a SelfSubjectReview")
    ctx: dict[str, Any] = {}
    r = _run("ocp_login", _res(), ctx)
    assert r.status == "skip" and "403" in r.detail
    assert ctx["project"] == f"ctx-1/{NS}"


def test_login_401_fails_and_publishes_the_project(world: World) -> None:
    world.review = OcpAuthError("HTTP 401")
    ctx: dict[str, Any] = {}
    assert _run("ocp_login", _res(), ctx).status == "fail"
    assert ctx["project"] == f"ctx-1/{NS}"


def test_quota_live_pair_terminating_plus_notterminating_fails_via_build(world: World) -> None:
    world.quotas = [
        {"name": "compute-build", "scopes": ["Terminating"],
         "hard": {"requests.nvidia.com/gpu": "0"}, "used": {}},
        {"name": "compute-deploy", "scopes": ["NotTerminating"],
         "hard": {"requests.nvidia.com/gpu": "0"}, "used": {}},
    ]
    r = _run("ocp_quota", _res("H100:1"))
    assert r.status == "fail" and "quota compute-build" in r.detail


def test_quota_scope_evaluation(world: World) -> None:
    gpu0 = {"requests.nvidia.com/gpu": "0"}
    for scopes, selector, want in [
        (["NotTerminating"], [], "ok"),            # segment pods are Terminating: not counted
        (["BestEffort"], [], "ok"),                # they set requests
        (["NotBestEffort", "Terminating"], [], "fail"),
        (["Terminating", "PriorityClass"], [], "warn"),   # cannot evaluate
        ([], [{"scope_name": "Terminating", "operator": "Exists"}], "fail"),
        ([], [{"scope_name": "PriorityClass", "operator": "In"}], "warn"),
        (["NotTerminating", "PriorityClass"], [], "ok"),  # one scope excludes it for certain
    ]:
        world.quotas = [{"name": "q", "scopes": scopes, "selector": selector,
                         "hard": gpu0, "used": {}}]
        assert _run("ocp_quota", _res("H100:1")).status == want, (scopes, selector)


def test_quota_checks_limits_key_too_and_fail_beats_unreadable(world: World) -> None:
    world.quotas = [
        {"name": "bad", "hard": {"requests.nvidia.com/gpu": "??"}, "used": {}},
        {"name": "lim", "hard": {"limits.nvidia.com/gpu": "0"}, "used": {}},
    ]
    r = _run("ocp_quota", _res("H100:1"))
    assert r.status == "fail" and "quota lim" in r.detail


def test_failed_controller_connection_is_tried_once(world: World,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def boom(conn: Any) -> Any:
        calls.append(1)
        raise ControllerUnavailable("no pod")

    monkeypatch.setattr(ocp, "controller_for", boom)
    out = run_checks("openshift", _res(), quick=True)
    assert {r.name: r.status for r in out}["ocp_controller"] == "skip"
    assert {r.name: r.status for r in out}["ocp_storage"] == "skip"
    assert len(calls) == 1


# ------------------------------------------------------------------ Task 13 fix round 1


def _secret_res(*names: str) -> ResourceRequest:
    return _res(openshift=OpenShiftRequest(secret_env=list(names)))


def test_secrets_check_fails_for_a_missing_secret_and_skips_when_unreadable(world: World) -> None:
    """C13-1: a --secret-env Secret that does not exist leaves the pod in
    CreateContainerConfigError, holding its GPUs. Refuse before uploading anything."""
    assert _run("ocp_secrets", _res()).status == "ok"  # none requested
    world.secrets = {"hf-token": True}
    assert _run("ocp_secrets", _secret_res("hf-token")).status == "ok"
    r = _run("ocp_secrets", _secret_res("hf-token", "hf-tokn"))
    assert r.status == "fail" and "hf-tokn" in r.detail and "hf-token" not in r.detail
    assert NS in r.detail and "--secret-env" in (r.fix or "")
    world.secrets = {"hf-token": OcpAuthError("the cluster forbade reading Secret hf-token")}
    assert _run("ocp_secrets", _secret_res("hf-token")).status == "skip"  # 403: no verdict
    world.secrets = {"hf-token": ControllerUnavailable("the cluster did not answer")}
    assert _run("ocp_secrets", _secret_res("hf-token")).status == "skip"


def test_submit_preflight_refuses_a_missing_secret(world: World, tmp_path: Path) -> None:
    out = {r.name: r for r in run_checks("openshift", _secret_res("ghost"), home=tmp_path,
                                         quick=True)}
    assert out["ocp_secrets"].status == "fail"


def test_secret_exists_reads_nothing_and_maps_404(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []
    closed: list[bool] = []

    class Raw:
        def close(self) -> None:
            closed.append(True)

        def release_conn(self) -> None:
            pass

        @property
        def data(self) -> bytes:
            raise AssertionError("the Secret's body must never be read")

    class Core:
        reply: Any = Raw()

        def read_namespaced_secret(self, name: str, ns: str, **kw: Any) -> Any:
            calls.append((name, ns, kw))
            if isinstance(self.reply, BaseException):
                raise self.reply
            return self.reply

    core = Core()
    _fake_kube(monkeypatch, core=core)
    assert ocp.secret_exists(CONN, "hf-token") is True
    assert calls == [("hf-token", NS, {"_preload_content": False})] and closed == [True]
    core.reply = _api_exc(404)
    assert ocp.secret_exists(CONN, "ghost") is False
    core.reply = _api_exc(403)
    with pytest.raises(OcpAuthError, match="get on secrets"):
        ocp.secret_exists(CONN, "hf-token")
    core.reply = _api_exc(500)
    with pytest.raises(ControllerUnavailable):
        ocp.secret_exists(CONN, "hf-token")


def test_login_detail_shows_the_host_only(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = ocp.Conn(api=object(), namespace=NS, context="ctx-1",
                   host="https://alice:s3cret@api.cluster:6443/k8s/clusters/c-1?token=abc")
    monkeypatch.setattr(ocp, "connect", lambda: raw)
    r = _run("ocp_login", _res())
    assert r.status == "ok" and "API server api.cluster:6443" in r.detail
    assert "s3cret" not in r.detail and "token=" not in r.detail and "https://" not in r.detail


def test_connect_stores_the_host_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    api = SimpleNamespace(configuration=SimpleNamespace(host="https://api.cluster:6443/"))
    monkeypatch.setattr(ocp, "ocp_context", lambda: "ctx-1")
    monkeypatch.setattr(ocp, "_api", lambda context: api)
    monkeypatch.setattr(ocp, "ocp_namespace", lambda context=None: NS)
    assert ocp.connect() == ocp.Conn(api, NS, "ctx-1", "api.cluster:6443")

