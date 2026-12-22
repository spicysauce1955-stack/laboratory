"""scripts/powchain_programme.py against a fake runner and a fake clock: no subprocess, no
cloud, no spending."""

from __future__ import annotations

import fcntl
import importlib.util
import io
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from helpers import make_manifest

from lab.cli import _dumps
from lab.core import _status_fields
from lab.fleet.model import FleetRuntime, LiveRuntime
from lab.models import BackendInfo, JobState

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("powchain_programme",
                                               REPO / "scripts/powchain_programme.py")
assert _spec is not None and _spec.loader is not None
pp = importlib.util.module_from_spec(_spec)
sys.modules["powchain_programme"] = pp
_spec.loader.exec_module(pp)

PLAN_FILE = REPO / "scripts/powchain_programme_d64.json"
T0 = 1_800_000_000.0


def cli_out(obj: Any) -> str:
    """Exactly what the real CLI prints for a result (``lab.cli._emit``: ``_dumps``, i.e.
    indented multi-line JSON, then a newline)."""
    return _dumps(obj) + "\n"


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat()


def status_doc(rid: str, state: str, *, machines_total: int, machines_live: int,
               lines: int) -> dict[str, Any]:
    """The real ``lab status`` document of a fleet run: ``lab.core._status_fields`` (what
    ``job_status_view`` returns and the CLI prints) on a fleet manifest."""
    fleet = FleetRuntime(machines_total=machines_total, machines_live=machines_live,
                         live=LiveRuntime(summary={"mode": "measure", "tries": 0,
                                                   "matches": 0, "lines": lines, "checked": 0,
                                                   "bad": 0, "elapsed_s": 0.0}))
    m = make_manifest(rid, "python experiments/powchain/powchain.py").model_copy(update={
        "backend": BackendInfo(provisioner="fleet"), "status": JobState(state),
        "sweep_id": rid, "fleet": fleet})
    return _status_fields(m, state=state, mirrored=False)


def run_id_at(t: float, n: int) -> str:
    """A real-shaped id (``YYYYMMDD-HHMMSS-xxxxxx``, UTC) created at ``t``."""
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime(t)) + f"-{n:06x}"


class FakeClock:
    def __init__(self) -> None:
        self.t = T0

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


class FakeHandle:
    def __init__(self, world: FakeWorld, run_id: str) -> None:
        self.world, self.run_id = world, run_id

    def poll(self) -> int | None:
        return self.world.wait_rc(self.run_id)


class FakeWorld:
    """Records every call and answers as the real CLI does (multi-line indented JSON). A run's
    manifest (with its grid's key_seed) is on disk once its ``lab sweep`` returns. A run ends
    ``duration`` s after its launch (never, if None) with ``spent`` and ``lines`` counted lines
    in its manifest; a cancel ends it at once. ``rents`` False = it never rents. ``watcher`` is
    the fleet_watcher check ``lab doctor`` reports (None: the doctor call fails)."""

    def __init__(self, run_dir: Path, clock: FakeClock) -> None:
        self.run_dir, self.clock = run_dir, clock
        self.calls: list[tuple[str, list[str], dict[str, str]]] = []
        self.runs: dict[str, dict[str, Any]] = {}
        self.duration: float | None = 100.0
        self.spent = 1.0
        self.lines = 5
        self.rents = True
        self.wait_exit = 0
        self.n = 0
        self.sweep_mode = "ok"  # ok | none (fails, no run) | created (fails, run exists)
        self.list_ok = True
        self.watcher: str | None = "ok"
        self.live: int | None = None  # machines_live (None: 3 while it rents, else 0)
        self.lines_seq: list[int] = []  # counted lines of the next status answers, in turn
        # ok | error (exit 1, {"error": ...}) | truncated (cut mid-document) | nofleet
        self.status_mode = "ok"
        self.timeouts: list[float | None] = []
        self.on_sweep: Any = None  # called with the argv before a sweep answers

    # runner protocol
    def run(self, argv: list[str], env: dict[str, str], cwd: str,
            timeout: float | None = None) -> pp.Result:
        verb = argv[argv.index("lab") + 1]
        self.calls.append((verb, argv, env))
        assert cwd == str(self.run_dir)
        if verb == "sweep":
            if self.on_sweep is not None:
                self.on_sweep(argv)
            self.timeouts.append(timeout)
            if self.sweep_mode == "none":
                return pp.Result(124, "", "timed out")
            self.n += 1
            rid = run_id_at(self.clock.now(), self.n)
            seed = next(a.split("=")[1] for a in argv if a.startswith("key_seed="))
            self.runs[rid] = {"at": self.clock.now(), "cancelled": False, "argv": argv,
                              "seed": seed}
            self.write_manifest(rid)  # the lab creates the manifest before it prints the id
            if self.sweep_mode == "created":
                return pp.Result(124, "", "timed out")
            return pp.Result(0, cli_out({"sweep_id": rid, "count": 1, "job_ids": [rid]}))
        if verb == "list":
            if not self.list_ok:
                return pp.Result(1, "boom")
            return pp.Result(0, cli_out({"jobs": [{"job_id": r} for r in self.runs]}))
        if verb == "doctor":
            if self.watcher is None:
                return pp.Result(1, "", "doctor crashed")
            chk = {"name": "fleet_watcher", "status": self.watcher,
                   "detail": "the fleet watcher's heartbeat is 912 s old", "fix": None}
            return pp.Result(1 if self.watcher == "fail" else 0, cli_out(
                {"cloud": "fleet", "ok": self.watcher != "fail", "checks": [chk],
                 "blocking": [chk] if self.watcher == "fail" else []}))
        rid = argv[argv.index(verb) + 1]
        if verb == "cancel":
            self.runs[rid]["cancelled"] = True
            self.finish(rid)
            return pp.Result(0, cli_out({"job_id": rid, "status": "cancelled"}))
        if verb == "status":
            return self.status(rid)
        raise AssertionError(argv)

    def status(self, rid: str) -> pp.Result:
        if self.status_mode == "error":  # what cli.status prints on a LabError
            return pp.Result(1, cli_out({"error": "could not read the run"}), "lab status: x")
        state = "cancelled" if self.runs[rid]["cancelled"] else (
            "succeeded" if self.is_done(rid) else "running")
        lines = self.lines_seq.pop(0) if self.lines_seq else self.lines
        live = self.live if self.live is not None else (3 if self.rents else 0)
        doc = status_doc(rid, state, machines_total=3 if self.rents else 0,
                         machines_live=live, lines=lines if self.rents else 0)
        if self.status_mode == "nofleet":
            doc["fleet"] = None
        text = cli_out(doc)
        if self.status_mode == "truncated":
            text = text[:text.index('"machines_live"')]
        return pp.Result(0, text)

    def spawn(self, argv: list[str], env: dict[str, str], cwd: str) -> FakeHandle:
        self.calls.append(("wait", argv, env))
        return FakeHandle(self, argv[argv.index("wait") + 1])

    def is_done(self, rid: str) -> bool:
        r = self.runs[rid]
        return r["cancelled"] or (self.duration is not None
                                  and self.clock.now() - r["at"] >= self.duration)

    def wait_rc(self, rid: str) -> int | None:
        if not self.is_done(rid):
            return None
        self.finish(rid)
        return self.wait_exit

    def write_manifest(self, rid: str, **fleet: Any) -> None:
        d = self.run_dir / "runs" / rid
        d.mkdir(parents=True, exist_ok=True)
        m: dict[str, Any] = {"run": {"resolved_config": {"grid": {
            "key_seed": [self.runs[rid]["seed"]]}}}}
        if fleet:
            m["fleet"] = fleet
        (d / "manifest.json").write_text(json.dumps(m))

    def finish(self, rid: str) -> None:
        self.write_manifest(rid, spent_usd=self.spent, live={"summary": {
            "lines": self.lines if self.rents else 0}})

    def verbs(self, verb: str) -> list[list[str]]:
        return [a for v, a, _ in self.calls if v == verb]


def entry(name: str, providers: list[str] | None = None, machines: int = 3,
          budget: float = 2.5, **kw: Any) -> dict[str, Any]:
    e = {"name": name, "providers": providers or ["salad"], "accelerator": "RTX5080",
         "machines": machines, "difficulty": 52, "groups": 1024, "group_size": "4096-4096",
         "work": 2**38, "key_seed": abs(hash(name)) % 10**6, "measure_target_matches": 1537,
         "measure_max_s": 1200, "budget_usd": budget, "timeout": "40m",
         "vast_interruptible": False}
    e.update(kw)
    return e


def write_plan(tmp: Path, entries: list[dict[str, Any]], io_workers: int | None = None) -> Path:
    plan = json.loads(PLAN_FILE.read_text())
    plan["blocks"] = {"2": entries}
    if io_workers is not None:
        plan["io_workers"] = io_workers
    for i, e in enumerate(entries):
        e["key_seed"] = 100 + i
    p = tmp / "plan.json"
    p.write_text(json.dumps(plan))
    return p


def make(tmp_path: Path, entries: list[dict[str, Any]], **kw: Any) -> tuple[Any, FakeWorld]:
    clock = FakeClock()
    world = FakeWorld(tmp_path, clock)
    plan, es = pp.load_plan(write_plan(tmp_path, entries, kw.pop("io_workers", None)), "2")
    env = {"PATH": "/bin", "LAB_FLEET_IO_WORKERS": str(plan.get("io_workers", 8))}
    prog = pp.Programme(plan, es, tmp_path, world, clock, env, poll_s=30.0, **kw)
    return prog, world


def log_actions(tmp_path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in (tmp_path / "programme.jsonl").read_text().splitlines()]


def test_command_matches_template_and_measure_keys(tmp_path: Path) -> None:
    plan, es = pp.load_plan(PLAN_FILE, "2")
    argv = pp.build_command(plan, es[0])  # RTX3090, salad, D=64
    assert argv[:7] == ["uv", "run", "--all-extras", "lab", "sweep", "-c",
                        "python experiments/powchain/powchain.py"]
    assert "--embarrassingly-parallel" in argv and "--optimize" not in argv
    assert argv[argv.index("--machines") + 1] == "3"
    assert argv[argv.index("--accelerators") + 1] == "RTX3090:1"
    assert argv[argv.index("--image") + 1] == "nvidia/cuda:12.8.1-base-ubuntu24.04"
    for flag, val in (("--uv-project", "experiments/powchain"), ("--work-key", "work"),
                      ("--cycles-metric", "tries"), ("--providers", "salad"),
                      ("--salad-priority", "batch"), ("--budget", "2.5"), ("--timeout", "80m"),
                      ("--verifier", "experiments/powchain/verify.py:check"),
                      ("--referee", "experiments/powchain/referee.py:referee")):
        assert argv[argv.index(flag) + 1] == val
    assert "--yes" in argv and "--vast-interruptible" not in argv
    grid = {a.split("=")[0]: a.split("=")[1] for a in
            (argv[i + 1] for i, x in enumerate(argv) if x == "--grid")}
    assert grid == {"groups": "1024", "group_size": "3072-5120", "prime_seed": "1",
                    "key_seed": str(es[0].raw["key_seed"]), "backend": "gpu", "chains": "4096",
                    "difficulty": "64", "work": str(2**40), "v_mode": "rotate",
                    "rotate_s": "30", "mode": "measure", "measure_target_matches": "1537",
                    "measure_max_s": "1200", "measure_max_tries": "0"}
    _, b4 = pp.load_plan(PLAN_FILE, "4")
    mx = pp.build_command(plan, b4[-1])
    assert "--vast-interruptible" in mx and mx[mx.index("--providers") + 1] == "salad,vast"


def test_plan_totals_and_unique_key_seeds() -> None:
    _, es = pp.load_plan(PLAN_FILE, "all")
    per = {b: sum(e.budget for e in es if e.block == b) for b in "2345"}
    assert per == {"2": 40.0, "3": 35.0, "4": 51.0, "5": 360.0}
    assert sum(per.values()) == 486.0
    assert len({e.raw["key_seed"] for e in es}) == len(es)
    assert [len([e for e in es if e.block == b]) for b in "2345"] == [16, 14, 5, 1]


def test_k_override_sets_group_size_of_marked_entries() -> None:
    _, es = pp.load_plan(PLAN_FILE, "5", pp.parse_k("2^24"))
    assert es[0].raw["group_size"] == f"{2**24 // 1024}-{2**24 // 1024}"
    _, es = pp.load_plan(PLAN_FILE, "5")
    assert es[0].raw["group_size"] == "4096-4096"  # default K = 2^22


def test_launch_env_has_io_workers_and_env_file_values_never_logged(tmp_path: Path) -> None:
    secret = "s3cr3t-key-file-path-value"
    envf = tmp_path / "prov.env"
    envf.write_text(f"# c\nexport SALAD_ORG=orgname\nexport SALAD_API_KEY_FILE='{secret}'\n")
    loaded = pp.load_env_file(envf)
    assert loaded["SALAD_API_KEY_FILE"] == secret
    prog, world = make(tmp_path, [entry("a")], io_workers=5, secrets=[secret])
    prog.env.update(loaded)
    assert prog.run() == 0
    sweep_env = next(e for v, _, e in world.calls if v == "sweep")
    assert sweep_env["LAB_FLEET_IO_WORKERS"] == "5" and sweep_env["SALAD_ORG"] == "orgname"
    assert secret not in (tmp_path / "programme.jsonl").read_text()


def test_ledger_counts_running_runs_at_budget(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", budget=2.5), entry("b", budget=4.0)])
    world.duration = None
    prog.replay()
    assert prog.ledger()["total"] == 0
    e = prog.entries[0]
    prog.launch(e)
    world.spent = 0.1  # a manifest reading far under budget is irrelevant while it runs
    world.finish(next(iter(prog.active)))
    led = prog.ledger(4.0)
    assert (led["spent"], led["committed"], led["total"]) == (0.0, 2.5, 6.5)
    rid = next(iter(prog.active))
    prog.finish(prog.active[rid], "terminal")
    led = prog.ledger(4.0)
    assert (led["spent"], led["committed"], led["total"]) == (0.1, 0.0, 4.1)


def test_unreadable_manifest_counts_at_budget(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", budget=2.5)])
    prog.launch(prog.entries[0])
    rid = next(iter(prog.active))
    prog.finish(prog.active[rid], "terminal")  # its manifest never got a spend
    assert prog.ledger()["spent"] == 2.5


def test_refuses_over_cap(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", budget=3.0), entry("b", budget=3.0),
                                  entry("c", budget=3.0)], cap_usd=7.0)
    world.spent = 3.0
    code = prog.run()
    # a and b (spent 6.0) fit; c would make 9.0 > 7.0: refused, never launched
    assert len(world.verbs("sweep")) == 2
    assert code == 5
    refused = [r for r in log_actions(tmp_path) if r["action"] == "refused"]
    assert [r["name"] for r in refused] == ["c"] and refused[0]["ledger"]["total"] == 9.0


def test_active_budget_blocks_launch_until_it_finishes(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", budget=4.0), entry("b", budget=4.0)], cap_usd=5.0)
    world.spent = 0.5
    assert prog.run() == 0  # b waited for a (4 + 4 > 5), then 0.5 + 4 <= 5
    assert len(world.verbs("sweep")) == 2
    launches = [r for r in log_actions(tmp_path) if r["action"] == "launch"]
    assert launches[1]["ledger"]["spent"] == 0.5 and launches[1]["ledger"]["total"] == 4.5


def test_provider_ceiling_queues_runs(tmp_path: Path) -> None:
    es = [entry(f"s{i}", machines=20) for i in range(3)]
    prog, world = make(tmp_path, es, max_salad=45)
    seen: list[int] = []
    orig = world.run

    def watch(argv: list[str], env: dict[str, str], cwd: str,
              timeout: float | None = None) -> pp.Result:
        r = orig(argv, env, cwd, timeout)
        seen.append(sum(1 for rid in prog.active))
        return r
    world.run = watch  # type: ignore[method-assign]
    assert prog.run() == 0
    assert max(seen) <= 2  # 20 + 20 <= 45, the third (60 > 45) queues
    assert len(world.verbs("sweep")) == 3
    third = [r for r in log_actions(tmp_path) if r["action"] == "launch"][2]
    first_done = next(r for r in log_actions(tmp_path) if r["action"] == "done")
    assert third["at"] >= first_done["at"]


def test_run_larger_than_a_ceiling_is_refused_not_waited_for(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("big", ["vast"], machines=120)], max_vast=90)
    assert prog.run() == 5
    assert world.verbs("sweep") == []
    assert "ceiling 90" in log_actions(tmp_path)[-1]["why"] or any(
        "ceiling 90" in r.get("why", "") for r in log_actions(tmp_path))


def test_vast_launches_are_60s_apart(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("v1", ["vast"]), entry("s", ["salad"]),
                                  entry("v2", ["vast"])])
    world.duration = 5.0
    assert prog.run() == 0
    at = {r["name"]: r["at"] for r in log_actions(tmp_path) if r["action"] == "launch"}
    assert len(at) == 3
    from datetime import datetime
    t = {k: datetime.fromisoformat(v).timestamp() for k, v in at.items()}
    assert t["v2"] - t["v1"] >= 60


def test_cancels_a_run_that_rented_nothing_after_10_min(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("ghost")])
    world.rents, world.duration = False, None
    assert prog.run() == 5  # M9: a "rented nothing" cancel raises the exit severity
    cancel = [r for r in log_actions(tmp_path) if r["action"] == "cancel"]
    assert len(cancel) == 1 and "rented nothing" in cancel[0]["why"]
    run_at = world.runs[cancel[0]["run_id"]]["at"]
    assert world.clock.now() - run_at >= 600


def test_deadline_stops_launching_and_cancels(tmp_path: Path) -> None:
    es = [entry("a"), entry("b"), entry("c")]
    prog, world = make(tmp_path, es, max_salad=3)  # one at a time
    world.duration = None
    prog.deadline = T0 + 4000  # a fits (clamped to 4000 - 900 - 2160 = 940 s)
    assert prog.run() == 4
    assert len(world.verbs("sweep")) == 1  # b and c never launched
    assert len(world.verbs("cancel")) == 1
    acts = [r["action"] for r in log_actions(tmp_path)]
    assert "deadline" in acts and "skipped" in acts
    assert world.clock.now() >= T0 + 4000


def test_teardown_exit_halts_further_launches(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a"), entry("b")], max_salad=3)
    world.wait_exit = 3
    assert prog.run() == 3
    assert len(world.verbs("sweep")) == 1
    assert any(r["action"] == "halt" for r in log_actions(tmp_path))


def test_wait_uses_done_file_not_a_status_loop(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    world.duration = 5000.0
    assert prog.run() == 0
    w = world.verbs("wait")[0]
    assert "--done-file" in w
    assert len(world.verbs("status")) <= 2  # the one 10-minute rent check, never a poll loop


def test_resume_does_not_relaunch(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    prog.run()
    prog2, world2 = make(tmp_path, [entry("a")])
    assert prog2.run() == 0
    assert world2.verbs("sweep") == []


def test_dry_run_runs_nothing(tmp_path: Path) -> None:
    class Boom:
        def run(self, *a: Any, **k: Any) -> Any:
            raise AssertionError("runner used in a dry run")

        spawn = run

    out = io.StringIO()
    code = pp.main([str(PLAN_FILE), "--block", "all", "--run-dir", str(tmp_path / "nope"),
                    "--dry-run"], runner=Boom(), out=out)
    text = out.getvalue()
    assert code == 0
    assert "TOTAL worst case $486 of cap $500 (OK)" in text
    for line in ("# block 2: 16 runs, $40", "# block 3: 14 runs, $35", "# block 4: 5 runs, $51",
                 "# block 5: 1 runs, $360"):
        assert line in text
    assert not (tmp_path / "nope").exists() and not (tmp_path / "programme.jsonl").exists()


def test_dry_run_flags_cap_and_ceiling(tmp_path: Path) -> None:
    out = io.StringIO()
    code = pp.main([str(PLAN_FILE), "--block", "all", "--run-dir", str(tmp_path), "--dry-run",
                    "--cap-usd", "100", "--max-vast", "90"], out=out)
    assert code == 5 and "OVER CAP" in out.getvalue() and "CEILING vast: needs 120" in out.getvalue()


def test_bad_plan_exits_2(tmp_path: Path) -> None:
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"blocks": {"2": [{"name": "x"}]}}))
    assert pp.main([str(p), "--block", "2", "--run-dir", str(tmp_path), "--dry-run"]) == 2


def seeds_of(argv: list[str]) -> str:
    return argv[argv.index("--seeds") + 1]


def test_task_count_formula_and_seeds_in_the_command() -> None:
    plan, es = pp.load_plan(PLAN_FILE, "all")
    by = {e.name: e for e in es}
    e = by["b3-rtx5080-k22"]  # 2^38 at 2^29.45/s = 375 s: 4 per machine in 1200 s
    assert pp.per_machine_tasks(plan, e) == 4
    assert pp.required_tasks(plan, e) == 15  # 3 x 4 x 1.25
    assert seeds_of(pp.build_command(plan, e)) == "0-14"
    e5 = by["b5-rtx5080-d64-full"]  # 2^40: 1,499 s, 39,600 s -> 27 per machine
    assert pp.per_machine_tasks(plan, e5) == 27
    assert pp.required_tasks(plan, e5) == 5569  # ceil(165 x 27 x 1.25)
    assert seeds_of(pp.build_command(plan, e5)) == "0-5568"
    d64 = by["b2-rtx5090-salad-d64"]  # 2^40 at 2^30.2/s = 920 s -> 2 per machine
    assert pp.per_machine_tasks(plan, d64) == 2
    for e in es:  # never fewer than machines x headroom
        assert pp.required_tasks(plan, e) >= e.raw["machines"] * 1.25


def test_block4_work_keeps_every_machine_busy_for_max_s() -> None:
    plan, es = pp.load_plan(PLAN_FILE, "4")
    for e in es:
        rate = 2 ** plan["rates_log2"][e.raw["accelerator"]]
        assert e.raw["work"] / rate >= e.raw["measure_max_s"]
        assert pp.per_machine_tasks(plan, e) == 1


def test_dry_run_prints_task_counts_and_fails_on_a_short_pin(tmp_path: Path) -> None:
    plan = json.loads(PLAN_FILE.read_text())
    plan["blocks"] = {"2": plan["blocks"]["2"][:2]}
    p = tmp_path / "p.json"
    p.write_text(json.dumps(plan))
    out = io.StringIO()
    assert pp.main([str(p), "--block", "2", "--run-dir", str(tmp_path), "--dry-run"],
                   out=out) == 0
    assert "| tasks |" in out.getvalue() and "| salad:3 | 4 |" in out.getvalue()
    plan["blocks"]["2"][1]["tasks"] = 5  # D=52 on a 3090 needs 3 x 3 x 1.25 -> 12
    p.write_text(json.dumps(plan))
    out = io.StringIO()
    assert pp.main([str(p), "--block", "2", "--run-dir", str(tmp_path), "--dry-run"],
                   out=out) == 5
    assert "TASKS SHORT: pins 5 tasks, needs 12" in out.getvalue()
    # a real run refuses it up front
    world = FakeWorld(tmp_path, FakeClock())
    assert pp.main([str(p), "--block", "2", "--run-dir", str(tmp_path), "--deadline",
                    iso(T0 + 16 * 3600)], runner=world, clock=world.clock) == 2
    assert world.calls == []


def test_default_vast_ceiling_admits_120_machines() -> None:
    out = io.StringIO()
    assert pp.main([str(PLAN_FILE), "--block", "5", "--run-dir", ".", "--dry-run"], out=out) == 0
    assert "CEILING" not in out.getvalue()


def test_failed_launch_with_no_run_is_booked_unknown_then_released(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", budget=2.5)], cap_usd=10.0)
    world.sweep_mode = "none"
    prog.replay()
    prog.launch(prog.entries[0])
    assert prog.ledger()["committed"] == 2.5  # booked at full budget while unknown
    assert not prog.active
    assert prog.run() == 5  # reconciled: lab list shows nothing, released after the settle
    assert prog.ledger()["committed"] == 0.0 and not prog.unknown
    acts = [r["action"] for r in log_actions(tmp_path)]
    assert "launch_unknown" in acts and "launch_released" in acts


def test_unreadable_list_keeps_the_budget_booked(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", budget=2.5)])
    world.sweep_mode, world.list_ok = "none", False
    prog.launch(prog.entries[0])
    world.clock.t += 600
    prog.reconcile_unknowns()
    assert prog.unknown and prog.ledger()["committed"] == 2.5


def test_failed_launch_that_created_a_run_is_adopted(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", budget=2.5)])
    world.sweep_mode = "created"
    assert prog.run() == 0
    assert not prog.unknown and len(world.verbs("sweep")) == 1
    (rid,) = world.runs
    assert world.verbs("wait")[0][world.verbs("wait")[0].index("wait") + 1] == rid
    assert any(r["action"] == "done" and r["run_id"] == rid for r in log_actions(tmp_path))
    assert prog.budgets[rid] == 2.5


def test_launch_call_cannot_run_past_the_deadline(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    prog.deadline = T0 + 300
    prog.launch(prog.entries[0])
    assert world.timeouts == [300.0]
    world.clock.t = T0 + 400  # a launch that returned late: the deadline pass runs at once
    prog.launch(pp.Entry("2", entry("b")))
    assert any(r["action"] == "deadline" for r in log_actions(tmp_path))


def test_short_env_values_are_scrubbed_from_the_log(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")], secrets=["ab12"])
    prog.log("x", note="the value ab12 leaked")
    assert "ab12" not in (tmp_path / "programme.jsonl").read_text()
    envf = tmp_path / "e.env"
    envf.write_text("export A=ab12\n")
    out = io.StringIO()
    pp.main([str(PLAN_FILE), "--block", "2", "--run-dir", str(tmp_path), "--dry-run",
             "--env-file", str(envf)], out=out)
    assert "ab12" not in out.getvalue()


# ---- final-review fix wave ---------------------------------------------------------------

DEADLINE_16H = ["--deadline", iso(T0 + 16 * 3600)]


def grid_of(argv: list[str]) -> dict[str, str]:
    return {a.split("=")[0]: a.split("=")[1] for a in
            (argv[i + 1] for i, x in enumerate(argv) if x == "--grid")}


# I3: the launch reads the whole (pretty-printed) stdout


def test_sweep_output_is_parsed_whole_not_by_its_last_line(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    assert prog.run() == 0
    (rid,) = world.runs
    acts = log_actions(tmp_path)
    assert "launch_unknown" not in [r["action"] for r in acts]
    launch = next(r for r in acts if r["action"] == "launch")
    assert launch["run_id"] == rid and "adopted" not in launch
    out = cli_out({"sweep_id": rid, "count": 1, "job_ids": [rid]})
    assert out.count("\n") > 3 and out.splitlines()[-1] == "}"  # what the old parse read


def test_parse_json_out_falls_back_to_the_last_object() -> None:
    doc = cli_out({"sweep_id": "x", "job_ids": ["y"]})
    assert pp.parse_json_out(doc) == {"sweep_id": "x", "job_ids": ["y"]}
    noisy = "warning: something {not json\n" + cli_out({"a": 1}) + cli_out({"b": {"c": 2}})
    assert pp.parse_json_out(noisy) == {"b": {"c": 2}}
    assert pp.parse_json_out("") is None and pp.parse_json_out("no json here") is None
    assert pp.parse_json_out("[1, 2]") is None


# I1: the deadline is held lab-side; --timeout is per task


def test_launch_clamps_measure_max_s_to_end_before_the_deadline(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", measure_max_s=1200)])
    room = 600 + 300  # measure seconds the deadline leaves
    prog.deadline = T0 + pp.BOOT_ALLOWANCE_S + pp.END_MARGIN_S + room
    assert pp.END_MARGIN_S == pp.TEARDOWN_CONFIRM_S + pp.BILLING_TAIL_S
    assert prog.run() == 0
    (argv,) = world.verbs("sweep")
    assert grid_of(argv)["measure_max_s"] == str(room)
    launch = next(r for r in log_actions(tmp_path) if r["action"] == "launch")
    assert launch["measure_max_s"] == room and launch["clamped_from"] == 1200
    # lab wait is sized from the clamped measure_max_s, not the per-task timeout
    w = world.verbs("wait")[0]
    assert w[w.index("--timeout") + 1] == f"{int(room + pp.BOOT_ALLOWANCE_S + pp.WAIT_SLACK_S)}s"


def test_an_entry_the_deadline_leaves_under_its_floor_is_skipped(tmp_path: Path) -> None:
    es = [entry("long", measure_max_s=7200, measure_min_s=3600), entry("short")]
    prog, world = make(tmp_path, es)
    prog.deadline = T0 + pp.BOOT_ALLOWANCE_S + pp.END_MARGIN_S + 1000
    assert prog.run() == 4
    (argv,) = world.verbs("sweep")  # "long" (floor 3600 s) skipped; "short" fits 1000 s
    assert grid_of(argv)["key_seed"] == str(prog.entries[1].raw["key_seed"])
    skipped = [r for r in log_actions(tmp_path) if r["action"] == "skipped"]
    assert skipped[0]["names"] == ["long"] and "3600 s" in skipped[0]["why"]


def test_a_run_adopted_after_the_deadline_is_cancelled(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    world.duration = None
    prog.deadline = T0 + 3600
    world.sweep_mode = "none"
    prog.replay()
    prog.launch(prog.entries[0])  # outcome unreadable: booked as unknown
    world.clock.t = T0 + 3700  # the deadline passes before the run turns up
    prog.deadline_pass()
    assert prog.deadline_hit and not prog.active
    world.sweep_mode = "created"  # the detached launch did create it after all
    world.run(pp.build_command(prog.plan, prog.entries[0]), prog.env, str(tmp_path))
    prog.reconcile_unknowns()
    (rid,) = prog.active
    assert prog.active[rid].cancelled_at is not None
    assert [r["why"] for r in log_actions(tmp_path) if r["action"] == "cancel"] == ["deadline"]


def test_grace_counts_only_cancelled_runs(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    world.duration = None
    prog.deadline = T0 + 3700
    prog.replay()
    prog.launch(prog.entries[0])
    world.clock.t = T0 + 3700
    real_cancel = world.run

    def no_cancel(argv: list[str], env: dict[str, str], cwd: str,
                  timeout: float | None = None) -> pp.Result:
        if "cancel" in argv:  # the cancel is sent but the run never ends
            world.calls.append(("cancel", argv, env))
            return pp.Result(0, cli_out({}))
        return real_cancel(argv, env, cwd, timeout)
    world.run = no_cancel  # type: ignore[method-assign]
    assert prog.run() == 3  # it waits the grace out, then flags the unconfirmed run
    assert world.clock.now() - (T0 + 3700) >= pp.CANCEL_GRACE_S


def test_plan_task_timeouts_are_about_twice_a_task() -> None:
    plan, es = pp.load_plan(PLAN_FILE, "all")
    for e in es:
        assert pp.timeout_issue(plan, e) is None, e.name
        assert pp.seconds_of(e.raw["timeout"]) >= 2 * pp.task_seconds(plan, e)
    by = {e.name: e for e in es}
    assert by["b5-rtx5080-d64-full"].raw["timeout"] == "60m"
    assert by["b5-rtx5080-d64-full"].raw["measure_min_s"] == 3600
    assert by["b4-rtx5080-mmax"].raw["timeout"] == "110m"
    e5 = pp.Entry("5", {**by["b5-rtx5080-d64-full"].raw, "timeout": "11h30m"})
    assert "a hung task bills" in (pp.timeout_issue(plan, e5) or "")
    e4 = pp.Entry("4", {**by["b4-rtx5080-mmax"].raw, "timeout": "45m"})
    assert "under 2x" in (pp.timeout_issue(plan, e4) or "")


def test_a_bad_timeout_is_flagged_in_a_dry_run_and_refused_for_real(tmp_path: Path) -> None:
    plan = json.loads(PLAN_FILE.read_text())
    plan["blocks"] = {"4": plan["blocks"]["4"][:1]}
    plan["blocks"]["4"][0]["timeout"] = "45m"
    p = tmp_path / "p.json"
    p.write_text(json.dumps(plan))
    out = io.StringIO()
    assert pp.main([str(p), "--block", "4", "--run-dir", str(tmp_path), "--dry-run"],
                   out=out) == 5
    assert "TIMEOUT: per-task timeout 45m is under 2x" in out.getvalue()
    world = FakeWorld(tmp_path, FakeClock())
    assert pp.main([str(p), "--block", "4", "--run-dir", str(tmp_path), *DEADLINE_16H],
                   runner=world, clock=world.clock) == 2 and world.calls == []


# I2: block 3 stops on time; matches per task stay under the limit


def test_block3_stops_on_time_and_every_entry_fits_the_match_limit() -> None:
    _, es = pp.load_plan(PLAN_FILE, "all")
    b3 = [e for e in es if e.block == "3"]
    assert {e.raw["measure_target_matches"] for e in b3} == {1_000_000_000}
    assert {e.raw["measure_max_s"] for e in b3} == {1200}
    for e in es:
        assert pp.matches_issue(e) is None, e.name
    assert max(pp.matches_per_task(e) for e in b3) == 4096  # K = 2^26 at 2^38 tries, D=52
    b2 = next(e for e in es if e.raw["group_size"] == "3072-5120" and e.raw["difficulty"] == 52)
    assert pp.k_max(b2) == 1024 * 5120  # a range is judged at its top


def test_an_entry_at_6000_matches_per_task_is_refused(tmp_path: Path) -> None:
    plan = json.loads(PLAN_FILE.read_text())
    e = dict(plan["blocks"]["3"][4])  # K = 2^26, 2^38 tries at D=52: 4,096 per task
    e["difficulty"] = 51  # 8,192 per task
    plan["blocks"] = {"3": [e]}
    p = tmp_path / "p.json"
    p.write_text(json.dumps(plan))
    out = io.StringIO()
    assert pp.main([str(p), "--block", "3", "--run-dir", str(tmp_path), "--dry-run"],
                   out=out) == 5
    assert "MATCHES/TASK: expects 8,192 matches per task" in out.getvalue()
    world = FakeWorld(tmp_path, FakeClock())
    assert pp.main([str(p), "--block", "3", "--run-dir", str(tmp_path), *DEADLINE_16H],
                   runner=world, clock=world.clock) == 2 and world.calls == []


# I4: an entry is launched at most once


def test_an_intent_record_precedes_the_launch_call(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    seen: list[dict[str, Any]] = []
    world.on_sweep = lambda argv: seen.append(log_actions(tmp_path)[-1])
    assert prog.run() == 0
    assert seen[0]["action"] == "launch_intent" and seen[0]["name"] == "a"
    assert seen[0]["key_seed"] == prog.entries[0].raw["key_seed"]


def test_a_launch_killed_mid_call_is_found_not_relaunched(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    prog.log("start")

    def killed(argv: list[str]) -> None:  # the orchestrator dies inside `lab sweep` ...
        raise KeyboardInterrupt
    world.on_sweep = killed
    with pytest.raises(KeyboardInterrupt):
        prog.run()
    world.on_sweep = None
    world.runs.clear()
    # ... while the detached sweep goes on and creates the run
    world.clock.t += 5
    world.run(pp.build_command(prog.plan, prog.entries[0]), prog.env, str(tmp_path))
    prog2 = pp.Programme(prog.plan, prog.entries, tmp_path, world, world.clock, prog.env)
    prog2.replay()
    assert "a" in prog2.unknown and prog2.ledger()["committed"] == 2.5
    assert prog2.run() == 0
    assert len(world.verbs("sweep")) == 2  # the killed call and the detached one: no third
    launches = [r for r in log_actions(tmp_path) if r["action"] == "launch"]
    assert [r["adopted"] for r in launches] == ["found on disk"]


def test_a_run_already_on_disk_is_adopted_before_its_launch(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a"), entry("b")])
    prog.log("start")
    # a run of "b" an earlier invocation started and never recorded
    world.clock.t += 10
    world.run(pp.build_command(prog.plan, prog.entries[1]), prog.env, str(tmp_path))
    world.clock.t += 10
    assert prog.run() == 0
    keys = [grid_of(a)["key_seed"] for a in world.verbs("sweep")]
    assert keys == [str(prog.entries[1].raw["key_seed"]), str(prog.entries[0].raw["key_seed"])]
    launches = {r["name"]: r for r in log_actions(tmp_path) if r["action"] == "launch"}
    assert launches["b"]["adopted"] == "found on disk before its launch"
    assert "adopted" not in launches["a"]


def test_a_second_run_of_a_launched_entry_is_booked_and_cancelled(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", budget=2.5)])
    world.duration = 5000.0
    prog.replay()
    prog.launch(prog.entries[0])
    world.clock.t += 30
    world.run(pp.build_command(prog.plan, prog.entries[0]), prog.env, str(tmp_path))
    prog.reconcile_unknowns()
    assert len(prog.active) == 2 and prog.ledger()["committed"] == 5.0
    dup = [a for a in prog.active.values() if a.cancelled_at is not None]
    assert len(dup) == 1 and 5 in prog._severity


def test_a_run_older_than_the_programme_is_never_adopted(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    old = run_id_at(T0 - 86400, 99)  # same key_seed, a day before the programme
    world.runs[old] = {"at": T0 - 86400, "cancelled": False, "argv": [],
                       "seed": str(prog.entries[0].raw["key_seed"])}
    world.write_manifest(old)
    assert prog.run() == 0
    assert len(world.verbs("sweep")) == 1 and old not in prog.budgets


def test_m7_a_new_run_without_the_key_is_not_adopted(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", budget=2.5)])
    world.sweep_mode = "none"
    prog.replay()
    prog.launch(prog.entries[0])
    other = run_id_at(world.clock.now(), 77)  # a hand-launched run: readable, other key
    world.runs[other] = {"at": world.clock.now(), "cancelled": False, "argv": [], "seed": "1"}
    world.write_manifest(other)
    unread = tmp_path / "runs" / run_id_at(world.clock.now(), 78)
    unread.mkdir(parents=True)  # a run whose manifest is not written yet
    world.clock.t += 600
    prog.reconcile_unknowns()
    assert other not in prog.budgets and "a" in prog.unknown  # unreadable: not released yet
    (unread / "manifest.json").write_text(json.dumps({"run": {}}))
    prog.reconcile_unknowns()
    assert "a" not in prog.unknown and not prog.active  # released; nothing adopted


def test_m6_unknown_launches_count_in_flight(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", machines=20), entry("b", machines=20)],
                       max_salad=30)
    world.sweep_mode = "none"
    prog.replay()
    prog.launch(prog.entries[0])
    assert prog.in_flight("salad") == 20 and not prog.fits_ceilings(prog.entries[1])


def test_a_second_orchestrator_on_the_run_dir_is_refused(tmp_path: Path) -> None:
    with open(tmp_path / "programme.lock", "a") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        world = FakeWorld(tmp_path, FakeClock())
        assert pp.main([str(PLAN_FILE), "--only", "b2-rtx3090-vast-d52", "--run-dir",
                        str(tmp_path), *DEADLINE_16H], runner=world, clock=world.clock) == 2
        assert world.calls == [] and not (tmp_path / "programme.jsonl").exists()
    world = FakeWorld(tmp_path, FakeClock())  # released: it runs
    assert pp.main([str(PLAN_FILE), "--only", "b2-rtx3090-vast-d52", "--run-dir",
                    str(tmp_path), *DEADLINE_16H], runner=world, clock=world.clock) == 0


# I5: data health


def test_a_run_with_no_counted_lines_is_cancelled_once_its_waits_run_out(tmp_path: Path) -> None:
    """Machines live, 0 counted lines: read at 20 min after the observed rent, re-read, then
    deferred until the first rent is HEALTH_MAX_WAIT_S old, then cancelled (a crash loop keeps
    its machines live, so live machines defer the verdict, never forever)."""
    prog, world = make(tmp_path, [entry("sick")])
    world.duration, world.lines = None, 0
    assert prog.run() == 5
    acts = log_actions(tmp_path)
    cancel = [r for r in acts if r["action"] == "cancel"]
    assert len(cancel) == 1 and "0 counted lines" in cancel[0]["why"]
    waits = [r for r in acts if r["action"] == "health_wait"]
    assert waits and all(r["machines_live"] == 3 for r in waits)
    rented = world.runs[cancel[0]["run_id"]]["at"] + pp.NO_RENT_S  # the observed first rent
    at = datetime.fromisoformat(cancel[0]["at"]).timestamp()
    assert pp.HEALTH_MAX_WAIT_S <= at - rented < pp.HEALTH_MAX_WAIT_S + pp.HEALTH_RECHECK_S + 60
    assert len(world.verbs("status")) <= 2 + 2 * (len(waits) + 1)  # never a status loop


def test_no_live_machines_cancel_once_the_first_rent_is_30_min_old(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("sick")])
    world.duration, world.lines, world.live = None, 0, 0
    assert pp.HEALTH_MIN_RENT_AGE_S == 30 * 60
    assert prog.run() == 5
    acts = log_actions(tmp_path)
    (cancel,) = [r for r in acts if r["action"] == "cancel"]
    rented = world.runs[cancel["run_id"]]["at"] + pp.NO_RENT_S
    at = datetime.fromisoformat(cancel["at"]).timestamp()
    assert pp.HEALTH_MIN_RENT_AGE_S <= at - rented < pp.HEALTH_MIN_RENT_AGE_S + 120
    waits = [r for r in acts if r["action"] == "health_wait"]
    assert waits and all(r["first_rent_age_s"] < 1800 and r["machines_live"] == 0 for r in waits)


def test_the_first_rent_is_read_from_fleet_state(tmp_path: Path) -> None:
    """A run whose fleet_state.json shows its first machine rented right at launch is judged
    at the first 0-lines read (that rent is already 30 min old), not later."""
    prog, world = make(tmp_path, [entry("sick")])
    world.duration, world.lines, world.live = None, 0, 0
    prog.replay()
    prog.launch(prog.entries[0])
    (rid,) = prog.active
    (tmp_path / "runs" / rid / "fleet_state.json").write_text(json.dumps({"machines": {
        "m01": {"rented_at": iso(T0 - 1)}, "m02": {"rented_at": iso(T0 + 300)}}}))
    a = prog.active[rid]
    assert prog.first_rent_at(a) == T0 - 1
    world.clock.t = T0 + pp.NO_RENT_S
    prog.check_health()  # the rent read
    world.clock.t = T0 + pp.NO_RENT_S + pp.NO_LINES_S
    prog.check_health()  # 0 lines, re-read, first rent 30 min old, nothing live: cancel
    assert a.cancelled_at == world.clock.now()


def test_a_reread_with_lines_is_no_cancel(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("late")])
    world.duration = None
    prog.replay()
    prog.launch(prog.entries[0])
    (rid,) = prog.active
    world.lines_seq = [0, 0, 4]  # rent read, then the 0-lines read, then the re-read
    world.clock.t = T0 + pp.NO_RENT_S
    prog.check_health()
    world.clock.t = T0 + pp.NO_RENT_S + pp.NO_LINES_S
    prog.check_health()
    a = prog.active[rid]
    assert a.cancelled_at is None and a.lines == 4
    assert [r["lines"] for r in log_actions(tmp_path) if r["action"] == "health"] == [4]


def test_a_terminal_state_skips_the_extra_wait_and_the_health_cancel(tmp_path: Path) -> None:
    """N1: the real status says "state". A terminal one is never cancelled for 0 lines (its
    wait finishes it), and a resumed terminal run gets no second lab wait."""
    prog, world = make(tmp_path, [entry("a")])
    world.lines, world.live, world.duration = 0, 0, 1500.0  # ends before the 0-lines verdict
    prog.replay()
    prog.launch(prog.entries[0])
    (rid,) = prog.active
    world.wait_rc = lambda rid: None  # type: ignore[method-assign]  # its wait not reaped yet
    world.clock.t = T0 + pp.NO_RENT_S
    prog.check_health()  # running, a machine: the observed rent
    assert prog.active[rid].rented_at == T0 + pp.NO_RENT_S
    world.clock.t = T0 + pp.NO_RENT_S + pp.HEALTH_MIN_RENT_AGE_S  # a 0-lines verdict is due
    doc = json.loads(world.run(prog.lab("status", rid), {}, str(tmp_path)).stdout)
    assert doc["state"] == "succeeded" and "status" not in doc
    assert doc["fleet"]["live"]["summary"]["lines"] == 0 and doc["fleet"]["machines_live"] == 0
    prog.check_health()
    assert world.verbs("cancel") == [] and 5 not in prog._severity
    assert not [r for r in log_actions(tmp_path) if r["action"] == "health_unreadable"]
    # a restart: the run is in the ledger, terminal, and is booked done without a new wait
    prog2 = pp.Programme(prog.plan, prog.entries, tmp_path, world, world.clock, prog.env)
    assert prog2.run() == 0
    assert len(world.verbs("wait")) == 1
    done = [r for r in log_actions(tmp_path) if r["action"] == "done"]
    assert [r["how"] for r in done] == ["terminal_on_resume"]


@pytest.mark.parametrize("mode", ["error", "truncated", "nofleet"])
def test_an_unreadable_status_is_never_a_health_verdict(tmp_path: Path, mode: str) -> None:
    """N2: an error answer (exit 1), a truncated document (whose last-object fallback is a
    nested object) and a status with no fleet block are unreadable: logged, no cancel, and
    read again at the next poll."""
    prog, world = make(tmp_path, [entry("a")])
    world.duration = None
    prog.replay()
    prog.launch(prog.entries[0])
    (rid,) = prog.active
    world.status_mode = mode
    if mode == "truncated":
        nested = pp.parse_json_out(world.status(rid).stdout)
        assert nested is not None and "job_id" not in nested
    for t in (pp.NO_RENT_S, pp.NO_RENT_S + 30):  # the rent read, then the next poll
        world.clock.t = T0 + t
        prog.check_health()
    assert world.verbs("cancel") == [] and 5 not in prog._severity
    bad = [r for r in log_actions(tmp_path) if r["action"] == "health_unreadable"]
    assert len(bad) == 2 and len(world.verbs("status")) == 2
    world.status_mode = "ok"  # readable again: the verdict goes on
    world.clock.t = T0 + pp.NO_RENT_S + 60
    prog.check_health()
    assert prog.active[rid].lines == world.lines


def test_an_unreadable_status_is_never_terminal(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a")])
    prog.replay()
    prog.launch(prog.entries[0])
    (rid,) = prog.active
    world.status_mode = "error"
    assert prog.status(rid) is None
    assert prog.read_status(rid)[1] == "lab status exit 1"


def test_n3_an_adopted_unknown_is_watched_with_its_clamped_max_s(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("a", measure_max_s=1200)])
    room = 700
    prog.deadline = T0 + pp.BOOT_ALLOWANCE_S + pp.END_MARGIN_S + room
    world.sweep_mode = "created"  # exit 124, but the run exists: adopted as found on disk
    prog.replay()
    prog.launch(prog.entries[0], prog.clamped_max_s(prog.entries[0]))
    prog.reconcile_unknowns()
    (a,) = prog.active.values()
    assert a.measure_max_s == room
    w = world.verbs("wait")[0]
    assert w[w.index("--timeout") + 1] == f"{int(room + pp.BOOT_ALLOWANCE_S + pp.WAIT_SLACK_S)}s"
    # and after a restart, the intent's clamp is what the replayed unknown carries
    log = tmp_path / "programme.jsonl"
    log.write_text("".join(x + "\n" for x in log.read_text().splitlines()
                           if json.loads(x)["action"] in ("launch_intent", "launch_unknown")))
    prog2 = pp.Programme(prog.plan, prog.entries, tmp_path, world, world.clock, prog.env)
    prog2.replay()
    assert prog2.unknown["a"].measure_max_s == room


def test_a_run_with_counted_lines_is_left_alone(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("ok")])
    world.duration = 3 * 3600.0
    assert prog.run() == 0
    acts = log_actions(tmp_path)
    assert not [r for r in acts if r["action"] == "cancel"]
    assert [r["lines"] for r in acts if r["action"] == "health"] == [5]
    assert len(world.verbs("status")) == 1  # one health read, then never again


def gated_plan(tmp_path: Path) -> Path:
    plan = json.loads(PLAN_FILE.read_text())
    b4 = entry("b4-one", key_seed=1)
    b5 = entry("b5-one", key_seed=2, requires_lines_from_block="4")
    plan["blocks"] = {"4": [b4], "5": [b5]}
    p = tmp_path / "gated.json"
    p.write_text(json.dumps(plan))
    return p


def test_block5_waits_for_block4_lines_then_launches(tmp_path: Path) -> None:
    plan, es = pp.load_plan(gated_plan(tmp_path), "all")
    world = FakeWorld(tmp_path, FakeClock())
    prog = pp.Programme(plan, es, tmp_path, world, world.clock, {"PATH": "/bin"})
    assert prog.run() == 0
    assert [grid_of(a)["key_seed"] for a in world.verbs("sweep")] == ["1", "2"]


def test_block5_is_refused_when_block4_recorded_no_lines(tmp_path: Path) -> None:
    plan, es = pp.load_plan(gated_plan(tmp_path), "all")
    world = FakeWorld(tmp_path, FakeClock())
    world.lines, world.duration = 0, 300.0  # block 4 ends before its health read: 0 lines
    prog = pp.Programme(plan, es, tmp_path, world, world.clock, {"PATH": "/bin"})
    assert prog.run() == 5
    assert [grid_of(a)["key_seed"] for a in world.verbs("sweep")] == ["1"]
    refused = [r for r in log_actions(tmp_path) if r["action"] == "refused"]
    assert refused[0]["name"] == "b5-one" and "no counted lines" in refused[0]["why"]


def test_block5_alone_reads_block4_lines_from_the_ledger(tmp_path: Path) -> None:
    plan, es = pp.load_plan(gated_plan(tmp_path), "4")
    world = FakeWorld(tmp_path, FakeClock())
    assert pp.Programme(plan, es, tmp_path, world, world.clock, {}).run() == 0
    plan, es5 = pp.load_plan(gated_plan(tmp_path), "5")
    assert pp.Programme(plan, es5, tmp_path, world, world.clock, {}).run() == 0
    assert len(world.verbs("sweep")) == 2


def test_k_override_is_bounded_at_2_to_26(tmp_path: Path) -> None:
    assert pp.parse_k("2^26") == 1 << 26
    with pytest.raises(pp.PlanError):
        pp.parse_k("2^28")
    assert pp.main([str(PLAN_FILE), "--block", "5", "--run-dir", str(tmp_path), "--dry-run",
                    "--k-override", "2^27"]) == 2


# I6, M8, M9


def test_plan_io_workers_is_64_in_every_launch(tmp_path: Path) -> None:
    plan = json.loads(PLAN_FILE.read_text())
    assert plan["io_workers"] == 64
    world = FakeWorld(tmp_path, FakeClock())
    assert pp.main([str(PLAN_FILE), "--only", "b2-rtx3090-vast-d52", "--run-dir",
                    str(tmp_path), *DEADLINE_16H], runner=world, clock=world.clock) == 0
    (env,) = [e for v, _, e in world.calls if v == "sweep"]
    assert env["LAB_FLEET_IO_WORKERS"] == "64"


def test_deadline_is_required_unless_dry_run(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, FakeClock())
    assert pp.main([str(PLAN_FILE), "--block", "2", "--run-dir", str(tmp_path)],
                   runner=world, clock=world.clock) == 2
    assert world.calls == []
    assert pp.main([str(PLAN_FILE), "--block", "2", "--run-dir", str(tmp_path), "--dry-run"],
                   out=io.StringIO()) == 0


def test_a_stale_watcher_refuses_a_salad_block(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("s1"), entry("v1", ["vast"]), entry("s2")])
    world.watcher = "fail"
    assert prog.run() == 5
    assert world.verbs("sweep") == []
    (doctor,) = world.verbs("doctor")
    assert doctor[doctor.index("doctor"):] == ["doctor", "--cloud", "fleet", "--providers",
                                               "salad", "--json", "--no-cache"]
    refused = next(r for r in log_actions(tmp_path) if r["action"] == "refused")
    assert refused["names"] == ["s1", "v1", "s2"] and "heartbeat" in refused["why"]


@pytest.mark.parametrize("watcher", ["ok", "skip", None])
def test_a_fresh_or_unreadable_watcher_lets_the_block_run(tmp_path: Path,
                                                          watcher: str | None) -> None:
    prog, world = make(tmp_path, [entry("s1"), entry("s2")])
    world.watcher = watcher
    assert prog.run() == 0
    assert len(world.verbs("doctor")) == 1 and len(world.verbs("sweep")) == 2


def test_a_vast_only_block_reads_no_watcher(tmp_path: Path) -> None:
    prog, world = make(tmp_path, [entry("v1", ["vast"])])
    assert prog.run() == 0 and world.verbs("doctor") == []


# --only


def test_only_runs_one_entry_and_books_it_in_the_ledger(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, FakeClock())
    name = "b2-rtx3090-salad-d52"
    assert pp.main([str(PLAN_FILE), "--only", name, "--run-dir", str(tmp_path),
                    *DEADLINE_16H], runner=world, clock=world.clock) == 0
    (argv,) = world.verbs("sweep")
    assert grid_of(argv)["key_seed"] == "6402"
    assert len(world.verbs("wait")) == 1 and len(world.verbs("doctor")) == 1
    plan, es = pp.load_plan(PLAN_FILE, "all")
    prog = pp.Programme(plan, es, tmp_path, world, world.clock, {})
    prog.replay()
    assert name in prog.launched and prog.ledger()["spent"] == world.spent
    # the full programme on the same run dir does not launch it again
    world2 = FakeWorld(tmp_path, world.clock)
    prog2 = pp.Programme(plan, [e for e in es if e.block == "2"][:2], tmp_path, world2,
                         world.clock, {})
    assert prog2.run() == 0
    assert [grid_of(a)["key_seed"] for a in world2.verbs("sweep")] == ["6401"]


def test_only_refuses_a_name_the_plan_does_not_have(tmp_path: Path) -> None:
    world = FakeWorld(tmp_path, FakeClock())
    assert pp.main([str(PLAN_FILE), "--only", "b2-no-such-run", "--run-dir", str(tmp_path),
                    *DEADLINE_16H], runner=world, clock=world.clock) == 2
    assert world.calls == []
    assert pp.main([str(PLAN_FILE), "--block", "3", "--only", "b2-rtx3090-salad-d52",
                    "--run-dir", str(tmp_path), "--dry-run"], out=io.StringIO()) == 2
    out = io.StringIO()
    assert pp.main([str(PLAN_FILE), "--only", "b2-rtx3090-salad-d52", "--run-dir",
                    str(tmp_path), "--dry-run"], out=out) == 0
    assert "[b2-rtx3090-salad-d52]" in out.getvalue() and "# block 2: 1 runs, $2.5" in out.getvalue()
