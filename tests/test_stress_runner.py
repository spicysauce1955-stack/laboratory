"""The live stress runner (``scripts/stress/ocp_stress.py``): its pure parts and its safety rails.

Nothing here reaches a cluster: every ``kubectl``/``lab``/``uv``/``git`` call goes through the
runner's injected ``run`` function, answered by :class:`FakeWorld`. The runner itself is a script
(Tier 2/3 of the OpenShift stress plan), never a test.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable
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
                 interrupt_on: Callable[[list[str]], bool] | None = None) -> None:
        self.clock = clock
        self.calls: list[tuple[list[str], str | None]] = []
        self.records = list(records or [])
        self.schedule = json.loads(json.dumps(schedule)) if schedule else None
        self.interrupt_on = interrupt_on
        self.submitted: list[str] = []

    def __call__(self, cmd: list[str], *, env: dict[str, str] | None = None,
                 cwd: Path | None = None, stdin: str | None = None,
                 timeout: float | None = None) -> Any:
        self.calls.append((list(cmd), stdin))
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
                return ok(0, json.dumps(self.records))
            if "RECORD" in code:
                return ok(0, json.dumps({"digest": "d" * 64}))
            raise AssertionError(f"unexpected exec: {args}")
        if args[:2] == ["get", "configmap"]:
            if self.schedule is None:
                return ok(1, "", 'Error from server (NotFound): configmaps "lab-schedule" not found')
            return ok(0, json.dumps(self.schedule))
        if args[:2] == ["replace", "-f"] or args[:2] == ["create", "-f"]:
            assert stdin is not None
            self.schedule = json.loads(stdin)
            return ok(0, "configmap/lab-schedule replaced")
        if args[:2] == ["delete", "configmap"]:
            self.schedule = None
            return ok(0, "")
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
        if args[:3] == ["openshift", "window", "show"]:
            return ok(0, json.dumps({
                "open_now": True, "next_open": (close + timedelta(hours=12)).isoformat(),
                "next_close": close.isoformat(),
                "schedule": {"tz": "UTC", "gpu_caps": {"H100": 2}, "grace_s": 600}}))
        if args[0] == "submit":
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
    assert rc != 0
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
        ("doctor_ok", True)]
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

    # A GPU pod the runner cannot attribute to a capped model is never assumed fine.
    stray = [pods_sample(T0, [pod(FOREIGN, gpus=1, model="?")])]
    assert ocp_stress.p2_criterion(stray, {"H100": 2})["pass"] is False
    assert ocp_stress.p2_criterion([], {"H100": 2})["pass"] is False, "no samples, no pass"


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
    assert ok["pass"] is True and ok["measured"]["closes"][0]["lateness_excused"] is True
    # ...but never the pods at the close.
    stuck = samples[:2] + [pods_sample(close + timedelta(seconds=1), [pod(j)])]
    assert ocp_stress.p1_criterion(stuck, [(close, grace)], excused=outage)["pass"] is False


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


def test_scrub_keeps_file_names_and_versions() -> None:
    text = ocp_stress.scrub("laboratory-0.13.0-py3-none-any.whl results.csv lab 0.13.0 via "
                            "api.c1.example.test:6443 and 10.0.0.7", ["alice-dev"])
    assert "laboratory-0.13.0-py3-none-any.whl" in text and "0.13.0" in text
    assert "example.test" not in text and "10.0.0.7" not in text
