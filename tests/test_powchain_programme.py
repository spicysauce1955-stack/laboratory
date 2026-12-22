"""scripts/powchain_programme.py against a fake runner and a fake clock: no subprocess, no
cloud, no spending."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("powchain_programme",
                                               REPO / "scripts/powchain_programme.py")
assert _spec is not None and _spec.loader is not None
pp = importlib.util.module_from_spec(_spec)
sys.modules["powchain_programme"] = pp
_spec.loader.exec_module(pp)

PLAN_FILE = REPO / "scripts/powchain_programme_d64.json"
T0 = 1_800_000_000.0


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
    """Records every call. A run ends ``duration`` s after its launch (never, if None) with
    ``spent`` in its manifest; a cancel ends it at once. ``rents`` False = it never rents."""

    def __init__(self, run_dir: Path, clock: FakeClock) -> None:
        self.run_dir, self.clock = run_dir, clock
        self.calls: list[tuple[str, list[str], dict[str, str]]] = []
        self.runs: dict[str, dict[str, Any]] = {}
        self.duration: float | None = 100.0
        self.spent = 1.0
        self.rents = True
        self.wait_exit = 0
        self.n = 0
        self.sweep_mode = "ok"  # ok | none (fails, no run) | created (fails, run exists)
        self.list_ok = True
        self.timeouts: list[float | None] = []

    # runner protocol
    def run(self, argv: list[str], env: dict[str, str], cwd: str,
            timeout: float | None = None) -> pp.Result:
        verb = argv[argv.index("lab") + 1]
        self.calls.append((verb, argv, env))
        assert cwd == str(self.run_dir)
        if verb == "sweep":
            self.timeouts.append(timeout)
            if self.sweep_mode == "none":
                return pp.Result(124, "", "timed out")
            self.n += 1
            rid = f"20261222-1200{self.n:02d}-aaaa{self.n:02d}"
            self.runs[rid] = {"at": self.clock.now(), "cancelled": False, "argv": argv}
            if self.sweep_mode == "created":
                seed = next(a.split("=")[1] for a in argv if a.startswith("key_seed="))
                d = self.run_dir / "runs" / rid
                d.mkdir(parents=True)
                (d / "manifest.json").write_text(json.dumps(
                    {"run": {"resolved_config": {"grid": {"key_seed": [seed]}}}}))
                return pp.Result(124, "", "timed out")
            return pp.Result(0, json.dumps({"sweep_id": rid, "count": 1, "job_ids": [rid]}))
        if verb == "list":
            if not self.list_ok:
                return pp.Result(1, "boom")
            return pp.Result(0, json.dumps({"jobs": [{"job_id": r} for r in self.runs]}))
        rid = argv[argv.index(verb) + 1]
        if verb == "cancel":
            self.runs[rid]["cancelled"] = True
            self.finish(rid)
            return pp.Result(0, "{}")
        if verb == "status":
            done = self.is_done(rid)
            return pp.Result(0, json.dumps({
                "status": "cancelled" if self.runs[rid]["cancelled"] else (
                    "succeeded" if done else "running"),
                "fleet": {"machines_total": 3 if self.rents else 0}}))
        raise AssertionError(argv)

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

    def finish(self, rid: str) -> None:
        d = self.run_dir / "runs" / rid
        d.mkdir(parents=True, exist_ok=True)
        (d / "manifest.json").write_text(json.dumps({"fleet": {"spent_usd": self.spent}}))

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
                      ("--salad-priority", "batch"), ("--budget", "2.5"), ("--timeout", "40m"),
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
    prog.finish(prog.active[rid], "terminal")  # no manifest was ever written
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
    assert prog.run() == 0
    cancel = [r for r in log_actions(tmp_path) if r["action"] == "cancel"]
    assert len(cancel) == 1 and "rented nothing" in cancel[0]["why"]
    run_at = world.runs[cancel[0]["run_id"]]["at"]
    assert world.clock.now() - run_at >= 600


def test_deadline_stops_launching_and_cancels(tmp_path: Path) -> None:
    es = [entry("a"), entry("b"), entry("c")]
    prog, world = make(tmp_path, es, max_salad=3)  # one at a time
    world.duration = None
    prog.deadline = T0 + 1000
    assert prog.run() == 4
    assert len(world.verbs("sweep")) == 1  # b and c never launched
    assert len(world.verbs("cancel")) == 1
    acts = [r["action"] for r in log_actions(tmp_path)]
    assert "deadline" in acts and "skipped" in acts
    assert world.clock.now() >= T0 + 1000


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
    assert pp.main([str(p), "--block", "2", "--run-dir", str(tmp_path)],
                   runner=FakeWorld(tmp_path, FakeClock())) == 2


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
