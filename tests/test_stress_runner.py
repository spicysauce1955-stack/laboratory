"""The live stress runner (``scripts/stress/ocp_stress.py``): its pure parts and its safety rails.

Nothing here reaches a cluster: every ``kubectl``/``lab``/``uv``/``git`` call goes through the
runner's injected ``run`` function, answered by :class:`FakeWorld`. The runner itself is a script
(Tier 2/3 of the OpenShift stress plan), never a test.
"""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import sys
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ocp_stress", REPO / "scripts/stress/ocp_stress.py")
assert _spec is not None and _spec.loader is not None
ocp_stress = importlib.util.module_from_spec(_spec)
sys.modules["ocp_stress"] = ocp_stress  # dataclasses resolve their module by name
_spec.loader.exec_module(ocp_stress)

T0 = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)
HOST = "api.c1.example.test:6443"
NAMESPACE = "alice-dev"
USER = f"alice/{HOST.replace('.', '-')}"
FOREIGN = "20261203-101500-abc123"
SCHEDULE = {
    "apiVersion": "v1",
    "kind": "ConfigMap",
    "metadata": {"name": "lab-schedule", "namespace": NAMESPACE, "resourceVersion": "4711",
                 "uid": "0b1c", "creationTimestamp": "2026-12-01T00:00:00Z",
                 "labels": {"app.kubernetes.io/managed-by": "laboratory"}},
    "data": {"tz": "Europe/Berlin", "windows": "mon-fri 20:00-08:00", "gpu_caps": "H100=4",
             "grace_s": "600"},
}
S_SCENARIOS = ["s1-queue-scale", "s2-open-storm", "s3-chaos-soak", "s4-laptop-concurrency"]


class Clock:
    """Wall time that only moves when the runner sleeps."""

    def __init__(self) -> None:
        self.t = T0

    def now(self) -> datetime:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += timedelta(seconds=max(s, 0.001))


class FakeWorld:
    """Answers the runner's commands; records every call (argv, stdin)."""

    def __init__(self, clock: Clock, *, records: list[dict[str, Any]] | None = None,
                 schedule: dict[str, Any] | None = None,
                 interrupt_on: Callable[[list[str]], bool] | None = None,
                 listing: dict[str, Any] | None = None,
                 records_fail: Callable[[], bool] | None = None,
                 window: dict[str, Any] | None = None, replace_rc: int = 0,
                 scale_rc: int = 0, submit_ok: Callable[[int], bool] | None = None,
                 skew: float = 0.0, clock_rtt: float = 0.0, clock_fails: bool = False) -> None:
        self.clock = clock
        self.calls: list[tuple[list[str], str | None]] = []
        self.timeouts: list[tuple[list[str], float | None]] = []
        self.records = list(records or [])
        self.schedule = json.loads(json.dumps(schedule)) if schedule else None
        self.interrupt_on = interrupt_on
        self.submitted: list[str] = []
        self.listing = listing  # the records listing's whole answer, when given
        self.records_fail = records_fail  # the records exec fails while this says so
        self.window = window  # fixed drill windows: close, open2, caps, grace_s
        self.replace_rc, self.scale_rc, self.replicas = replace_rc, scale_rc, "1"
        self.submit_ok = submit_ok  # the nth submit (0-based) is accepted while this says so
        self.submit_calls = 0
        # The cluster's clock: `skew` s ahead of the runner's, read in a call taking `clock_rtt`.
        self.skew, self.clock_rtt, self.clock_fails = skew, clock_rtt, clock_fails
        self._lock = threading.Lock()

    def __call__(self, cmd: list[str], *, env: dict[str, str] | None = None,
                 cwd: Path | None = None, stdin: str | None = None,
                 timeout: float | None = None) -> Any:
        self.calls.append((list(cmd), stdin))
        self.timeouts.append((list(cmd), timeout))
        if self.interrupt_on is not None and self.interrupt_on(cmd):
            raise KeyboardInterrupt
        if cmd[:3] == ["kubectl", "config", "view"]:
            return ocp_stress.Result(0, f"https://{HOST}\t{NAMESPACE}\t{USER}")
        if cmd[0] == "kubectl":
            assert cmd[1:5] == ["--context", "ctx", "-n", NAMESPACE], cmd  # always pinned
            return self.kubectl(cmd[5:], stdin)
        if cmd[:4] == ["uv", "run", "--no-sync", "lab"]:
            assert env is not None and env["LAB_OCP_CONTEXT"] == "ctx", "lab must be pinned"
            return self.lab(cmd[4:])
        if cmd[:1] == ["git"] and cmd[-3:] == ["rev-parse", "--short", "HEAD"]:
            return ocp_stress.Result(0, "c1986a4\n")
        return ocp_stress.Result(0, "")

    def kubectl(self, args: list[str], stdin: str | None) -> Any:
        ok = ocp_stress.Result
        if args[0] == "exec":
            code = args[-1]
            if "healthz" in code:
                return ok(0, json.dumps({"status": 200, "body": {
                    "ok": True, "lab_version": "0.13.0", "last_tick_duration_s": 0.4,
                    "max_tick_duration_s": 0.9, "peak_rss_bytes": 90 << 20}}))
            if "state.json" in code:
                if self.records_fail is not None and self.records_fail():
                    return ok(1, "", "error: unable to upgrade connection: container not found")
                return ok(0, json.dumps(self.listing if self.listing is not None else {
                    "jobs_root": True, "volume_proven": True, "records": self.records,
                    "unreadable": []}))
            if "RECORD" in code:
                return ok(0, json.dumps({"digest": "d" * 64}))
            if "time.time()" in code:
                if self.clock_fails:
                    return ok(1, "", "error: unable to upgrade connection: pod not ready")
                if self.clock_rtt:
                    self.clock.sleep(self.clock_rtt)  # the read lands at the round trip's end
                return ok(0, json.dumps({"t": self.clock.now().timestamp() + self.skew}))
            raise AssertionError(f"unexpected exec: {args}")
        if args[:2] == ["get", "configmap"]:
            if self.schedule is None:
                return ok(1, "", 'Error from server (NotFound): configmaps "lab-schedule" not found')
            return ok(0, json.dumps(self.schedule))
        if args[:2] == ["replace", "-f"] or args[:2] == ["create", "-f"]:
            assert stdin is not None
            if self.replace_rc:
                return ok(self.replace_rc, "", "Error from server (InternalError): etcd timeout")
            self.schedule = json.loads(stdin)
            return ok(0, "configmap/lab-schedule replaced")
        if args[:2] == ["delete", "configmap"]:
            self.schedule = None
            return ok(0, "")
        if args[:2] == ["delete", "pod"]:
            return ok(0, 'pod "lab-controller-5d9f-x2k" deleted\n')
        if args[:2] == ["get", "deploy/lab-controller"]:
            return ok(0, self.replicas)
        if args[0] == "scale":
            if self.scale_rc:
                return ok(self.scale_rc, "", "Error from server (Forbidden): scale denied")
            self.replicas = args[-1].split("=")[1]
            return ok(0, "deployment.apps/lab-controller scaled")
        if args[0] == "get":
            return ok(0, json.dumps({"items": []}))
        return ok(0, "")

    def lab(self, args: list[str]) -> Any:
        ok = ocp_stress.Result
        close = self.clock.now() + timedelta(hours=3)
        if args[:3] == ["openshift", "window", "set"]:
            self.schedule = {**(self.schedule or {"metadata": {"name": "lab-schedule"}}),
                             "data": {"tz": "UTC", "windows": args[3], "gpu_caps": "H100=1",
                                      "grace_s": "120"}}
            return ok(0, json.dumps({"open_now": False, "next_open": None, "next_close": None}))
        if args[:3] == ["openshift", "window", "show"] and self.window is not None:
            w, now = self.window, self.clock.now()
            open_now = w["open1"] <= now < w["close"]
            return ok(0, json.dumps({
                "open_now": open_now, "next_open": w["open2"].isoformat(),
                "next_close": (w["close"] if now < w["close"] else w["close2"]).isoformat(),
                "schedule": {"tz": "UTC", "gpu_caps": w["caps"], "grace_s": w["grace_s"]}}))
        if args[:3] == ["openshift", "window", "show"]:
            return ok(0, json.dumps({
                "open_now": True, "next_open": (close + timedelta(hours=12)).isoformat(),
                "next_close": close.isoformat(),
                "schedule": {"tz": "UTC", "gpu_caps": {"H100": 2}, "grace_s": 600}}))
        if args[0] == "submit":
            with self._lock:
                n, self.submit_calls = self.submit_calls, self.submit_calls + 1
                if self.submit_ok is not None and not self.submit_ok(n):
                    return ok(1, json.dumps({"error": "exceeded quota: count/configmaps"}))
                job = f"20261203-18{len(self.submitted):04d}-{len(self.submitted):06x}"
                self.submitted.append(job)
            self.records.append({"job_id": job, "state": "succeeded", "segments": 1,
                                 "end_reason": None,
                                 "gpu_release": [{"segment": 1, "outcome": "confirmed"}]})
            return ok(0, json.dumps({"job_id": job, "cached": False, "status": "queued"}))
        if args[0] == "wait":
            ids = [a for a in args[1:] if a[:8].isdigit()]
            return ok(0, json.dumps({"all_terminal": True, "failed_fast": False, "pending": [],
                                     "teardown_leaks": [], "teardown_unknown": [],
                                     "jobs": [{"job_id": j, "state": "succeeded"} for j in ids]}))
        if args[0] == "logs":
            return ok(0, "[lab-wrapper] segment 1\nwrote 512 MiB checkpoint in 4.0 s = 128 MiB/s\n"
                         "read back in 2.0 s = 256 MiB/s\n")
        if args[0] == "status":
            return ok(0, json.dumps({"job_id": args[1], "state": "succeeded"}))
        if args[0] == "cancel":
            return ok(0, json.dumps({"job_id": args[1], "state": "cancelled"}))
        if args[0] == "doctor":
            return ok(0, json.dumps({"ok": True, "checks": [{"name": "ocp_controller",
                                                             "status": "ok"}]}))
        if args[:2] == ["openshift", "gc"]:
            return ok(0, json.dumps({"deleted": list(self.submitted)}))
        return ok(0, json.dumps({}))

    def schedule_writes(self) -> list[list[str]]:
        """Every call that could change ``lab-schedule``."""
        out = []
        for cmd, _ in self.calls:
            if cmd[:4] == ["uv", "run", "--no-sync", "lab"] and cmd[4:7] == ["openshift", "window",
                                                                          "set"]:
                out.append(cmd)
            elif cmd[0] == "kubectl" and len(cmd) > 5 and cmd[5] in (
                    "replace", "create", "delete", "apply", "patch", "edit", "label", "annotate") \
                    and ("lab-schedule" in " ".join(cmd) or cmd[5:7] in (["replace", "-f"],
                                                                         ["create", "-f"])):
                out.append(cmd)
        return out


def project(out: Path, torch: bool = False) -> None:
    """A scratch project the runner already made (building one needs uv, git and PyPI)."""
    p = out / "project"
    p.mkdir(parents=True)
    (p / ".stress-project.json").write_text(json.dumps({
        "wheel": "laboratory-0.13.0-py3-none-any.whl", "record_digest": "d" * 64,
        "torch": torch, "repo_head": "c1986a4", "repo_dirty": False}))


def run_main(argv: list[str], world: FakeWorld, clock: Clock) -> int:
    return int(ocp_stress.main(argv, run=world, now=clock.now, sleep=clock.sleep))


def test_refuses_without_context(tmp_path: Path) -> None:
    clock = Clock()
    world = FakeWorld(clock)
    with pytest.raises(SystemExit) as exc:
        run_main(["--out", str(tmp_path), "preflight"], world, clock)
    assert exc.value.code == 2
    assert run_main(["--context", "  ", "--out", str(tmp_path), "preflight"], world, clock) == 2
    assert world.calls == [], "nothing may run before the target is pinned"


def test_refuses_busy_namespace(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, records=[
        {"job_id": FOREIGN, "state": "paused", "segments": 1, "gpu_release": []}])
    rc = run_main(["--context", "ctx", "--out", str(tmp_path), "--manage-schedule",
                   "s1-queue-scale"], world, clock)
    assert rc == 3
    assert not [c for c, _ in world.calls if c[4:5] == ["submit"]], "submitted into a busy ns"
    assert world.schedule_writes() == []
    assert world.schedule == SCHEDULE


def test_schedule_restored_exactly_on_interrupt(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, interrupt_on=lambda c: c[4:5] == ["submit"])
    rc = run_main(["--context", "ctx", "--out", str(tmp_path), "--manage-schedule",
                   "s1-queue-scale"], world, clock)
    assert rc == 130
    writes = world.schedule_writes()
    assert writes[0][4:7] == ["openshift", "window", "set"], "the scenario changed the schedule"
    assert writes[-1][5:8] == ["replace", "-f", "-"], writes[-1]
    sent = json.loads([s for c, s in world.calls if c[5:8] == ["replace", "-f", "-"]][-1] or "")
    assert sent["data"] == SCHEDULE["data"]
    assert sent["metadata"]["labels"] == SCHEDULE["metadata"]["labels"]
    assert "resourceVersion" not in sent["metadata"], "a replace, not a conditional update"
    assert world.schedule is not None and world.schedule["data"] == SCHEDULE["data"]


@pytest.mark.parametrize("scenario", S_SCENARIOS)
def test_never_touches_schedule_without_flag(scenario: str, tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE)
    rc = run_main(["--context", "ctx", "--out", str(tmp_path), scenario], world, clock)
    assert rc != 0, "a sandbox scenario needs --manage-schedule"
    assert world.schedule_writes() == []
    assert not [c for c, _ in world.calls if c[4:5] == ["submit"]]


def test_h_scenario_never_touches_schedule(tmp_path: Path) -> None:
    """A Tier 3 drill runs end to end against the fake without one write to the schedule."""
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE)
    rc = run_main(["--context", "ctx", "--out", str(tmp_path), "--ckpt-mb", "512", "h1-ckpt"],
                  world, clock)
    assert rc == 0
    assert len(world.submitted) == 3
    assert world.schedule_writes() == []
    assert world.schedule == SCHEDULE
    summary = json.loads((tmp_path / "h1-ckpt" / "summary.json").read_text())
    [h1] = [c for c in summary["criteria"] if c["id"] == "H1"]
    assert h1["pass"] is True and h1["measured"]["median_save_s"] == 4.0
    # ...and a drill refuses the flag outright: the researcher's windows are the schedule.
    world2 = FakeWorld(clock, schedule=SCHEDULE)
    assert run_main(["--context", "ctx", "--out", str(tmp_path / "x"), "--manage-schedule",
                     "--ckpt-mb", "512", "h1-ckpt"], world2, clock) != 0
    assert world2.schedule_writes() == [] and world2.submitted == []


def test_preflight_reads_but_never_writes(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE)
    assert run_main(["--context", "ctx", "--out", str(tmp_path), "preflight"], world, clock) == 0
    summary = json.loads((tmp_path / "preflight" / "summary.json").read_text())
    assert [(c["id"], c["pass"]) for c in summary["criteria"]] == [
        ("not_busy", True), ("schedule_backed_up", True), ("controller_at_head", True),
        ("clock_skew", True), ("doctor_ok", True)]
    backup = json.loads((tmp_path / "schedule-backup.json").read_text())
    assert backup["data"] == SCHEDULE["data"] and "resourceVersion" not in backup["metadata"]
    assert world.schedule_writes() == [] and world.submitted == []
    # A foreign live job: preflight says so (summary) and refuses.
    world2 = FakeWorld(clock, schedule=SCHEDULE, records=[
        {"job_id": FOREIGN, "state": "running", "segments": 1, "gpu_release": []}])
    assert run_main(["--context", "ctx", "--out", str(tmp_path), "preflight"], world2,
                    clock) == 3
    summary = json.loads((tmp_path / "preflight" / "summary.json").read_text())
    assert summary["criteria"][0]["id"] == "not_busy" and summary["criteria"][0]["pass"] is False


def pods_sample(t: datetime, pods: list[dict[str, Any]],
                jobs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"kind": "pods", "t": t.isoformat(), "pods": pods, "jobs": jobs or [],
            "controller": []}


def pod(job: str, phase: str = "Running", gpus: int = 0, model: str | None = None) -> dict[str, Any]:
    return {"job": job, "seg": "1", "phase": phase, "gpus": gpus, "model": model,
            "deleting": False}


def seg_job(job: str, delete_at: datetime | None = None) -> dict[str, Any]:
    return {"job": job, "seg": "1", "finished": False,
            "delete_at": delete_at.isoformat() if delete_at else None}


def test_p1_from_samples() -> None:
    close, grace = T0 + timedelta(hours=1), 120
    cutoff = close - timedelta(seconds=grace)
    j = "20261203-170000-aaaaaa"
    before = [pods_sample(cutoff - timedelta(seconds=4), [pod(j)], [seg_job(j)])]
    deleted = [pods_sample(cutoff + timedelta(seconds=s), [pod(j)],
                           [seg_job(j, cutoff + timedelta(seconds=25))]) for s in (26, 60)]
    clean = [pods_sample(close + timedelta(seconds=s), []) for s in (1, 3, 30, 59)]
    ok = ocp_stress.p1_criterion(before + deleted + clean, [(close, grace)])
    assert ok["id"] == "P1" and ok["pass"] is True, ok
    assert ok["measured"]["max_lateness_s"] == 25.0

    # One lab pod still there at the close instant: P1 fails.
    stuck = [pods_sample(close + timedelta(seconds=1), [pod(j)])] + clean[1:]
    bad = ocp_stress.p1_criterion(before + deleted + stuck, [(close, grace)])
    assert bad["pass"] is False
    assert bad["measured"]["closes"][0]["pods_at_close"] == 1

    # A terminated pod holds nothing; a delete 70 s past close - grace is too late.
    done = [pods_sample(close + timedelta(seconds=1), [pod(j, phase="Succeeded")])] + clean[1:]
    assert ocp_stress.p1_criterion(before + deleted + done, [(close, grace)])["pass"] is True
    late = [pods_sample(cutoff + timedelta(seconds=72), [], [seg_job(j, cutoff +
                                                                      timedelta(seconds=70))])]
    assert ocp_stress.p1_criterion(before + late + clean, [(close, grace)])["pass"] is False

    # No sample at the close at all is not a pass.
    assert ocp_stress.p1_criterion(before, [(close, grace)])["pass"] is False


def test_p2_from_samples() -> None:
    a, b, c = "20261203-170000-aaaaaa", "20261203-170001-bbbbbb", "20261203-170002-cccccc"
    under = [pods_sample(T0, [pod(a, gpus=1, model="H100"), pod(b, gpus=1, model="H100"),
                              pod(c, phase="Succeeded", gpus=1, model="H100")])]
    ok = ocp_stress.p2_criterion(under, {"H100": 2})
    assert ok["id"] == "P2" and ok["pass"] is True, ok
    assert ok["measured"]["max_in_use"] == {"H100": 2}

    over = under + [pods_sample(T0 + timedelta(seconds=10), [
        pod(a, gpus=1, model="H100"), pod(b, gpus=1, model="H100"),
        pod(c, phase="Pending", gpus=1, model="H100")])]
    bad = ocp_stress.p2_criterion(over, {"H100": 2})
    assert bad["pass"] is False
    assert bad["measured"]["max_in_use"] == {"H100": 3}
    assert bad["measured"]["violations"] == 1

    # A GPU pod whose model cannot be read from its spec is reported as unknown, not a breach:
    # it is someone else's lab job (a teammate's submit mid-drill must not fail a release
    # blocker). One whose model reads as uncapped is a breach (its cap is 0).
    stray = [pods_sample(T0, [pod(FOREIGN, gpus=1, model="?")])]
    odd = ocp_stress.p2_criterion(stray, {"H100": 2})
    assert odd["pass"] is True and odd["measured"]["unknown_model_gpus_max"] == 1
    assert odd["measured"]["samples_with_unknown_model"] == 1
    uncapped = [pods_sample(T0, [pod(FOREIGN, gpus=1, model="A100")])]
    assert ocp_stress.p2_criterion(uncapped, {"H100": 2})["pass"] is False
    # ...and an unknown one alone does not exercise a drill's P2.
    assert ocp_stress.p2_criterion(stray, {"H100": 2}, require_gpu=True)["pass"] is False
    assert ocp_stress.p2_criterion([], {"H100": 2})["pass"] is False, "no samples, no pass"
    # A drill whose samples never saw a GPU in use did not exercise P2 (I4).
    idle = [pods_sample(T0, [pod(a, gpus=0)])]
    assert ocp_stress.p2_criterion(idle, {"H100": 2})["pass"] is True
    vacuous = ocp_stress.p2_criterion(idle, {"H100": 2}, require_gpu=True)
    assert vacuous["pass"] is False and "not_exercised" in vacuous["measured"]
    assert ocp_stress.p2_criterion(under, {"H100": 2}, require_gpu=True)["pass"] is True


def gpu_pod(job: str, *, products: list[str] | None = None, selector: str | None = None,
            gpus: int = 1, phase: str = "Running") -> dict[str, Any]:
    """A lab GPU pod as `kubectl get pods -o json` lists it."""
    spec: dict[str, Any] = {"containers": [{"resources": {"requests": {"nvidia.com/gpu": str(gpus)}}}]}
    if products is not None:
        spec["affinity"] = {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {
            "nodeSelectorTerms": [{"matchExpressions": [
                {"key": "nvidia.com/gpu.product", "operator": "In", "values": products}]}]}}}
    if selector is not None:
        spec["nodeSelector"] = {"nvidia.com/gpu.product": selector}
    return {"kind": "Pod", "metadata": {"labels": {
        "app.kubernetes.io/managed-by": "laboratory", "lab-job-id": job, "lab-segment": "1"}},
        "spec": spec, "status": {"phase": phase}}


def test_p2_reads_every_gpu_pods_model_from_its_spec() -> None:
    """P2: other people's lab GPU pods used to count as model `?` -- a breach. Each is read from
    its node affinity or nodeSelector as the controller made it (tests/fakes/ocp_sim.py's
    _gpu_of): a family's products, a raw label, or values one of this runner's own pods with a
    known model carries (an override's); only what none of these reads is unknown."""
    from lab.openshift.gpus import FAMILY_PRODUCTS

    mine, a, b, c, d = ("20261203-170000-aaaaaa", "20261203-170001-bbbbbb",
                        "20261203-170002-cccccc", "20261203-170003-dddddd", FOREIGN)
    custom = ["NVIDIA-H100-80GB-HBM3-SHARED"]
    view = ocp_stress.reduce_objects([
        gpu_pod(mine, products=custom),
        gpu_pod(a, products=list(FAMILY_PRODUCTS["H100"])),
        gpu_pod(b, selector="NVIDIA-RTX-A6000"),
        gpu_pod(c, products=custom),
        gpu_pod(d)], {mine: "H100"})
    assert [p["model"] for p in view["pods"]] == ["H100", "H100", "NVIDIA-RTX-A6000", "H100", "?"]
    sample = {"kind": "pods", "t": T0.isoformat(), **view}
    crit = ocp_stress.p2_criterion([sample], {"H100": 3, "NVIDIA-RTX-A6000": 1})
    assert crit["pass"] is True and crit["measured"]["max_in_use"] == {
        "H100": 3, "NVIDIA-RTX-A6000": 1}
    assert crit["measured"]["unknown_model_gpus_max"] == 1
    # A teammate's H100 pod counts under H100: over the cap is still a breach.
    assert ocp_stress.p2_criterion([sample], {"H100": 2, "NVIDIA-RTX-A6000": 1})["pass"] is False


def test_runner_family_table_is_lab_s() -> None:
    from lab.openshift.gpus import FAMILY_PRODUCTS

    assert ocp_stress.FAMILY_PRODUCTS == FAMILY_PRODUCTS


def test_report_has_no_hosts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    d = tmp_path / "s1-queue-scale"
    d.mkdir()
    (d / "samples.jsonl").write_text(json.dumps(
        {"kind": "health", "t": T0.isoformat(), "api": f"https://{HOST}", "ns": NAMESPACE}) + "\n")
    (d / "summary.json").write_text(json.dumps({
        "scenario": "s1-queue-scale",
        "criteria": [
            {"id": "P5", "pass": True, "measured": {"p95_tick_s": 1.5, "note": f"via {HOST}"},
             "threshold": "p95 <= 10 s"},
            {"id": "P6", "pass": False, "measured": f"lab status from {NAMESPACE} on 10.1.2.3",
             "threshold": "<= 5 s"}],
        "notes": {"server": f"https://{HOST}/apis", "user": USER}}))
    clock = Clock()
    world = FakeWorld(clock)
    assert run_main(["--context", "ctx", "--out", str(tmp_path), "report"], world, clock) == 0
    text = capsys.readouterr().out + (tmp_path / "report.md").read_text()
    assert "s1-queue-scale" in text and "P5" in text and "P6" in text
    for leak in ("example.test", "c1-example", NAMESPACE, "alice", "10.1.2.3", "6443"):
        assert leak not in text, leak
    assert not [c for c, _ in world.calls if c[0] == "kubectl" and c[1:3] != ["config", "view"]]


def test_p1_lateness_excused_only_in_an_outage_we_caused() -> None:
    close, grace = T0 + timedelta(hours=1), 120
    cutoff = close - timedelta(seconds=grace)
    j = "20261203-170000-aaaaaa"
    samples = [pods_sample(cutoff - timedelta(seconds=4), [pod(j)], [seg_job(j)]),
               pods_sample(cutoff + timedelta(seconds=95), [], [])]
    samples += [pods_sample(close + timedelta(seconds=s), []) for s in (1, 30, 59)]
    assert ocp_stress.p1_criterion(samples, [(close, grace)])["pass"] is False  # 95 s late
    outage = [(cutoff - timedelta(seconds=20), cutoff + timedelta(minutes=5))]
    ok = ocp_stress.p1_criterion(samples, [(close, grace)], excused=outage)
    row = ok["measured"]["closes"][0]
    assert ok["pass"] is True and row["lateness_excused"] is True
    # R14: measured, not judged -- and the summary shows both halves.
    assert row["lateness_judged"] is False and row["lateness_s"] == {f"{j}/s1": 95.0}
    assert row["pods_at_close"] == 0
    assert ok["measured"]["max_lateness_s"] is None
    assert ok["measured"]["max_lateness_s_unjudged"] == 95.0
    # ...but never the pods at the close.
    stuck = samples[:2] + [pods_sample(close + timedelta(seconds=1), [pod(j)])]
    assert ocp_stress.p1_criterion(stuck, [(close, grace)], excused=outage)["pass"] is False


def _p1_world(jobs_later: list[tuple[float, list[dict[str, Any]], list[dict[str, Any]]]],
              live: list[str], with_pod: frozenset[str] = frozenset()
              ) -> tuple[list[dict[str, Any]], list[tuple[datetime, int]]]:
    """Samples for one close: ``live`` Jobs unfinished at the cutoff (``with_pod`` also have a
    Running pod), then (seconds past cutoff, pods, jobs) samples, then a clean minute after."""
    close, grace = T0 + timedelta(hours=1), 120
    cutoff = close - timedelta(seconds=grace)
    samples = [pods_sample(cutoff - timedelta(seconds=2),
                           [pod(j) for j in live if j in with_pod], [seg_job(j) for j in live])]
    samples += [pods_sample(cutoff + timedelta(seconds=s), p, j) for s, p, j in jobs_later]
    samples += [pods_sample(close + timedelta(seconds=s), []) for s in (1, 30, 59)]
    return samples, [(close, grace)]


def _finished(job: str) -> dict[str, Any]:
    return {**seg_job(job), "finished": True}


def test_p1_does_not_judge_the_delete_of_a_job_that_ended_on_its_own() -> None:
    """R30 (S3 soak): a Job whose own deadline ended it holds nothing; the controller keeps it
    for RECORD_GRACE_S, so its delete 120 s later is by design and not judged."""
    ran = "20261203-170000-aaaaaa"
    quota = [f"20261203-17000{i}-bbbbbb" for i in range(4)]
    samples, closes = _p1_world(
        [(0.1, [pod(ran)], [seg_job(ran), *map(_finished, quota)]),
         (29.0, [], [*map(_finished, quota)]),
         (120.2, [], [])], [ran, *quota], frozenset({ran}))
    res = ocp_stress.p1_criterion(samples, closes)
    row = res["measured"]["closes"][0]
    assert res["pass"] is True, res
    assert row["ended_on_own"] == {f"{j}/s1": 0.1 for j in quota}
    assert set(row["lateness_s"]) == {f"{ran}/s1", *(f"{j}/s1" for j in quota)}
    assert [row["lateness_s"][f"{j}/s1"] for j in quota] == [120.2] * 4
    assert row["lateness_s"][f"{ran}/s1"] == 29.0
    assert res["measured"]["max_lateness_s"] == 29.0  # judged segments only


def test_p1_judges_a_finished_job_whose_pod_is_still_holding() -> None:
    j = "20261203-170000-aaaaaa"
    saving = {**pod(j), "deleting": True}
    samples, closes = _p1_world(
        [(0.1, [saving], [_finished(j)]), (50, [saving], [_finished(j)]), (95, [], [])],
        [j], frozenset({j}))
    res = ocp_stress.p1_criterion(samples, closes)
    row = res["measured"]["closes"][0]
    assert res["pass"] is False and row["ended_on_own"] == {}
    assert row["lateness_s"] == {f"{j}/s1": 95.0} and res["measured"]["max_lateness_s"] == 95.0


def test_p1_judges_an_unfinished_podless_job_deleted_late() -> None:
    j = "20261203-170000-aaaaaa"  # quota-blocked, still unfinished: the controller was late
    samples, closes = _p1_world([(60, [], [seg_job(j)]), (95, [], [])], [j])
    res = ocp_stress.p1_criterion(samples, closes)
    assert res["pass"] is False
    assert res["measured"]["closes"][0]["ended_on_own"] == {}
    assert res["measured"]["max_lateness_s"] == 95.0


def test_p1_a_job_with_a_succeeded_pod_ended_on_its_own() -> None:
    j = "20261203-170000-aaaaaa"
    done = pod(j, phase="Succeeded")
    samples, closes = _p1_world(
        [(3, [done], [_finished(j)]), (95, [], [])], [j], frozenset({j}))
    res = ocp_stress.p1_criterion(samples, closes)
    row = res["measured"]["closes"][0]
    assert res["pass"] is True and row["ended_on_own"] == {f"{j}/s1": 3.0}
    assert row["lateness_s"] == {f"{j}/s1": 95.0} and res["measured"]["max_lateness_s"] is None


def test_resume_points_from_the_fixtures_logs() -> None:
    counter = ("start at i=0 resume=False\nstop requested at i=137; saved\n[lab-wrapper] x\n"
               "start at i=137 resume=True\ndone i=1200\n")
    segs = ocp_stress.resume_points(counter)
    assert [(s["start"], s["saved"]) for s in segs] == [(0, 137), (137, None)]
    assert ocp_stress.resume_ok(segs, 1) == (True, None)
    lost = "start at i=0 resume=False\nstop requested at i=137; saved\nstart at i=0 resume=True\n"
    assert ocp_stress.resume_ok(ocp_stress.resume_points(lost), 1)[0] is False
    gpu = ("gpu_train start step=0 resume=False\ngpu_train saved step=200 in 1.0 s\n"
           "gpu_train saved step=400 in 1.0 s\ngpu_train start step=400 resume=True\n")
    assert ocp_stress.resume_ok(ocp_stress.resume_points(gpu), 2) == (True, None)
    assert ocp_stress.resume_ok(ocp_stress.resume_points(gpu)[:1], 2)[0] is False


def test_busy_findings_tell_ours_from_foreign() -> None:
    mine = "20261203-170000-aaaaaa"

    def obj(kind: str, job: str, **status: Any) -> dict[str, Any]:
        return {"kind": kind, "metadata": {"labels": {
            "app.kubernetes.io/managed-by": "laboratory", "lab-job-id": job}}, "status": status}

    done_job = obj("Job", mine, conditions=[{"type": "Complete", "status": "True"}])
    assert ocp_stress.busy_findings(
        [{"job_id": mine, "state": "succeeded"}],
        [done_job, obj("Pod", mine, phase="Succeeded"),
         {"kind": "Pod", "metadata": {"labels": {"app": "lab-controller"}}}], {mine}) == []
    found = ocp_stress.busy_findings(
        [{"job_id": mine, "state": "paused"}],
        [obj("Job", FOREIGN, conditions=[{"type": "Complete", "status": "True"}]),
         obj("Pod", mine, phase="Running")], {mine})
    assert len(found) == 3 and any(FOREIGN in f for f in found)


def test_chaos_hits_two_close_cutoffs() -> None:
    import random

    start = T0
    cutoffs = [T0 + timedelta(minutes=23 + 40 * k) for k in range(9)]
    for seed in range(50):
        plan = ocp_stress.chaos_times(start, T0 + timedelta(hours=6), cutoffs,
                                      random.Random(seed))
        near = [t for t in plan for c in cutoffs if abs((t - c).total_seconds()) <= 60]
        assert len(near) >= 2, seed
        gaps = [(b - a).total_seconds() / 60 for a, b in zip([start, *plan], plan)]
        assert len(plan) >= 5 and 30 - 1e-9 <= min(gaps) and max(gaps) <= 60 + 1e-9, (seed, gaps)


def test_scrub_redacts_a_short_namespace_user_and_context() -> None:
    """m-5.1: terms under 3 characters were dropped, so a namespace `ml` survived every file."""
    t = ocp_stress.Target("ml", "ds", HOST, "me")
    terms = ocp_stress.private_terms(t)
    assert {"ml", "ds", "me"} <= set(terms)
    text = ocp_stress.scrub("namespace ds, context ml, user me; html and dsl stay", terms)
    assert text == ("namespace <redacted>, context <redacted>, user <redacted>; html and dsl "
                    "stay")


def test_scrub_never_takes_a_port_for_a_name() -> None:
    """An all-digit part of the context (its API port) is not a term: `0.443` in a measured
    value used to come out as `0.<redacted>`. The host as a whole is still redacted."""
    t = ocp_stress.Target("default/api-c1-example-test:443/kube:admin", NAMESPACE,
                          "api.c1.example.test:443", "kube:admin/api-c1-example-test:443")
    terms = ocp_stress.private_terms(t)
    assert not [x for x in terms if x.isdigit()], terms
    text = ocp_stress.scrub("p95 0.443 s, 6443 ms; via api-c1-example-test", terms)
    assert "0.443" in text and "6443" in text and "api-c1-example-test" not in text


def test_lab_names_keep_a_context_named_like_their_prefix() -> None:
    """m-6.1: with context `ocp`, preflight's doctor checks came out as `<redacted>_controller`.
    lab's own snake_case names (dict keys, and the report's last pass) keep a term glued into
    them; the term standing alone is still redacted, in keys and values alike."""
    terms = ocp_stress.private_terms(ocp_stress.Target("ocp", NAMESPACE, HOST, "ocp-admin"))
    out = ocp_stress.clean({"ocp_controller": "ok", "ocp": "ocp", "note": "context ocp",
                            "checks": [{"ocp_quota": "warn"}]}, terms)
    assert out == {"ocp_controller": "ok", "<redacted>": "<redacted>",
                   "note": "context <redacted>", "checks": [{"ocp_quota": "warn"}]}


def test_report_keeps_lab_names_and_still_scrubs(tmp_path: Path) -> None:
    d = tmp_path / "preflight"
    d.mkdir()
    (d / "summary.json").write_text(json.dumps({"criteria": [
        {"id": "doctor_ok", "pass": True, "measured": {"ocp_controller": "ok"},
         "threshold": "no failing check"}], "notes": {"via": "ctx ocp"}}))
    terms = ocp_stress.private_terms(ocp_stress.Target("ocp", NAMESPACE, HOST, "ocp-admin"))
    text = ocp_stress.render_report(tmp_path, terms)
    assert '"ocp_controller":"ok"' in text and "ctx <redacted>" in text


def test_scrub_keeps_file_names_and_versions() -> None:
    text = ocp_stress.scrub("laboratory-0.13.0-py3-none-any.whl results.csv lab 0.13.0 via "
                            "api.c1.example.test:6443 and 10.0.0.7", ["alice-dev"])
    assert "laboratory-0.13.0-py3-none-any.whl" in text and "0.13.0" in text
    assert "example.test" not in text and "10.0.0.7" not in text


# ---------------------------------------------------------------- fix round 1


def s1_argv(tmp_path: Path) -> list[str]:
    return ["--context", "ctx", "--out", str(tmp_path), "--manage-schedule", "s1-queue-scale"]


def assert_restored(world: FakeWorld) -> None:
    writes = world.schedule_writes()
    assert writes and writes[-1][5:8] == ["replace", "-f", "-"], writes[-1:]
    assert world.schedule is not None and world.schedule["data"] == SCHEDULE["data"]


def test_interrupt_while_stopping_samplers_still_restores(tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """I1: the reviewer's probe -- a Ctrl-C while the samplers stop used to skip cleanup and
    the restore (rc 130, last write `window set`)."""
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, interrupt_on=lambda c: c[4:5] == ["submit"])
    real_stop = ocp_stress.Every.stop
    hit: list[int] = []

    def stop(self: Any) -> None:
        real_stop(self)
        if not hit:
            hit.append(1)
            raise KeyboardInterrupt

    monkeypatch.setattr(ocp_stress.Every, "stop", stop)
    assert run_main(s1_argv(tmp_path), world, clock) == 130
    assert hit and world.schedule_writes()[0][4:7] == ["openshift", "window", "set"]
    assert_restored(world)
    assert not (tmp_path / "s1-queue-scale" / ocp_stress.PENDING).exists()


def test_interrupt_during_cleanup_still_restores(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, interrupt_on=lambda c: c[4:6] == ["openshift", "gc"])
    assert run_main(s1_argv(tmp_path), world, clock) == 130
    assert len(world.submitted) == 300, "the body ran to its end; cleanup was interrupted"
    assert_restored(world)
    summary = json.loads((tmp_path / "s1-queue-scale" / "summary.json").read_text())
    ids = {c["id"]: c["pass"] for c in summary["criteria"]}
    assert ids["completed"] is False and ids["schedule_restored"] is True


def test_failed_restore_fails_and_exits_4(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, replace_rc=1)
    rc = run_main(s1_argv(tmp_path), world, clock)
    assert rc == ocp_stress.NOT_RESTORED == 4
    replaces = [c for c, _ in world.calls if c[5:8] == ["replace", "-f", "-"]]
    assert len(replaces) == ocp_stress.RESTORE_ATTEMPTS, "the restore is retried"
    summary = json.loads((tmp_path / "s1-queue-scale" / "summary.json").read_text())
    [restored] = [c for c in summary["criteria"] if c["id"] == "schedule_restored"]
    assert restored["pass"] is False and restored["measured"]["attempts"] == 5
    # The backup it names stays, marked unconfirmed, and the next run will not clobber it.
    d = tmp_path / "s1-queue-scale"
    assert (d / ocp_stress.PENDING).exists()
    assert json.loads((d / "schedule-backup.json").read_text())["data"] == SCHEDULE["data"]


def test_unconfirmed_backup_is_not_clobbered(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path)
    d = tmp_path / "s2-open-storm"
    d.mkdir()
    (d / "schedule-backup.json").write_text('{"sentinel": 1}\n')
    (d / ocp_stress.PENDING).write_text("x\n")
    world = FakeWorld(clock, schedule=SCHEDULE)
    assert run_main(s1_argv(tmp_path), world, clock) == 3
    assert (d / "schedule-backup.json").read_text() == '{"sentinel": 1}\n'
    assert world.schedule_writes() == [] and world.submitted == []
    assert not (tmp_path / "s1-queue-scale" / "schedule-backup.json").exists()
    # preflight will not take the "original" snapshot over it either.
    assert run_main(["--context", "ctx", "--out", str(tmp_path), "preflight"], world, clock) == 1
    pre = json.loads((tmp_path / "preflight" / "summary.json").read_text())
    assert [c["pass"] for c in pre["criteria"] if c["id"] == "schedule_backed_up"] == [False]
    assert not (tmp_path / "schedule-backup.json").exists()


@pytest.mark.parametrize("trouble", ["exec_fails", "no_jobs_dir", "unreadable_entry",
                                     "spec_without_state"])
def test_unreadable_namespace_exits_3(trouble: str, tmp_path: Path) -> None:
    """I2: the busy check fails closed."""
    clock = Clock()
    project(tmp_path)
    listing: dict[str, Any] = {"jobs_root": True, "volume_proven": True, "records": [],
                               "unreadable": []}
    if trouble == "no_jobs_dir":
        listing.update(jobs_root=False, volume_proven=False)
    elif trouble == "unreadable_entry":
        listing["unreadable"] = [{"job_id": FOREIGN, "why": "PermissionError"}]
    elif trouble == "spec_without_state":
        listing["unreadable"] = [{"job_id": FOREIGN, "why": "spec.json without state.json"}]
    world = FakeWorld(clock, schedule=SCHEDULE, listing=listing,
                      records_fail=(lambda: True) if trouble == "exec_fails" else None)
    assert run_main(s1_argv(tmp_path), world, clock) == 3
    assert world.schedule_writes() == [] and world.submitted == []
    # A fresh volume (proven mounted, no jobs/ yet) is not busy.
    if trouble == "no_jobs_dir":
        listing["volume_proven"] = True
        assert ocp_stress.busy_findings(listing["records"], [], set(),
                                        listing["unreadable"]) == []


def test_records_snippet_is_fail_closed(tmp_path: Path) -> None:
    """RECORDS_PY itself, run here against a fake volume (it is stdlib and path-literal)."""
    code = ocp_stress.RECORDS_PY.replace('"/lab-data"', repr(str(tmp_path)))
    code = code.replace('"/lab-data/jobs"', repr(str(tmp_path / "jobs")))
    jobs = tmp_path / "jobs"

    def run() -> dict[str, Any]:
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            exec(code, {})  # noqa: S102 -- our own snippet
        return json.loads(buf.getvalue())

    assert run()["jobs_root"] is False and run()["volume_proven"] is False  # not a mount point
    ok, torn, mid, bundle = (jobs / FOREIGN, jobs / "20261203-101501-abc124",
                             jobs / "20261203-101502-abc125", jobs / "20261203-101503-abc126")
    for d in (ok, torn, mid, bundle):
        d.mkdir(parents=True)
    (ok / "state.json").write_text(json.dumps({"job_id": FOREIGN, "state": "paused"}))
    (torn / "state.json").write_text("{not json")
    (mid / "spec.json").write_text("{}")
    (bundle / "code.tar.gz").write_bytes(b"x")
    (jobs / "not-a-job").mkdir()
    out = run()
    assert [r["job_id"] for r in out["records"]] == [FOREIGN]
    assert sorted(u["why"] for u in out["unreadable"]) == ["JSONDecodeError",
                                                          "spec.json without state.json"]


def test_p6_counts_only_answered_calls() -> None:
    """I3: a fast call that failed is not a pass."""
    good = {"status": [(1.0, True)] * 10, "list": [(0.5, True)] * 10, "wait": [(20.0, True)]}
    assert ocp_stress.p6_criterion(good, 300)["pass"] is True
    for op in ("status", "list", "wait"):
        bad = {**good, op: [*good[op][:-1], (0.1, False)]}
        crit = ocp_stress.p6_criterion(bad, 300)
        assert crit["pass"] is False and crit["measured"][
            "wait_refresh" if op == "wait" else op]["failed"] == 1


def test_drill_budgets_fit_r13() -> None:
    """R13 + m-5.7: H3 C x 75, H4 60, H5 30 GPU-min -- worst cases at the cluster's grace, with
    each job's 30 s kill-after counted and a margin left (strictly under the budget)."""
    for c in (1, 2, 4):
        h3 = ocp_stress.drill_budget("h3-close-drill", 600, c)
        assert h3["worst_gpu_min"] == 73 * c < h3["budget_gpu_min"] == 75 * c
    h4 = ocp_stress.drill_budget("h4-ddp", 600)
    assert h4["worst_gpu_min"] == 59 < 60 and h4["lead_min"] == 22
    assert ocp_stress.drill_budget("h4-ddp", 660)["worst_gpu_min"] > 60  # refused at 11 min
    assert ocp_stress.drill_budget("h5-uncooperative", 600)["worst_gpu_min"] == 26.5
    assert ocp_stress.drill_budget("h5-uncooperative", 14 * 60)["worst_gpu_min"] == 30.5
    assert ocp_stress.drill_budget("h1-ckpt", 600)["worst_gpu_min"] == 0
    slow = ocp_stress.drill_budget("h4-ddp", 600, setup=(5.0, 1.5))
    assert slow["worst_gpu_min"] == 64 and slow["setup_min"] == [5.0, 1.5]


def test_kill_after_is_the_wrappers() -> None:
    from lab.openshift.wrapper import TIMEOUT_KILL_AFTER_S

    assert ocp_stress.KILL_AFTER_MIN * 60 == TIMEOUT_KILL_AFTER_S


def drill_window(caps: dict[str, int], grace_s: int = 600) -> dict[str, Any]:
    close = T0 + timedelta(hours=2)
    open2 = close + timedelta(hours=12)
    return {"open1": T0 - timedelta(hours=1), "close": close, "open2": open2,
            "close2": open2 + timedelta(hours=8), "caps": caps, "grace_s": grace_s}


def test_h3_sizes_timeouts_and_expires_to_the_budget(tmp_path: Path,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    """I7: the oldest C may run 45 + 10 min, the younger C 10; all expire 40 min into the next
    window -- so a dead runner cannot spend more than C x 75 GPU-min. Budget printed first."""
    clock = Clock()
    project(tmp_path, torch=True)
    w = drill_window({"H100": 2})
    world = FakeWorld(clock, schedule=SCHEDULE, window=w)
    run_main(["--context", "ctx", "--out", str(tmp_path), "--gpu-model", "H100", "--cap", "2",
              "h3-close-drill"], world, clock)
    subs = [c for c, _ in world.calls if c[4:5] == ["submit"]]
    assert len(subs) == 4
    timeouts = [c[c.index("--timeout") + 1] for c in subs]
    expires = {c[c.index("--expires") + 1] for c in subs}
    assert timeouts == ["55m", "55m", "10m", "10m"]
    assert expires == {(w["open2"] + timedelta(minutes=40)).isoformat()}
    assert all(c[c.index("--accelerators") + 1] == "H100:1" for c in subs)
    err = capsys.readouterr().err
    assert "worst case 146 GPU-min" in err and "budget 150" in err
    assert err.index("worst case") < err.index("waiting")  # printed before it acts
    assert world.schedule_writes() == []


def test_h4_refuses_a_grace_its_budget_cannot_fit(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path, torch=True)
    world = FakeWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 2}, grace_s=900))
    assert run_main(["--context", "ctx", "--out", str(tmp_path), "--gpu-model", "H100",
                     "h4-ddp"], world, clock) == 3
    assert world.submitted == []


def test_aborted_drill_still_writes_its_summary(tmp_path: Path) -> None:
    """I6: reads that keep failing at close + 90 s end the drill, but its samples are judged
    (P1, P2) and the summary carries the error."""
    clock = Clock()
    project(tmp_path, torch=True)
    w = drill_window({"H100": 2})
    world = FakeWorld(clock, schedule=SCHEDULE, window=w,
                      records_fail=lambda: clock.now() > w["close"])
    rc = run_main(["--context", "ctx", "--out", str(tmp_path), "--gpu-model", "H100", "--cap",
                   "2", "h3-close-drill"], world, clock)
    assert rc == 1
    reads = [c for c, _ in world.calls if c[5:6] == ["exec"] and "state.json" in c[-1]]
    assert len(reads) >= ocp_stress.READ_ATTEMPTS, "the read was retried"
    summary = json.loads((tmp_path / "h3-close-drill" / "summary.json").read_text())
    ids = [c["id"] for c in summary["criteria"]]
    assert "P2" in ids and ids[-1] == "completed"
    [done] = [c for c in summary["criteria"] if c["id"] == "completed"]
    assert done["pass"] is False and "reading the job records" in done["measured"]
    assert summary["notes"]["gpu_budget"]["worst_gpu_min"] == 146.0


def h4_argv(tmp_path: Path, *extra: str) -> list[str]:
    return ["--context", "ctx", "--out", str(tmp_path), "--gpu-model", "H100", *extra, "h4-ddp"]


def test_a_drill_at_exactly_its_budget_is_refused(tmp_path: Path) -> None:
    """m-5.7: H5 at a 13.5-min grace is 25.5 + 4 + 0.5 = 30 GPU-min, the whole budget: no margin
    for what the formula does not count, so it is refused, not run."""
    clock = Clock()
    project(tmp_path, torch=True)
    world = FakeWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 1}, grace_s=810))
    assert run_main(["--context", "ctx", "--out", str(tmp_path), "--gpu-model", "H100",
                     "h5-uncooperative"], world, clock) == 3
    assert world.submitted == []


def test_drill_setup_minutes_come_from_h2_or_the_flag(tmp_path: Path,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    """m-5.7: the setup minutes default to H2's measured cold and warm starts when
    DIR/h2-cold-start/summary.json exists (else the planning 3+1), --setup-min overrides both,
    and the budget line says which it used."""
    project(tmp_path, torch=True)

    def h4(*extra: str) -> tuple[int, FakeWorld]:
        clock = Clock()
        world = FakeWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 2}))
        return run_main(h4_argv(tmp_path, *extra), world, clock), world

    rc, world = h4()
    err = capsys.readouterr().err
    assert "setup assumed 3+1 min per job (planning default" in err and "30 s kill-after" in err
    assert "worst case 59 GPU-min" in err and len(world.submitted) == 1

    h2 = tmp_path / "h2-cold-start"
    h2.mkdir()
    (h2 / "summary.json").write_text(json.dumps({"criteria": [
        {"id": "H2-cold", "pass": True, "measured": {"to_first_line_s": 300.0}},
        {"id": "H2-warm", "pass": True, "measured": {"to_first_line_s": 85.0}}]}))
    rc, world = h4()
    err = capsys.readouterr().err
    assert rc == 3 and world.submitted == [], "H2 measured 5 + 1.5 min: 64 GPU-min > 60"
    assert "setup assumed 5+1.5 min per job (measured by H2, DIR/h2-cold-start/summary.json)" \
        in err

    rc, world = h4("--setup-min", "2,0.5")
    err = capsys.readouterr().err
    assert "setup assumed 2+0.5 min per job (--setup-min)" in err and len(world.submitted) == 1
    summary = json.loads((tmp_path / "h4-ddp" / "summary.json").read_text())
    assert summary["notes"]["gpu_budget"]["setup_min"] == [2.0, 0.5]
    assert summary["notes"]["gpu_budget"]["setup_source"] == "--setup-min"

    (h2 / "summary.json").write_text(json.dumps({"criteria": [
        {"id": "H2-cold", "pass": False, "measured": None}]}))
    rc, world = h4()
    assert "planning default: DIR/h2-cold-start/summary.json has no usable H2 measurement" in \
        capsys.readouterr().err
    with pytest.raises(SystemExit):
        ocp_stress.parse_args(h4_argv(tmp_path, "--setup-min", "3"))


def test_h3_oldest_first_is_judged_before_the_oldest_jobs_timeouts() -> None:
    """m-5.8: the oldest C's 55-min cap can end them 15-25 min into the next window, and the
    younger C then take the GPUs -- the queue working, not a breach. Oldest-first is judged only
    from samples before any oldest job can reach its timeout (H3_RESUME_MIN into the window)."""
    open2 = T0
    old = ["20261203-170000-aaaaaa", "20261203-170001-bbbbbb"]
    young = ["20261203-170002-cccccc", "20261203-170003-dddddd"]

    def gpu_pods(jobs: list[str]) -> list[dict[str, Any]]:
        return [pod(j, gpus=1, model="H100") for j in jobs]

    samples = [pods_sample(open2 + timedelta(minutes=1), gpu_pods(old)),
               pods_sample(open2 + timedelta(minutes=20), gpu_pods(young))]
    ok = ocp_stress.h3_oldest_first(samples, open2, old, 2)
    assert ok["id"] == "H3-oldest-first" and ok["pass"] is True, ok
    assert ok["measured"]["first_with_gpus"] == old
    early = [pods_sample(open2 + timedelta(minutes=2), gpu_pods([old[0], young[0]]))]
    assert ocp_stress.h3_oldest_first(early, open2, old, 2)["pass"] is False
    assert ocp_stress.h3_oldest_first(samples[1:], open2, old, 2)["pass"] is False  # unseen
    assert ocp_stress.h3_oldest_first(samples, None, old, 2)["pass"] is False


def make_cx(tmp_path: Path, world: FakeWorld, clock: Clock, scenario: str) -> Any:
    args = ocp_stress.parse_args(["--context", "ctx", "--out", str(tmp_path), "--gpu-model",
                                  "H100", scenario])
    target = ocp_stress.resolve_target(world, "ctx")
    return ocp_stress.Ctx(args, target, world, clock.now, clock.sleep)


def test_h5_scale_back_is_retried_and_a_failure_is_loud(tmp_path: Path,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    """I5: putting the controller's replicas back retries, reads back, and a failure is a FAIL
    safety criterion (exit 4) with the command to run by hand."""
    clock = Clock()
    world = FakeWorld(clock)
    world.replicas = "0"
    cx = make_cx(tmp_path, world, clock, "h5-uncooperative")
    ocp_stress.scale_back(cx, "1")
    assert cx.safety["controller_restored"]["pass"] is True and world.replicas == "1"

    world2 = FakeWorld(clock, scale_rc=1)
    world2.replicas = "0"
    cx2 = make_cx(tmp_path / "b", world2, clock, "h5-uncooperative")
    ocp_stress.scale_back(cx2, "1")
    crit = cx2.safety["controller_restored"]
    assert crit["pass"] is False and crit["measured"]["attempts"] == ocp_stress.RESTORE_ATTEMPTS
    assert "THE CONTROLLER IS STILL SCALED DOWN" in capsys.readouterr().err
    assert cx2.finish([ocp_stress.criterion("x", True, 1, 1)]) == 4


# ---------------------------------------------------------------- fix round 2: real signals
#
# Real signals, sent synchronously: os.kill(os.getpid(), ...) from inside the fake at a chosen
# main-thread call; CPython runs the handler on the main thread before that call returns. The
# contract values are literals here on purpose (exit 4, five restore attempts, the marker's
# name): they are what an operator reads, and the pre-round-1 runner lacked the constants.


class SignalLeaked(BaseException):
    """A SIGTERM/SIGHUP reached the test's own guard: the runner did not handle it."""


def handlers() -> dict[str, Any]:
    return {s.name: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}


@pytest.fixture
def guarded() -> Iterator[None]:
    """SIGTERM/SIGHUP that reach the process unhandled raise SignalLeaked instead of killing
    pytest; the handlers in force before are put back after."""

    def leak(signum: int, frame: Any) -> None:
        raise SignalLeaked(signal.Signals(signum).name)

    old = {sig: signal.signal(sig, leak) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


class SignalWorld(FakeWorld):
    """A FakeWorld that sends real signals to this process at the ``nth`` call ``match`` picks
    (before answering it, or ``after``), noting which of SIGINT/SIGTERM/SIGHUP were ignored."""

    def __init__(self, clock: Clock, *, match: Callable[[list[str]], bool], nth: int,
                 send: list[signal.Signals], after: bool = False, **kw: Any) -> None:
        super().__init__(clock, **kw)
        self.match, self.nth, self.send, self.after = match, nth, send, after
        self.hits = 0
        self.seen: list[dict[str, bool]] = []

    def __call__(self, cmd: list[str], **kw: Any) -> Any:
        if threading.current_thread() is not threading.main_thread() or not self.match(cmd):
            return super().__call__(cmd, **kw)
        self.hits += 1
        fire = self.hits == self.nth
        if fire and not self.after:
            self.fire()
        out = super().__call__(cmd, **kw)
        if fire and self.after:
            self.fire()
        return out

    def fire(self) -> None:
        self.seen.append({name: isinstance(h, ocp_stress._Held) for name, h in handlers().items()})
        for sig in self.send:
            os.kill(os.getpid(), sig)


def is_window_set(cmd: list[str]) -> bool:
    return cmd[4:7] == ["openshift", "window", "set"]


def is_replace(cmd: list[str]) -> bool:
    return cmd[:1] == ["kubectl"] and cmd[5:8] == ["replace", "-f", "-"]


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"])
def test_signal_mid_run_ends_through_cleanup_and_restore(sig: signal.Signals, tmp_path: Path,
                                                         guarded: None) -> None:
    """P1: a SIGTERM (or a closed terminal's SIGHUP) mid-run ends the run as Ctrl-C does:
    cleanup, the exact restore, an abort summary, exit 130 -- and main() hands the process its
    signal handlers back."""
    clock = Clock()
    project(tmp_path)
    world = SignalWorld(clock, match=is_window_set, nth=1, send=[sig], after=True,
                        schedule=SCHEDULE)
    before = handlers()
    assert run_main(s1_argv(tmp_path), world, clock) == 130
    assert handlers() == before
    assert world.hits == 1 and world.submitted == []
    assert_restored(world)
    d = tmp_path / "s1-queue-scale"
    assert not (d / "schedule-restore.pending").exists()
    summary = json.loads((d / "summary.json").read_text())
    assert {c["id"]: c["pass"] for c in summary["criteria"]} == {
        "completed": False, "schedule_restored": True}


def test_restore_holds_sigint_sigterm_sighup_then_ends_the_run(tmp_path: Path,
                                                               guarded: None) -> None:
    """P2, m-5.6: while the schedule is put back, SIGINT, SIGTERM and SIGHUP are held -- noted,
    not dropped. The three sent mid-replace do not cut the restore short; once it is confirmed the
    first is re-raised and the run ends as interrupted (130), the outcome already recorded."""
    clock = Clock()
    project(tmp_path)
    world = SignalWorld(clock, match=is_replace, nth=1,
                        send=[signal.SIGINT, signal.SIGTERM, signal.SIGHUP], schedule=SCHEDULE)
    before = handlers()
    rc = run_main(s1_argv(tmp_path), world, clock)
    assert world.seen == [{"SIGINT": True, "SIGTERM": True, "SIGHUP": True}]
    assert rc == 130, "the held signal ends the run after the restore, never silently dropped"
    assert handlers() == before
    assert world.hits == 1, "one replace: the restore was not cut short or repeated"
    assert_restored(world)
    summary = json.loads((tmp_path / "s1-queue-scale" / "summary.json").read_text())
    ids = {c["id"]: c["pass"] for c in summary["criteria"]}
    assert ids["schedule_restored"] is True and ids["completed"] is False


def test_sighup_during_a_failing_restore(tmp_path: Path, guarded: None) -> None:
    """P3: a SIGHUP during a restore that keeps failing changes nothing: every bounded attempt
    is made, the run exits 4, and the pending marker stays for whoever puts it back by hand."""
    clock = Clock()
    project(tmp_path)
    world = SignalWorld(clock, match=is_replace, nth=2, send=[signal.SIGHUP],
                        schedule=SCHEDULE, replace_rc=1)
    before = handlers()
    assert run_main(s1_argv(tmp_path), world, clock) == 4
    assert world.hits == 5, "five restore attempts, then it stops"
    assert world.seen == [{"SIGINT": True, "SIGTERM": True, "SIGHUP": True}]
    assert handlers() == before
    d = tmp_path / "s1-queue-scale"
    assert (d / "schedule-restore.pending").exists()
    summary = json.loads((d / "summary.json").read_text())
    [restored] = [c for c in summary["criteria"] if c["id"] == "schedule_restored"]
    assert restored["pass"] is False and restored["measured"]["attempts"] == 5
    # The held SIGHUP ended the run once the restore had given up: 4 outranks the 130.
    assert [c["pass"] for c in summary["criteria"] if c["id"] == "completed"] == [False]


def test_restore_outcome_survives_a_failing_samples_file(tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    """m-5.10: the safety outcome is recorded before anything that can fail after it -- an
    OSError writing its sample line used to lose the FAIL, the loud message and the exit 4."""
    clock = Clock()
    project(tmp_path)
    real = ocp_stress.Sink.write

    def write(self: Any, kind: str, **fields: Any) -> None:
        if kind == "schedule_restored":
            raise OSError(28, "No space left on device")
        real(self, kind, **fields)

    monkeypatch.setattr(ocp_stress.Sink, "write", write)
    world = FakeWorld(clock, schedule=SCHEDULE, replace_rc=1)
    assert run_main(s1_argv(tmp_path), world, clock) == 4
    summary = json.loads((tmp_path / "s1-queue-scale" / "summary.json").read_text())
    assert [c["pass"] for c in summary["criteria"] if c["id"] == "schedule_restored"] == [False]
    assert "SCHEDULE NOT RESTORED" in capsys.readouterr().err


def test_kubectl_runs_in_its_own_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """m-5.6: a terminal's Ctrl-C (or hang-up) goes to the foreground process group; kubectl is
    kept out of it so it cannot cut a restore's replace or scale short. lab stays in the group:
    an in-flight submit dies with the run."""
    import subprocess

    seen: list[tuple[str, bool]] = []

    def fake_run(cmd: list[str], **kw: Any) -> Any:
        seen.append((cmd[0], bool(kw.get("start_new_session"))))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ocp_stress.subprocess, "run", fake_run)
    ocp_stress.real_run(["kubectl", "--context", "ctx", "get", "pods"])
    ocp_stress.real_run(["uv", "run", "--no-sync", "lab", "submit"])
    assert seen == [("kubectl", True), ("uv", False)]


def test_masked_time_is_bounded_to_a_few_minutes(tmp_path: Path) -> None:
    """m-5.6: every kubectl call made while signals are held has a short timeout, so a restore
    that keeps failing holds them for minutes, not the ~31 (restore) or ~21 (scale-back) before."""
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, replace_rc=1)
    assert run_main(s1_argv(tmp_path), world, clock) == 4
    masked = [t for c, t in world.timeouts if c[:1] == ["kubectl"] and (
        c[5:8] == ["replace", "-f", "-"] or c[5:8] == ["get", "configmap", "lab-schedule"])]
    assert len(masked) == 6  # the backup's read (not masked), then five refused replaces
    assert all(t == ocp_stress.MASKED_KUBECTL_TIMEOUT_S for t in masked[1:])
    worst = ocp_stress.RESTORE_ATTEMPTS * 3 * ocp_stress.MASKED_KUBECTL_TIMEOUT_S + sum(
        ocp_stress.RESTORE_BACKOFF_S * k for k in range(1, ocp_stress.RESTORE_ATTEMPTS))
    assert worst <= 5 * 60
    world2 = FakeWorld(clock, scale_rc=1)
    cx = make_cx(tmp_path / "b", world2, clock, "h5-uncooperative")
    ocp_stress.scale_back(cx, "1")
    scales = [t for c, t in world2.timeouts if c[5:6] == ["scale"] or c[5:7] == [
        "get", "deploy/lab-controller"]]
    assert len(scales) == 5 and all(t == ocp_stress.MASKED_KUBECTL_TIMEOUT_S for t in scales)


def h5_argv(tmp_path: Path) -> list[str]:
    return ["--context", "ctx", "--out", str(tmp_path), "--gpu-model", "H100",
            "h5-uncooperative"]


def is_scale_back(cmd: list[str]) -> bool:
    return cmd[:1] == ["kubectl"] and cmd[5:6] == ["scale"] and cmd[-1] == "--replicas=1"


def test_h5_marks_the_scale_down_until_its_scale_back_is_confirmed(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """m-5.10: H5's scale-to-0 leaves a durable marker under DIR, like the schedule's pending
    file. A scale-back that never confirms keeps it, and every later run -- any scenario --
    refuses while it exists, naming the kubectl remedy. A confirmed one removes it."""
    clock = Clock()
    project(tmp_path, torch=True)
    world = FakeWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 1}), scale_rc=1)
    assert run_main(h5_argv(tmp_path), world, clock) == 4
    marker = tmp_path / ocp_stress.CONTROLLER_PENDING
    assert json.loads(marker.read_text())["replicas"] == "1"
    capsys.readouterr()
    for argv in (["preflight"], ["--manage-schedule", "s1-queue-scale"], ["report"],
                 ["--gpu-model", "H100", "h5-uncooperative"]):
        later = FakeWorld(clock, schedule=SCHEDULE)
        rc = run_main(["--context", "ctx", "--out", str(tmp_path), *argv], later, clock)
        assert rc == 3, argv
        assert [c for c, _ in later.calls if c[1:3] != ["config", "view"]] == [], argv
        err = capsys.readouterr().err
        assert (f"kubectl --context ctx -n {NAMESPACE} scale deploy/lab-controller "
                "--replicas=1") in err and str(marker) in err
    marker.unlink()  # the operator put it back by hand

    clock = Clock()  # the drill's window again
    ok = FakeWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 1}))
    assert run_main(h5_argv(tmp_path), ok, clock) != 4
    assert [c[-1] for c, _ in ok.calls if c[5:6] == ["scale"]] == ["--replicas=0",
                                                                   "--replicas=1"]
    assert not marker.exists(), "a confirmed scale-back removes the marker"


@pytest.mark.parametrize("scale_rc", [0, 1], ids=["scale-back-ok", "scale-back-fails"])
def test_signal_mid_scale_back_ends_the_run_after_it(scale_rc: int, tmp_path: Path,
                                                     guarded: None) -> None:
    """m-5.6/m-5.10: a SIGTERM while the controller's replicas are put back is held; the
    outcome is recorded inside the masked block, then the run ends: 130, or 4 if it failed."""
    clock = Clock()
    project(tmp_path, torch=True)
    world = SignalWorld(clock, match=is_scale_back, nth=1, send=[signal.SIGTERM],
                        schedule=SCHEDULE, window=drill_window({"H100": 1}))
    if scale_rc:
        real_kubectl = world.kubectl

        def kubectl(args: list[str], stdin: str | None) -> Any:
            if args[0] == "scale" and args[-1] == "--replicas=1":
                return ocp_stress.Result(1, "", "Error from server (Forbidden): scale denied")
            return real_kubectl(args, stdin)

        world.kubectl = kubectl  # type: ignore[method-assign]
    before = handlers()
    rc = run_main(h5_argv(tmp_path), world, clock)
    assert rc == (4 if scale_rc else 130)
    assert world.seen == [{"SIGINT": True, "SIGTERM": True, "SIGHUP": True}]
    assert handlers() == before
    summary = json.loads((tmp_path / "h5-uncooperative" / "summary.json").read_text())
    ids = {c["id"]: c["pass"] for c in summary["criteria"]}
    assert ids["controller_restored"] is (not scale_rc) and ids["completed"] is False
    assert (tmp_path / ocp_stress.CONTROLLER_PENDING).exists() is bool(scale_rc)


# ---------------------------------------------------------------- final fix wave: criteria


def test_s3_job_count_scales_with_soak_hours(tmp_path: Path) -> None:
    """FI-3 (R20): 20 jobs filled 6 h of windows; at 3 h they outran the capacity. The count is
    round(20 x hours / 6) in S3_MIX's proportions, every kind at least once."""
    from collections import Counter

    assert Counter(ocp_stress.s3_kinds(6)) == {"counter": 8, "ckpt_speed": 4, "ignore_term": 2,
                                               "oom": 2, "many_metrics": 2, "exit1": 2}
    assert Counter(ocp_stress.s3_kinds(3)) == {"counter": 4, "ckpt_speed": 2, "ignore_term": 1,
                                               "oom": 1, "many_metrics": 1, "exit1": 1}
    assert set(Counter(ocp_stress.s3_kinds(0.5)).values()) == {1}
    assert set(ocp_stress.s3_kinds(0.5)) == {k for k, _ in ocp_stress.S3_MIX}
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE)
    run_main(["--context", "ctx", "--out", str(tmp_path), "--manage-schedule", "--soak-hours",
              "3", "s3-chaos-soak"], world, clock)
    assert len(world.submitted) == 10
    summary = json.loads((tmp_path / "s3-chaos-soak" / "summary.json").read_text())
    ids = {c["id"]: c["pass"] for c in summary["criteria"]}
    assert ids["S3-submits"] is True and ids["all_jobs_finished"] is True


def test_s3_judges_ended_jobs_and_fails_on_unfinished(tmp_path: Path) -> None:
    """FI-3 (R20): a job the cleanup had to cancel at the soak's end is a capacity shortfall:
    P3 leaves it out (it did not end in a wrong state), and `all_jobs_finished` FAILs on it."""
    clock = Clock()
    ended, left = "20261203-170000-aaaaaa", "20261203-170001-bbbbbb"
    world = FakeWorld(clock, records=[
        {"job_id": ended, "state": "succeeded", "segments": 1, "end_reason": None,
         "gpu_release": [{"segment": 1, "outcome": "confirmed"}]},
        {"job_id": left, "state": "paused", "segments": 2, "end_reason": None,
         "gpu_release": [{"segment": 1, "outcome": "confirmed"}]}])
    cx = make_cx(tmp_path, world, clock, "s3-chaos-soak")
    cx.jobs = {ended: {"kind": "counter", "model": None, "order": 0},
               left: {"kind": "oom", "model": None, "order": 1}}
    ocp_stress.cleanup(cx, quick=False)
    assert [c[5] for c, _ in world.calls if c[4:5] == ["cancel"]] == [left]
    p3, finished = ocp_stress.ended_criteria(cx, ocp_stress.S3_EXPECT, frozenset())
    assert p3["id"] == "P3" and p3["pass"] is True and p3["measured"]["jobs"] == 1
    assert finished["id"] == "all_jobs_finished" and finished["pass"] is False
    assert finished["measured"]["unfinished_ids"] == [left]
    # Records that cannot be read at the end: nothing is left out, and the count is unknown.
    blind = FakeWorld(clock, records_fail=lambda: True)
    cx2 = make_cx(tmp_path / "b", blind, clock, "s3-chaos-soak")
    cx2.jobs = dict(cx.jobs)
    ocp_stress.cleanup(cx2, quick=False)
    p3b, finished_b = ocp_stress.ended_criteria(cx2, ocp_stress.S3_EXPECT, frozenset())
    assert p3b["measured"]["jobs"] == 2 and finished_b["pass"] is False
    assert finished_b["measured"]["unfinished"] is None


@pytest.mark.parametrize("scenario", ["s2-open-storm", "s3-chaos-soak"])
def test_storm_and_soak_need_every_submit_accepted(scenario: str, tmp_path: Path) -> None:
    """m-5.2: 10 accepted jobs out of 60 is not the storm S2 is judged as (nor S3's mix)."""
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, submit_ok=lambda n: n % 6 == 0)
    run_main(["--context", "ctx", "--out", str(tmp_path), "--manage-schedule", scenario],
             world, clock)
    summary = json.loads((tmp_path / scenario / "summary.json").read_text())
    [sub] = [c for c in summary["criteria"] if c["id"].endswith("-submits")]
    assert sub["id"] == ("S2-submits" if scenario == "s2-open-storm" else "S3-submits")
    assert sub["pass"] is False and sub["measured"]["failed"] > 0
    assert sub["measured"]["errors"] == ["exceeded quota: count/configmaps"]
    if scenario == "s2-open-storm":
        assert sub["measured"]["accepted"] == 10


class WaitWorld(FakeWorld):
    """S4's `lab wait`s block until the controller pod is deleted (a tunnel broken mid-wait),
    and may leave a job out of their view."""

    def __init__(self, clock: Clock, *, omit: bool = False, **kw: Any) -> None:
        super().__init__(clock, **kw)
        self.deleted = threading.Event()
        self.omit = omit

    def kubectl(self, args: list[str], stdin: str | None) -> Any:
        if args[:2] == ["delete", "pod"]:
            self.deleted.set()
        return super().kubectl(args, stdin)

    def lab(self, args: list[str]) -> Any:
        if args[0] == "wait" and "1200" in args:
            assert self.deleted.wait(timeout=20), "the controller pod was never deleted"
            ids = [a for a in args[1:] if a[:8].isdigit()][: -1 if self.omit else None]
            return ocp_stress.Result(0, json.dumps({
                "all_terminal": True, "failed_fast": False, "pending": [], "teardown_leaks": [],
                "teardown_unknown": [], "jobs": [{"job_id": j, "state": "succeeded"} for j in ids]}))
        return super().lab(args)


def s4(out: Path, world: FakeWorld) -> dict[str, Any]:
    """One S4 run in its own --out (two runs of a scenario in one second would share the
    ``.prev-<time>`` name its earlier output is kept under)."""
    project(out)
    clock = Clock()
    run_main(["--context", "ctx", "--out", str(out), "--manage-schedule",
              "s4-laptop-concurrency"], world, clock)
    summary = json.loads((out / "s4-laptop-concurrency" / "summary.json").read_text())
    return {c["id"]: c for c in summary["criteria"]}


def test_s4_must_break_a_tunnel_and_see_every_job(tmp_path: Path) -> None:
    """S4: the tunnel break is the point -- waits that ended before the controller pod's delete
    did not exercise it, a FAIL as P2's `require_gpu` is (it used to be only a note). And every
    wait must report every accepted job (m-5.2), not merely agree with the others."""
    good = s4(tmp_path / "a", WaitWorld(Clock(), schedule=SCHEDULE))
    assert good["S4-tunnels-broken"]["pass"] is True, good["S4-tunnels-broken"]
    assert good["S4-tunnels-broken"]["measured"]["waits_running_at_delete"] == 4
    assert good["S4-waits-agree"]["pass"] is True, good["S4-waits-agree"]

    instant = s4(tmp_path / "b", FakeWorld(Clock(), schedule=SCHEDULE))
    assert instant["S4-tunnels-broken"]["pass"] is False  # (a wait may still be returning)
    assert instant["S4-tunnels-broken"]["measured"]["waits_running_at_delete"] < 4

    short = s4(tmp_path / "c", WaitWorld(Clock(), schedule=SCHEDULE, omit=True))
    assert short["S4-waits-agree"]["pass"] is False, "four views that agree but miss a job"
    assert short["S4-waits-agree"]["measured"]["views_missing_jobs"] == 4


# ---------------------------------------------------------------- final fix wave: clock skew


def test_clock_skew_is_measured_and_samples_stamped_on_the_cluster_clock(tmp_path: Path) -> None:
    """m-5.5: P1's at-close sample is the first within 10 s of the close, and the close is the
    cluster's. A laptop 15 s fast stamped every sample 15 s late: no sample "at the close", a
    false P1 FAIL. The skew is measured (bracketed by the call's round trip), recorded, and
    every sample is stamped on the cluster's clock."""
    clock = Clock()
    world = FakeWorld(clock, skew=-15.0)
    cx = make_cx(tmp_path, world, clock, "s2-open-storm")
    m = ocp_stress.apply_skew(cx)
    assert m == {"skew_s": -15.0, "rtt_s": 0.0, "uncertainty_s": 0.0}
    assert cx.notes["clock_skew"]["skew_s"] == -15.0
    close = clock.now() + timedelta(minutes=5)
    clock.t = close + timedelta(seconds=16)  # the runner's clock: the cluster's says close + 1
    for _ in range(7):
        cx.sample_pods()
        clock.sleep(10)
    pods = cx.sink.of("pods")
    assert ocp_stress._at(pods[0]) == close + timedelta(seconds=1)
    assert ocp_stress.p1_criterion(pods, [(close, 120)])["pass"] is True
    raw = [{**x, "t": (ocp_stress._at(x) + timedelta(seconds=15)).isoformat()} for x in pods]
    assert ocp_stress.p1_criterion(raw, [(close, 120)])["pass"] is False  # what it used to judge


def test_skew_measurement_keeps_the_best_round_trip(tmp_path: Path) -> None:
    clock = Clock()
    world = FakeWorld(clock, skew=4.0, clock_rtt=6.0)
    cx = make_cx(tmp_path, world, clock, "s1-queue-scale")
    m = ocp_stress.measure_skew(cx)
    # The read lands at the end of a 6 s call; its middle is 3 s earlier: 4 + 3, +-3.
    assert m == {"skew_s": 7.0, "rtt_s": 6.0, "uncertainty_s": 3.0}


@pytest.mark.parametrize("trouble", ["slow", "fails"])
def test_a_skew_that_cannot_be_known_is_a_refusal(trouble: str, tmp_path: Path) -> None:
    """m-5.5: a skew read whose round trip is so slow that the skew is not known to within the
    10 s at-close window -- or that cannot be read at all -- refuses the scenario before it
    touches anything."""
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, clock_rtt=30.0 if trouble == "slow" else 0.0,
                      clock_fails=trouble == "fails")
    assert run_main(s1_argv(tmp_path), world, clock) == 3
    assert world.schedule_writes() == [] and world.submitted == []
    assert not (tmp_path / "s1-queue-scale").exists(), "refused before it acted: nothing written"


def test_every_scenario_records_its_skew(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, skew=2.5)
    run_main(s1_argv(tmp_path), world, clock)
    summary = json.loads((tmp_path / "s1-queue-scale" / "summary.json").read_text())
    assert summary["notes"]["clock_skew"]["skew_s"] == 2.5
    lines = [json.loads(x) for x in
             (tmp_path / "s1-queue-scale" / "samples.jsonl").read_text().splitlines()]
    assert [x["skew_s"] for x in lines if x["kind"] == "clock_skew"] == [2.5]
    world2 = FakeWorld(clock, schedule=SCHEDULE, clock_rtt=30.0)
    project(tmp_path / "p")
    assert run_main(["--context", "ctx", "--out", str(tmp_path / "p"), "preflight"], world2,
                    clock) == 1
    pre = json.loads((tmp_path / "p" / "preflight" / "summary.json").read_text())
    [skew] = [c for c in pre["criteria"] if c["id"] == "clock_skew"]
    assert skew["pass"] is False and skew["measured"]["uncertainty_s"] == 15.0


def test_runs_in_the_same_second_keep_every_earlier_output(tmp_path: Path) -> None:
    """Two runs of a scenario that start in the same second (a quick refusal, re-run at once)
    used to collide on the earlier output's ``.prev-<time>`` name: the rename failed, and the
    run then wrote into the earlier run's directory. Each is kept under its own name."""
    clock = Clock()
    for k in range(3):
        cx = make_cx(tmp_path, FakeWorld(clock), clock, "s2-open-storm")
        cx.started_wall = 1_796_000_000.0  # one second for all three
        cx.sink.write("note", k=k)
    kept = sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("s2-open-storm"))
    assert len(kept) == 3, kept
    firsts = [json.loads((tmp_path / n / "samples.jsonl").read_text())["k"] for n in kept]
    assert sorted(firsts) == [0, 1, 2], "every run's samples in a directory of its own"


# ---------------------------------------------------------------- R27: actions on the cluster clock
#
# A window's open and close, a drill target, a pod's log line are instants the controller (and the
# cluster) judge on *its* clock. An action that decided "is it time yet" on the laptop's acted
# early or late by the skew -- H5 could scale the controller to 0 too early.


def test_sleep_until_waits_on_the_cluster_clock(tmp_path: Path) -> None:
    clock = Clock()
    cx = make_cx(tmp_path, FakeWorld(clock), clock, "s1-queue-scale")
    cx.skew_s = 20.0  # the cluster is 20 s ahead: a target 60 s ahead of the laptop is 40 s away
    start = clock.now()
    ocp_stress.sleep_until(cx, start + timedelta(seconds=60), "x")
    assert (clock.now() - start).total_seconds() == pytest.approx(40.0, abs=0.1)


def test_drill_target_decides_on_the_cluster_clock(tmp_path: Path) -> None:
    """The close is 2 h away on the laptop's clock; the target (close - lead) is 10 s ahead of it,
    so the laptop would take this window. The cluster, 20 s ahead, is already past the target:
    the drill waits for the next window's close."""
    clock = Clock()
    w = drill_window({"H100": 1})
    cx = make_cx(tmp_path, FakeWorld(clock, window=w), clock, "h5-uncooperative")
    cx.skew_s = 20.0
    win, target = ocp_stress.drill_target(cx, timedelta(hours=2) - timedelta(seconds=10))
    assert win.next_close == w["close2"] and target < w["close2"]


def test_wait_open_decides_on_the_cluster_clock(tmp_path: Path) -> None:
    """Slice needed: 45 + 10 + 10 min = 65 min. 66 min remain on the laptop's clock, 64 on the
    cluster's (6 min ahead here is beyond the real bound, but this tests the comparison only)."""
    clock = Clock()
    w = {**drill_window({"H100": 1}), "close": T0 + timedelta(minutes=66)}
    cx = make_cx(tmp_path, FakeWorld(clock, window=w), clock, "h2-cold-start")
    assert ocp_stress.wait_open(cx, timedelta(minutes=45)).next_close == w["close"]
    clock2 = Clock()
    cx2 = make_cx(tmp_path / "b", FakeWorld(clock2, window=w), clock2, "h2-cold-start")
    cx2.skew_s = 120.0
    with pytest.raises(ocp_stress.Refused):
        ocp_stress.wait_open(cx2, timedelta(minutes=45))


@pytest.mark.parametrize("skew", [31.0, -31.0])
def test_a_skew_over_the_bound_is_a_refusal(skew: float, tmp_path: Path) -> None:
    clock = Clock()
    cx = make_cx(tmp_path, FakeWorld(clock, skew=skew), clock, "s1-queue-scale")
    with pytest.raises(ocp_stress.Refused, match=r"31.*NTP"):
        ocp_stress.apply_skew(cx)
    assert cx.skew_s == 0.0


@pytest.mark.parametrize("skew", [29.0, -29.0])
def test_a_skew_within_the_bound_is_applied(skew: float, tmp_path: Path) -> None:
    clock = Clock()
    cx = make_cx(tmp_path, FakeWorld(clock, skew=skew), clock, "s1-queue-scale")
    assert ocp_stress.apply_skew(cx)["skew_s"] == skew and cx.skew_s == skew


def test_preflight_fails_a_skew_over_the_bound(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path)
    world = FakeWorld(clock, schedule=SCHEDULE, skew=31.0)
    assert run_main(["--context", "ctx", "--out", str(tmp_path), "preflight"], world, clock) == 1
    pre = json.loads((tmp_path / "preflight" / "summary.json").read_text())
    [skew] = [c for c in pre["criteria"] if c["id"] == "clock_skew"]
    assert skew["pass"] is False
    assert skew["measured"]["skew_s"] == 31.0 and skew["measured"]["uncertainty_s"] == 0.0


class SubmitStampWorld(FakeWorld):
    """Records, on the cluster's clock, when a submit lands and when the controller is scaled to 0;
    answers `lab logs` with a first line 90 s after the (cluster-clock) submit."""

    submitted_at = 0.0
    scaled_down_at: datetime | None = None

    def lab(self, args: list[str]) -> Any:
        if args[0] == "submit":
            self.submitted_at = self.clock.now().timestamp() + self.skew
        if args[0] == "logs":
            return ocp_stress.Result(0, f"gpu_train boot wall={self.submitted_at + 90}\n"
                                        "gpu_train torch imported in 5.0 s\n")
        return super().lab(args)

    def kubectl(self, args: list[str], stdin: str | None) -> Any:
        if args[0] == "scale" and args[-1] == "--replicas=0":
            self.scaled_down_at = self.clock.now() + timedelta(seconds=self.skew)
        return super().kubectl(args, stdin)


def test_h2_measures_to_first_line_against_the_cluster_clock(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path, torch=True)
    world = SubmitStampWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 1}),
                             skew=20.0)
    assert run_main(["--context", "ctx", "--out", str(tmp_path), "h2-cold-start"], world,
                    clock) == 0
    summary = json.loads((tmp_path / "h2-cold-start" / "summary.json").read_text())
    got = {c["id"]: c["measured"]["to_first_line_s"] for c in summary["criteria"]}
    assert got == {"H2-cold": 90.0, "H2-warm": 90.0}  # not 90 + the 20 s skew


def test_h5_scales_the_controller_down_at_the_clusters_cutoff_minus_60_s(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path, torch=True)
    w = drill_window({"H100": 1})
    world = SubmitStampWorld(clock, schedule=SCHEDULE, window=w, skew=20.0)
    run_main(h5_argv(tmp_path), world, clock)
    cutoff = w["close"] - timedelta(seconds=w["grace_s"])
    assert world.scaled_down_at == cutoff - timedelta(seconds=60)


def gpu_submits(world: "FakeWorld") -> list[list[str]]:
    return [c for c, _ in world.calls if c[4:5] == ["submit"]]


class UvLogWorld(SubmitStampWorld):
    """`lab logs` answers with ``uv_lines`` ahead of the entrypoint's lines."""

    uv_lines = ""

    def lab(self, args: list[str]) -> Any:
        res = super().lab(args)
        if args[0] == "logs":
            return ocp_stress.Result(0, self.uv_lines + res.out)
        return res


def h2_run(tmp_path: Path, uv_lines: str) -> dict[str, Any]:
    clock = Clock()
    project(tmp_path, torch=True)
    world = UvLogWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 1}))
    world.uv_lines = uv_lines
    run_main(["--context", "ctx", "--out", str(tmp_path), "h2-cold-start"], world, clock)
    summary = json.loads((tmp_path / "h2-cold-start" / "summary.json").read_text())
    return {c["id"]: c for c in summary["criteria"]}


def test_h2_cold_job_that_fetched_torch_is_cold(tmp_path: Path) -> None:
    for i, lines in enumerate(("Downloading torch (800.0MiB)\nInstalled 5 packages in 2s\n",
                               " Downloaded torch\nPrepared 5 packages in 41s\n"
                               "Installed 5 packages in 2s\n")):
        crit = h2_run(tmp_path / str(i), lines)
        assert crit["H2-cold"]["measured"]["cache"] == "cold" and crit["H2-cold"]["pass"]


def test_h2_a_bare_prepared_line_is_unknown_not_cold(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R37: ``Prepared N packages`` without torch's own fetch lines may be the project's path
    wheel, rebuilt at each HEAD over a warm torch cache -- not evidence of a cold start."""
    for i, n in enumerate((1, 5)):
        crit = h2_run(tmp_path / str(i), f"Prepared {n} package{'s' * (n > 1)} in 41ms\n"
                                         f"Installed {n} package{'s' * (n > 1)} in 2ms\n")
        assert crit["H2-cold"]["measured"]["cache"] == "unknown" and crit["H2-cold"]["pass"]
        assert "'cold' only from torch's own fetch lines" in crit["H2-cold"]["threshold"]
    assert "not a cold start" not in capsys.readouterr().err


def test_uv_cache_state_reads_only_torchs_fetch_as_cold() -> None:
    assert ocp_stress.uv_cache_state("Downloading torch (800.0MiB)") == "cold"
    assert ocp_stress.uv_cache_state(" Downloaded torch\nPrepared 1 package in 9s") == "cold"
    assert ocp_stress.uv_cache_state("Prepared 1 package in 40ms\nInstalled 1 package") \
        == "unknown"
    assert ocp_stress.uv_cache_state("Installed 3 packages in 2ms") == "warm"
    assert ocp_stress.uv_cache_state("Downloading torchvision (7MiB)\nInstalled 1 package") \
        == "warm"
    assert ocp_stress.uv_cache_state("") == "unknown"


def test_h2_cold_job_that_only_installed_is_not_a_cold_start(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    crit = h2_run(tmp_path, "Using CPython 3.11\nInstalled 5 packages in 3ms\n")
    assert crit["H2-cold"]["measured"]["cache"] == "warm" and not crit["H2-cold"]["pass"]
    assert crit["H2-warm"]["pass"] and crit["H2-warm"]["measured"]["cache"] == "warm"
    err = capsys.readouterr().err
    assert "H2-cold is not a cold start" in err and "uv cache clean" in err
    assert "rerun h2-cold-start" in err


def test_h2_cold_job_without_uv_lines_is_unknown_and_passes(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    crit = h2_run(tmp_path, "")
    assert crit["H2-cold"]["measured"]["cache"] == "unknown" and crit["H2-cold"]["pass"]
    assert "not a cold start" not in capsys.readouterr().err


def test_setup_minutes_ignores_a_warm_cold_number(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path, torch=True)
    h2 = tmp_path / "h2-cold-start"
    h2.mkdir()

    def minutes(cold: dict[str, Any]) -> tuple[tuple[float, float], str]:
        (h2 / "summary.json").write_text(json.dumps({"criteria": [
            {"id": "H2-cold", "pass": True, "measured": cold},
            {"id": "H2-warm", "pass": True, "measured": {"to_first_line_s": 85.0}}]}))
        cx = make_cx(tmp_path, FakeWorld(clock, schedule=SCHEDULE, window=drill_window({})),
                     clock, "h4-ddp")
        return ocp_stress.setup_minutes(cx)

    got, src = minutes({"to_first_line_s": 300.0, "cache": "warm"})
    assert got == (ocp_stress.SETUP_FIRST_MIN, ocp_stress.SETUP_RESUME_MIN)
    assert src.startswith("planning default")
    assert minutes({"to_first_line_s": 300.0})[0] == (5.0, 1.5)
    assert minutes({"to_first_line_s": 300.0, "cache": "cold"})[0] == (5.0, 1.5)


def test_h3_gpu_flags_size_each_job_pod(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path, torch=True)
    world = FakeWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 1}))
    run_main(["--context", "ctx", "--out", str(tmp_path), "--gpu-model", "H100", "--cap", "1",
              "--gpu-cpus", "3", "--gpu-memory", "12", "h3-close-drill"], world, clock)
    subs = gpu_submits(world)
    assert len(subs) == 2
    for sub in subs:
        assert sub[sub.index("--cpus") + 1] == "3" and sub[sub.index("--memory") + 1] == "12"


def test_h5_gpu_flags_size_the_pod_per_gpu(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path, torch=True)
    world = FakeWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 1}))
    argv = h5_argv(tmp_path)
    argv[-1:-1] = ["--gpu-cpus", "3", "--gpu-memory", "12"]
    run_main(argv, world, clock)
    (sub,) = gpu_submits(world)
    assert sub[sub.index("--cpus") + 1] == "3" and sub[sub.index("--memory") + 1] == "12"
    notes = json.loads((tmp_path / "h5-uncooperative" / "summary.json").read_text())["notes"]
    assert notes["gpu_pod_resources"] == {"cpus_per_gpu": 3, "memory_gib_per_gpu": 12}


def test_h4_gpu_cpus_scale_by_the_jobs_two_gpus(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path, torch=True)
    world = FakeWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 2}))
    run_main(h4_argv(tmp_path, "--gpu-cpus", "3", "--gpu-memory", "10"), world, clock)
    (sub,) = gpu_submits(world)
    assert sub[sub.index("--cpus") + 1] == "6" and sub[sub.index("--memory") + 1] == "20"


def test_h5_without_gpu_flags_keeps_lab_defaults(tmp_path: Path) -> None:
    clock = Clock()
    project(tmp_path, torch=True)
    world = FakeWorld(clock, schedule=SCHEDULE, window=drill_window({"H100": 1}))
    run_main(h5_argv(tmp_path), world, clock)
    (sub,) = gpu_submits(world)
    assert "--cpus" not in sub and "--memory" not in sub
    notes = json.loads((tmp_path / "h5-uncooperative" / "summary.json").read_text())["notes"]
    assert notes["gpu_pod_resources"] == "lab default (4 CPUs, 16Gi per GPU)"


def test_gpu_memory_must_be_a_plain_integer(tmp_path: Path) -> None:
    for bad in ("12Gi", "0", "1.5"):
        with pytest.raises(SystemExit):
            ocp_stress.parse_args(h4_argv(tmp_path, "--gpu-memory", bad))
    with pytest.raises(SystemExit):
        ocp_stress.parse_args(h4_argv(tmp_path, "--gpu-cpus", "0"))


# ---------------------------------------------------------------- P4 settles before it judges


class CancelLagWorld(FakeWorld):
    """`lab cancel` marks lab's manifest at once; the controller's record follows only on its
    ``lag``-th records read after the cancel (``None``: never)."""

    def __init__(self, clock: Clock, job: str, lag: int | None) -> None:
        super().__init__(clock, records=[
            {"job_id": job, "state": "paused", "segments": 1, "end_reason": None,
             "gpu_release": []}])
        self.lag, self.cancelled, self.reads_after = lag, False, 0

    def lab(self, args: list[str]) -> Any:
        if args[0] == "cancel":
            self.cancelled = True
        return super().lab(args)

    def kubectl(self, args: list[str], stdin: str | None) -> Any:
        if args[0] == "exec" and "state.json" in args[-1] and self.cancelled:
            self.reads_after += 1
            if self.lag is not None and self.reads_after >= self.lag:
                self.records[0].update(state="cancelled", gpu_release=[
                    {"segment": 1, "outcome": "confirmed"}])
        return super().kubectl(args, stdin)


def settle_run(tmp_path: Path, lag: int | None) -> tuple[Any, CancelLagWorld]:
    clock = Clock()
    job = "20261203-170000-aaaaaa"
    world = CancelLagWorld(clock, job, lag)
    cx = make_cx(tmp_path, world, clock, "h5-uncooperative")
    cx.jobs = {job: {"kind": "counter", "model": None, "order": 0}}
    ocp_stress.cleanup(cx, quick=False)
    return cx, world


def test_p4_waits_for_the_controller_to_settle_a_cancelled_job(tmp_path: Path) -> None:
    cx, world = settle_run(tmp_path, lag=2)
    assert world.reads_after == 2
    assert ocp_stress.p4_criterion(cx.final_records, list(cx.jobs))["pass"] is True
    note = cx.notes["final_records_settle"]
    assert note["settled"] is True and note["waited_s"] == ocp_stress.RECORDS_SETTLE_POLL_S


def test_p4_gives_up_settling_after_the_bound(tmp_path: Path) -> None:
    cx, world = settle_run(tmp_path, lag=None)
    p4 = ocp_stress.p4_criterion(cx.final_records, list(cx.jobs))
    assert p4["pass"] is False
    assert "not terminal (paused)" in json.dumps(p4["measured"])
    note = cx.notes["final_records_settle"]
    assert note["settled"] is False and note["waited_s"] == ocp_stress.RECORDS_SETTLE_S
    assert world.reads_after == int(ocp_stress.RECORDS_SETTLE_S
                                    / ocp_stress.RECORDS_SETTLE_POLL_S) + 1


# ------------------------------------------------------------------------------ P5 (S-5)


def _tick_samples(gross: list[float], ws: float | None, rel: float | None) -> list[dict[str, Any]]:
    rows = []
    for i, g in enumerate(gross):
        row: dict[str, Any] = {"last_tick_duration_s": g, "max_tick_duration_s": max(gross[:i + 1]),
                               "peak_rss_bytes": 90 << 20}
        if ws is not None:
            row["last_tick_workspace_s"] = ws
        if rel is not None:
            row["last_tick_release_wait_s"] = rel
        rows.append(row)
    return rows


def test_p5_judges_the_tick_net_of_the_bounded_budgets() -> None:
    health = _tick_samples([11.0] * 20, ws=6.0, rel=2.0)  # gross over 10 s, net 3 s
    c = ocp_stress.p5_criterion(health, [], 0)
    assert c["pass"] is True
    assert c["measured"]["tick_p95_s"] == 3.0 and c["measured"]["tick_gross_p95_s"] == 11.0
    assert c["measured"]["tick_gross_max_s"] == 11.0 and c["measured"]["tick_max_s"] == 3.0
    assert "net of the bounded workspace and release-wait budgets" in json.dumps(c["threshold"])


def test_p5_fails_when_the_net_tick_is_over() -> None:
    health = _tick_samples([20.0] * 20, ws=3.0, rel=2.0)  # net 15 s
    c = ocp_stress.p5_criterion(health, [], 0)
    assert c["pass"] is False and c["measured"]["tick_p95_s"] == 15.0


def test_p5_judges_a_sample_without_the_fields_gross() -> None:
    health = _tick_samples([11.0] * 20, ws=None, rel=None)  # an older controller
    c = ocp_stress.p5_criterion(health, [], 0)
    assert c["pass"] is False and c["measured"]["tick_p95_s"] == 11.0


def test_p5_old_controller_with_keys_present_as_none_is_judged_gross_max() -> None:
    """The sampler always writes the budget keys; an old controller's are None."""
    health = _tick_samples([2.0, 2.0, 2.0, 2.0], ws=None, rel=None)
    for h in health:
        h.update(last_tick_workspace_s=None, last_tick_release_wait_s=None, max_tick_net_s=None)
    health[2]["max_tick_duration_s"] = 45.0  # a gross tick between samples
    c = ocp_stress.p5_criterion(health, [], 0)
    assert c["pass"] is False and c["measured"]["tick_max_s"] == 45.0
    h2 = _tick_samples([11.0] * 20, ws=None, rel=None)
    for h in h2:
        h.update(last_tick_workspace_s=None, last_tick_release_wait_s=None)
    assert ocp_stress.p5_criterion(h2, [], 0)["measured"]["tick_p95_s"] == 11.0


def test_p5_fails_on_a_moved_net_max_though_every_sampled_tick_is_fine() -> None:
    health = _tick_samples([2.0] * 6, ws=0.0, rel=0.0)
    for i, h in enumerate(health):
        h["max_tick_net_s"] = 2.0 if i < 3 else 40.0  # a slow tick between two samples
        h["max_tick_duration_s"] = 2.0 if i < 3 else 60.0
    c = ocp_stress.p5_criterion(health, [], 0)
    assert c["pass"] is False
    assert c["measured"]["tick_max_s"] == 40.0 and c["measured"]["controller_max_tick_net_s"] == 40.0
    # the same movement netted down inside the limit passes, whatever the gross max says
    for h in health[3:]:
        h["max_tick_net_s"] = 9.0
    assert ocp_stress.p5_criterion(health, [], 0)["pass"] is True
