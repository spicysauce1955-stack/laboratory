"""The fleet evaluation harness (``scripts/fleet_eval.py``): its baseline rule, aggregation, the
between-runs survivor check and the money cap.

Nothing here reaches Vast or runs a benchmark: every ``lab`` command goes through an injected
runner that writes fake run files, and every Vast call goes to :class:`FakeVast`.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes.fake_vast import FakeVast
from lab.backends.skypilot import cluster_name_for
from lab.fleet.vast import Offer, VastFleet, offer_from_vast

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("fleet_eval", REPO / "scripts/fleet_eval.py")
assert _spec is not None and _spec.loader is not None
fe = importlib.util.module_from_spec(_spec)
sys.modules["fleet_eval"] = fe  # dataclasses resolve their module by name
_spec.loader.exec_module(fe)

PROJ = "laboratory"
OPT = "20261218-100000-aaa111"
BASE = "20261218-110000-bbb222"
OPT2 = "20261218-120000-ccc333"
BASE2 = "20261218-130000-ddd444"
SIBLING = "20261218-090000-eee555"
FOREIGN = "lab-break-hashes-20261216-161551-f8f88d-m01"
W = float(2**37)  # one task's modmults
T0 = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
WORKLOAD = "seeds=0-3;work=137438953472;batch=65536;timeout=120m"  # the protocol's timeout


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


def offer(i: int, gpu: str, dph: float, num_gpus: int = 1) -> Offer:
    o = offer_from_vast({
        "id": i, "machine_id": 5000 + i, "gpu_name": gpu, "num_gpus": num_gpus,
        "dph_total": dph, "reliability": 0.99, "cuda_max_good": 12.9, "disk_space": 100.0,
        "inet_down_cost": 0.005,
    })
    assert o is not None
    return o


def raw_offer(i: int, gpu: str, dph: float, num_gpus: int = 1) -> dict[str, Any]:
    return {
        "id": i, "machine_id": 5000 + i, "gpu_name": gpu, "num_gpus": num_gpus,
        "dph_total": dph, "reliability": 0.99, "cuda_max_good": 12.9, "disk_space": 100.0,
        "inet_down_cost": 0.005,
    }


def label(run_id: str, n: int = 1, project: str = PROJ) -> str:
    return f"{cluster_name_for(run_id, project=project)}-m{n:02d}"


def fleet(fake: FakeVast) -> VastFleet:
    return VastFleet(fake, min_interval_s=0.0, sleep=lambda s: None)


# ------------------------------------------------------------------------------- fake run files


def machine(gpu: str, dph: float, rented: float, ready: float | None, ended: float | None,
            *, billed: float | None = None, unseen: bool = False,
            end_reason: str | None = None) -> dict[str, Any]:
    """A machine record as the loop saves it. Listed, so billed at ``billed`` (default: its
    offer) unless ``unseen``: no listing showed its price, so money counts it at x 1.10 (R39)."""
    return {
        "key": "", "instance_id": 1, "offer_id": 1, "vast_machine_id": 1, "gpu_name": gpu,
        "offer_dph": dph, "billed_dph": None if unseen else (dph if billed is None else billed),
        "rented_at": at(rented),
        "ready_at": at(ready) if ready is not None else None,
        "ended_at": at(ended) if ended is not None else None, "end_reason": end_reason,
        "slice_usd": 1.0, "deadline_at": at(120), "phase": "ended" if ended else "running",
        "consecutive_task_failures": 0, "cycles_verified": 0.0, "destroy_outcome": "confirmed",
    }


def attempt(m: str, start: float, end: float, outcome: str = "ok", n: int = 1,
            cycles: float | None = W) -> dict[str, Any]:
    return {"n": n, "machine_key": m, "started_at": at(start), "ended_at": at(end),
            "outcome": outcome, "cycles": cycles if outcome == "ok" else None, "exit_code": 0}


def write_run(
    runs: Path,
    run_id: str,
    *,
    mode: str = "optimize",
    machines: dict[str, dict[str, Any]],
    tasks: dict[str, dict[str, Any]],
    decisions: list[dict[str, Any]],
    status: str = "succeeded",
    ended: float = 31.0,
    spent: float | None = None,
    end_reason: str | None = None,
    task_files: dict[str, dict[str, Any]] | None = None,
    skip: tuple[str, ...] = (),
    budget: float = 8.0,
    max_machines: int = 20,
    manifest_extra: dict[str, Any] | None = None,
    billing_tail_s: int = 0,
) -> Path:
    """A run's files. ``billing_tail_s`` is 0 by default so the hand-computed spends below are
    $/h x rented time; the tail (and R39's unseen price) are tested on their own."""
    d = runs / run_id
    d.mkdir(parents=True, exist_ok=True)
    for k, m in machines.items():
        m["key"] = k
    verified = [t for t in tasks.values() if t["state"] == "verified"]
    failed = [t for t in tasks.values() if t["state"] == "failed"]
    manifest = {
        "job_id": run_id, "sweep_id": run_id, "created_at": at(0), "started_at": at(0),
        "ended_at": at(ended), "status": status, "end_reason": end_reason,
        "teardown_status": "succeeded",
        "fleet": {
            "tasks_total": len(tasks), "tasks_verified": len(verified),
            "tasks_failed": len(failed), "cycles_verified": W * len(verified),
            "spent_usd": spent, "committed_usd": spent or 0.0, "machines_total": len(machines),
            "machines_live": 0, "stopped_reason": end_reason,
        },
        **(manifest_extra or {}),
    }
    spec = {
        "run_id": run_id, "project": PROJ, "command": "python experiments/modmult/modmult.py",
        "uv_project": "experiments/modmult", "budget_usd": budget, "mode": mode,
        "max_machines": max_machines, "billing_tail_s": billing_tail_s,
        "image": "vastai/base-image:cuda-12.8.1-auto", "disk_gb": 30,
        "verifier": "experiments/modmult/verify.py:check", "cycles_metric": "modmults",
        # as lab sweep builds them from WORKLOAD: one per (cell, seed), the cell's items as argv
        "tasks": [{"task_id": t, "overrides": ["work=137438953472", "batch=65536"], "seed": i,
                   "cycles": W} for i, t in enumerate(tasks)],
    }
    state = {"spec_digest": "x", "machines": machines,
             "tasks": {k: {"task_id": k, **v} for k, v in tasks.items()},
             "next_machine_index": len(machines) + 1, "stopped_reason": end_reason}
    files = {"manifest.json": manifest, "fleet_spec.json": spec, "fleet_state.json": state}
    for name, obj in files.items():
        if name not in skip:
            (d / name).write_text(json.dumps(obj))
    if "fleet_decisions.jsonl" not in skip:
        (d / "fleet_decisions.jsonl").write_text(
            "".join(json.dumps(x) + "\n" for x in decisions)
        )
    for tid, tf in (task_files or {}).items():
        td = d / "tasks" / tid
        td.mkdir(parents=True, exist_ok=True)
        (td / "metrics.jsonl").write_text(
            json.dumps({"name": "modmults", "value": W, "step": 1}) + "\n"
            + json.dumps({"name": "modmults_per_s", "value": tf["rate"], "step": 1}) + "\n"
        )
        if tf.get("passed") is not None:
            (td / "verification.json").write_text(json.dumps({"passed": tf["passed"]}))
        if tf.get("kernel") == "gpu-cgbn":
            (td / "gpu.json").write_text(json.dumps(
                {"device": "dev", "cgbn_commit": "114601b", "kernel_modmults_per_s": tf["rate"]}
            ))
        (td / "result.json").write_text(json.dumps({"results_hex": ["ab" * 256] * 4}))
    return d


def decision(minutes: float, kind: str, target: str | None, reason: str,
             **numbers: float) -> dict[str, Any]:
    return {"at": at(minutes), "kind": kind, "target": target, "reason": reason,
            "numbers": numbers}


def full_optimised_run(runs: Path, run_id: str = OPT, **kw: Any) -> Path:
    """4 tasks, all verified by minute 15; one dead launch; spend 0.40 per the manifest."""
    machines = {
        "m01": machine("RTX 3090", 0.18, 0, 5, 30, billed=0.20),
        "m02": machine("RTX 4090", 0.60, 0, 6, 25),
        "m03": machine("GTX 1080", 0.10, 0, None, 20, end_reason="dead launch"),
    }
    tasks = {
        "c0-s0": {"state": "verified", "attempts": [attempt("m01", 5, 10)]},
        "c0-s1": {"state": "verified", "attempts": [attempt("m02", 6, 8)]},
        "c0-s2": {"state": "verified",
                  "attempts": [attempt("m02", 6, 7, outcome="wrong"), attempt("m02", 8, 10, n=2)]},
        "c0-s3": {"state": "verified", "attempts": [attempt("m01", 10, 15)]},
    }
    decisions = [
        decision(0, "rent", "m01", "opening spread: RTX 3090 is unmeasured"),
        decision(0, "rent", "m02", "opening spread: RTX 4090 is unmeasured"),
        decision(0, "rent", "m03", "opening spread: GTX 1080 is unmeasured"),
        decision(10, "assign", "m01", "m01 is idle", predicted_finish_s=360.0,
                 projected_total=0.5),
        decision(20, "destroy", "m03", "dead launch: no heartbeat within the boot allowance"),
        decision(25, "release", "m02", "no task pending", projected_total=0.42),
        decision(30, "stop_all", None, "all tasks verified"),
    ]
    files = {
        "c0-s0": {"rate": 4.5e8, "passed": True, "kernel": "gpu-cgbn"},
        "c0-s1": {"rate": 9.9e8, "passed": True, "kernel": "gpu-cgbn"},
        "c0-s2": {"rate": 9.8e8, "passed": True, "kernel": "gpu-cgbn"},
        "c0-s3": {"rate": 4.6e8, "passed": True, "kernel": "gpu-cgbn"},
    }
    kw.setdefault("spent", 0.40)
    return write_run(runs, run_id, machines=machines, tasks=tasks, decisions=decisions,
                     task_files=files, **kw)


def partial_baseline_run(runs: Path, run_id: str = BASE, **kw: Any) -> Path:
    """Fixed 2 x T4; budget ran out with 2/4 tasks verified and one task failed."""
    machines = {
        "m01": machine("Tesla T4", 0.116, 0, 8, 60),
        "m02": machine("Tesla T4", 0.116, 0, 9, 60),
    }
    tasks = {
        "c0-s0": {"state": "verified", "attempts": [attempt("m01", 8, 24)]},
        "c0-s1": {"state": "verified", "attempts": [attempt("m02", 9, 40)]},
        "c0-s2": {"state": "failed", "attempts": [
            attempt("m01", 24, 30, outcome="failed"), attempt("m02", 40, 45, "failed", n=2),
            attempt("m01", 45, 50, "failed", n=3)]},
        "c0-s3": {"state": "pending", "attempts": []},
    }
    decisions = [
        decision(0, "rent", "m01", "fixed fleet: 2 x Tesla T4"),
        decision(0, "rent", "m02", "fixed fleet: 2 x Tesla T4"),
        decision(60, "stop_all", None, "budget exhausted"),
    ]
    files = {"c0-s0": {"rate": 1.5e8, "passed": True, "kernel": "gpu-cgbn"},
             "c0-s1": {"rate": 1.4e8, "passed": True, "kernel": "gpu-cgbn"}}
    kw.setdefault("spent", 0.232)
    return write_run(runs, run_id, mode="fixed", machines=machines, tasks=tasks,
                     decisions=decisions, task_files=files, status="failed", ended=61,
                     end_reason="budget exhausted: 2/4 tasks verified", **kw)


# ------------------------------------------------------------------------------- workload spec


def test_parse_workload_builds_sweep_args() -> None:
    wl = fe.parse_workload(WORKLOAD)
    assert wl.n_tasks() == 4
    assert wl.total_work() == 4 * W
    args = wl.sweep_args()
    assert args[args.index("--seeds") + 1] == "0-3"
    assert "work=137438953472" in args and "batch=65536" in args
    assert args[args.index("--timeout") + 1] == "120m"


@pytest.mark.parametrize("bad", [
    "work=137438953472;batch=65536",                 # no seeds
    "seeds=0-3;batch=65536",                         # no work
    "seeds=0-3;work=100000;batch=65536",             # work not a multiple of batch
    "seeds=0-3;work=137438953472;batch=65536;oops",  # not key=value
])
def test_parse_workload_refuses(bad: str) -> None:
    with pytest.raises(ValueError):
        fe.parse_workload(bad)


def test_parse_workload_defaults_batch_to_65536() -> None:
    wl = fe.parse_workload("seeds=0,1;work=131072")
    assert wl.grid["batch"] == ["65536"]


# ------------------------------------------------------------------------------- baseline rule


def test_baseline_picks_cheapest_single_gpu_model_and_ignores_multi_gpu() -> None:
    offers = [
        offer(1, "RTX 3090", 0.05, num_gpus=2),  # cheaper, but a 2-GPU box: never the baseline
        offer(2, "RTX 3060", 0.13),
        offer(3, "Tesla T4", 0.116),
        offer(4, "Tesla T4", 0.14),
    ]
    plan = fe.baseline_rule(offers, budget_usd=8.0, t_opt_hours=10.0)
    assert plan.gpu_name == "Tesla T4"
    assert plan.dph_cheapest == pytest.approx(0.116)
    assert plan.offers_considered == 3
    assert plan.offers_of_model == 2


def test_baseline_floors_the_machine_count() -> None:
    plan = fe.baseline_rule([offer(1, "Tesla T4", 0.116)], budget_usd=8.0, t_opt_hours=10.0)
    assert plan.machines_raw == 6  # 8 / (0.116 * 10) = 6.9
    assert plan.machines == 6 and not plan.capped


def test_baseline_floor_survives_float_rounding() -> None:
    # 8 / (0.2 * 10/3) is 11.999999999999998 in floating point; the rule means 12.
    plan = fe.baseline_rule([offer(1, "X", 0.2)], budget_usd=8.0, t_opt_hours=10 / 3)
    assert plan.machines == 12


def test_baseline_has_a_minimum_of_one_machine() -> None:
    plan = fe.baseline_rule([offer(1, "Tesla T4", 0.116)], budget_usd=0.5, t_opt_hours=10.0)
    assert plan.machines_raw == 0 and plan.machines == 1


def test_baseline_is_capped_at_20() -> None:
    plan = fe.baseline_rule([offer(1, "Tesla T4", 0.116)], budget_usd=8.0, t_opt_hours=0.5)
    assert plan.machines_raw == 137 and plan.machines == 20 and plan.capped


def test_baseline_cap_can_be_lowered() -> None:
    plan = fe.baseline_rule([offer(1, "T4", 0.116)], budget_usd=8.0, t_opt_hours=0.5, cap=8)
    assert plan.machines == 8 and plan.capped


def test_baseline_refuses_without_single_gpu_offers_or_a_duration() -> None:
    with pytest.raises(ValueError):
        fe.baseline_rule([offer(1, "RTX 3090", 0.05, num_gpus=2)], budget_usd=8.0,
                         t_opt_hours=1.0)
    with pytest.raises(ValueError):
        fe.baseline_rule([offer(1, "T4", 0.1)], budget_usd=8.0, t_opt_hours=0.0)


# ------------------------------------------------------------------------------- money cap


def test_money_refusal_is_inclusive_of_the_cap() -> None:
    assert fe.money_refusal(spent_so_far=92.0, budget=8.0, cap=100.0) is None
    assert fe.money_refusal(spent_so_far=92.01, budget=8.0, cap=100.0) is not None
    assert fe.money_refusal(spent_so_far=80.0, budget=8.0, cap=100.0, committed=12.5)


# ------------------------------------------------------------------------------- aggregation


def _goal_run(tmp_path: Path, end_reason: str, verified: int, total: int) -> dict[str, Any]:
    tasks = {f"c0-s{i}": {"state": "verified" if i < verified else "pending",
                          "attempts": [attempt("m01", 1, 5)] if i < verified else []}
             for i in range(total)}
    d = write_run(tmp_path, OPT, machines={"m01": machine("RTX 4080", 0.25, 0, 1, 6)},
                  tasks=tasks, decisions=[], end_reason=end_reason,
                  status="failed" if end_reason.startswith("goal not") else "succeeded")
    return fe.summarize_run(fe.load_run(d), bin_s=300)


def test_goal_reached_is_a_completed_run_though_tasks_are_unverified(tmp_path: Path) -> None:
    s = _goal_run(tmp_path, "goal reached: all 8 groups solved; 2/4 tasks verified, "
                  "the rest not needed", 2, 4)
    assert s["goal"] == "reached" and s["complete"] and s["tasks_verified"] == 2


def test_goal_not_reached_is_failed_though_every_task_verified(tmp_path: Path) -> None:
    s = _goal_run(tmp_path, "goal not reached: all 4 tasks verified; solved 3/8", 4, 4)
    assert s["goal"] == "not_reached" and not s["complete"]


def test_a_static_run_has_no_goal(tmp_path: Path) -> None:
    s = _goal_run(tmp_path, "all 4 tasks verified", 4, 4)
    assert s["goal"] is None and s["complete"]


def test_summary_of_a_complete_optimised_run(tmp_path: Path) -> None:
    s = fe.summarize_run(fe.load_run(full_optimised_run(tmp_path)), bin_s=300)
    assert s["missing"] == []
    assert s["tasks_verified"] == 4 and s["tasks_total"] == 4 and s["complete"]
    assert s["t_last_verified_s"] == pytest.approx(15 * 60)
    assert s["wall_s"] == pytest.approx(31 * 60)
    assert s["spent_usd"] == pytest.approx(0.40)  # the larger of the two figures
    # state-derived spend: 0.20*0.5h + 0.60*25/60 h + 0.10*20/60 h
    assert s["spent_state_usd"] == pytest.approx(0.10 + 0.25 + 0.10 / 3)
    assert s["spent_manifest_usd"] == pytest.approx(0.40)
    assert any("spend disagrees" in p for p in s["problems"])  # 0.40 vs 0.383
    # r_avg for the sizing formula: the mean per-task rate over every verified task
    assert s["task_rate_mean_gmodmults_per_s"] == pytest.approx((0.45 + 0.99 + 0.98 + 0.46) / 4)
    assert s["usd_per_gmodmult"] == pytest.approx(0.40 / (4 * W / 1e9))
    assert s["avg_gmodmults_per_s"] == pytest.approx(4 * W / 900 / 1e9)
    # dead launches: the machine that never became ready, and what it cost
    assert s["dead_launches"]["count"] == 1
    assert s["dead_launches"]["usd"] == pytest.approx(0.10 / 3)
    assert set(s["gpu_models"]) == {"RTX 3090", "RTX 4090", "GTX 1080"}
    m3090 = s["gpu_models"]["RTX 3090"]
    assert m3090["tasks_verified"] == 2
    assert m3090["median_task_gmodmults_per_s"] == pytest.approx(0.455)
    assert m3090["kernels"] == {"gpu-cgbn": 2}
    # every answer was checked: verifier configured, self-checks present and passed
    ans = s["answers"]
    assert ans["all_checked"] and ans["wrong_results"] == 1 and ans["self_check_passed"] == 4
    # modmults/s over time: tasks spread over their attempt windows, 5-minute bins
    series = s["rate_series"]
    assert series[0]["gmodmults_per_s"] == 0.0
    assert series[1]["gmodmults_per_s"] == pytest.approx(3 * W / 300 / 1e9)
    assert series[2]["gmodmults_per_s"] == pytest.approx(W / 300 / 1e9)
    assert series[0]["rents"] == 3 and series[0]["machines_live"] == 3
    assert series[5]["releases"] == 1  # m02 released at minute 25
    # optimiser signals
    opt = s["optimiser"]
    assert opt["rents"] == 3 and opt["releases"] == 1 and opt["destroys"] == 1
    assert opt["exploration_usd"] == pytest.approx(s["spent_state_usd"])
    assert opt["exploration_frac_of_budget"] == pytest.approx(s["spent_state_usd"] / 8.0)
    pred = opt["finish_prediction"]
    assert pred["first"]["error_s"] == pytest.approx(60.0)  # predicted 16 min, actual 15 min
    assert opt["projected_total"]["last"]["value"] == pytest.approx(0.42)


def test_state_spend_is_the_core_spent_definition(tmp_path: Path) -> None:
    """R13: one definition of spent. The state-derived spend is the decision core's
    ``MachineRecord.spent_usd`` -- billed $/h (or the offer's x 1.10 while unseen, R39) x time
    rented, plus the run's billing tail once ended -- so a healthy run's manifest and state
    agree, and "spend disagrees" means a real disagreement."""
    machines = {
        "m01": machine("RTX 3090", 0.18, 0, 5, 30, billed=0.20),  # seen above its offer
        "m02": machine("RTX 4090", 0.60, 0, 6, 25, unseen=True),  # never priced by a listing
    }
    tasks = {"c0-s0": {"state": "verified", "attempts": [attempt("m01", 5, 10)]}}
    # $0.20 x (30 + 10) min + $0.66 x (25 + 10) min: the 600 s tail on both
    core = 0.20 * 40 / 60 + 0.60 * 1.10 * 35 / 60
    d = write_run(tmp_path, OPT, machines=machines, tasks=tasks, decisions=[], spent=core,
                  billing_tail_s=600)
    s = fe.summarize_run(fe.load_run(d))
    assert s["spent_state_usd"] == pytest.approx(core)
    assert s["spent_manifest_usd"] == pytest.approx(core)
    assert not [p for p in s["problems"] if "spend disagrees" in p], s["problems"]
    # the old re-derivation ($/h x rented time, no tail, the offer when unseen) is 31% lower
    assert 0.20 * 30 / 60 + 0.60 * 25 / 60 < 0.69 * core
    # a manifest that leaves the tail out is a real disagreement
    d2 = write_run(tmp_path / "b", OPT, machines=machines, tasks=tasks, decisions=[],
                   spent=0.20 * 30 / 60 + 0.60 * 25 / 60, billing_tail_s=600)
    assert any("spend disagrees" in p for p in fe.summarize_run(fe.load_run(d2))["problems"])
    # a record the core cannot read has no spend, and says so
    bad = {**machines, "m03": {"key": "m03", "gpu_name": "RTX 3060"}}
    d3 = write_run(tmp_path / "c", OPT, machines=bad, tasks=tasks, decisions=[], spent=core,
                   billing_tail_s=600)
    s3 = fe.summarize_run(fe.load_run(d3))
    assert s3["spent_state_usd"] == pytest.approx(core)
    assert any("m03's record is unreadable" in p for p in s3["problems"])


def test_summary_of_a_partially_failed_run(tmp_path: Path) -> None:
    s = fe.summarize_run(fe.load_run(partial_baseline_run(tmp_path)), bin_s=300)
    assert not s["complete"]
    assert s["tasks_verified"] == 2 and s["tasks_failed"] == 1 and s["tasks_total"] == 4
    assert s["status"] == "failed" and "budget exhausted" in s["end_reason"]
    assert s["t_last_verified_s"] == pytest.approx(40 * 60)
    assert s["usd_per_gmodmult"] == pytest.approx(0.232 / (2 * W / 1e9))
    assert s["dead_launches"]["count"] == 0
    assert s["gpu_models"]["Tesla T4"]["machines"] == 2
    assert s["answers"]["all_checked"]  # the two verified answers were checked


def test_summary_names_missing_files_instead_of_crashing(tmp_path: Path) -> None:
    d = full_optimised_run(
        tmp_path, skip=("fleet_state.json", "fleet_decisions.jsonl", "fleet_spec.json")
    )
    s = fe.summarize_run(fe.load_run(d))
    assert {"fleet_state.json", "fleet_decisions.jsonl", "fleet_spec.json"} <= set(s["missing"])
    # what the manifest alone carries is still reported
    assert s["tasks_verified"] == 4 and s["spent_usd"] == pytest.approx(0.40)
    assert s["t_last_verified_s"] is None and s["rate_series"] == []
    assert not s["answers"]["all_checked"]  # no spec: cannot show a verifier ran


def test_summary_of_an_absent_run_dir(tmp_path: Path) -> None:
    s = fe.summarize_run(fe.load_run(tmp_path / "nope"))
    assert "manifest.json" in s["missing"] and s["spent_usd"] is None


def test_corrupt_decision_lines_are_skipped_and_named(tmp_path: Path) -> None:
    d = full_optimised_run(tmp_path)
    with (d / "fleet_decisions.jsonl").open("a") as f:
        f.write("{not json\n")
    rf = fe.load_run(d)
    assert len(rf.decisions) == 7
    assert any("fleet_decisions.jsonl" in p for p in rf.problems)


def test_decision_targets_name_machines_by_str_ids_whole() -> None:
    """A decision's target may name an offer or instance instead of a machine key: Vast's int
    ids by their number, the other providers' prefixed str ids whole -- never by the digits in
    them, which could be any Vast id."""
    machines = {
        "m01": {"offer_id": 1734696000, "instance_id": 5001},
        "m02": {"offer_id": "salad:cls:batch@1734696000#1", "instance_id": "salad:lab-x-m02"},
    }
    assert fe._machine_for_target("instance 5001", machines) == "m01"
    assert fe._machine_for_target(1734696000, machines) == "m01"
    assert fe._machine_for_target("salad:lab-x-m02", machines) == "m02"
    assert fe._machine_for_target("instance salad:lab-x-m02", machines) == "m02"
    assert fe._machine_for_target("salad:cls:batch@1734696000#1", machines) == "m02"
    assert fe._machine_for_target("salad:cls:batch@1734696000#2", machines) is None
    assert fe._machine_for_target("instance runpod:pod-5001", machines) is None
    assert fe._machine_for_target("m03", machines) is None


def test_snapshot_copies_small_files_only(tmp_path: Path) -> None:
    src = full_optimised_run(tmp_path / "runs")
    dest = tmp_path / "snap"
    fe.snapshot_run(src, dest)
    assert (dest / "manifest.json").exists() and (dest / "fleet_state.json").exists()
    assert (dest / "tasks/c0-s0/metrics.jsonl").exists()
    assert not (dest / "tasks/c0-s0/result.json").exists()  # tens of MB of hex per task
    s1 = fe.summarize_run(fe.load_run(src))
    s2 = fe.summarize_run(fe.load_run(dest))
    assert s1["usd_per_gmodmult"] == s2["usd_per_gmodmult"]
    assert s1["gpu_models"] == s2["gpu_models"]  # machine_key survives (lab.redact would mask it)


def test_snapshot_strips_presigned_url_queries(tmp_path: Path) -> None:
    src = full_optimised_run(tmp_path / "runs")
    with (src / "fleet_decisions.jsonl").open("a") as f:
        f.write(json.dumps(decision(31, "skip", None,
                                    "put https://r2.example/b/k?X-Amz-Signature=deadbeef1234")) + "\n")
    fe.snapshot_run(src, tmp_path / "snap")
    text = (tmp_path / "snap" / "fleet_decisions.jsonl").read_text()
    assert "deadbeef1234" not in text and "https://r2.example/b/k?<query-redacted>" in text


# ------------------------------------------------------------------------------- survivors


def test_survivor_check_finds_only_our_run_and_never_destroys() -> None:
    fake = FakeVast(instances=[
        {"id": 1, "label": FOREIGN, "actual_status": "running"},
        {"id": 2, "label": label(SIBLING), "actual_status": "running"},
        {"id": 3, "label": label(OPT, 2), "actual_status": "running"},
    ])
    rep = fe.check_survivors(fleet(fake), [(OPT, PROJ)], sleep=lambda s: None,
                             settle_delays=())
    assert not rep.ok
    assert [r["id"] for r in rep.survivors[OPT]] == [3]
    assert not any(c[0] == "destroy_instance" for c in fake.calls)


def test_survivor_check_passes_with_only_foreign_rentals() -> None:
    fake = FakeVast(instances=[{"id": 1, "label": FOREIGN}, {"id": 2, "label": label(SIBLING)}])
    rep = fe.check_survivors(fleet(fake), [(OPT, PROJ), (BASE, PROJ)], sleep=lambda s: None)
    assert rep.ok and rep.survivors == {} and rep.errors == {}


def test_survivor_check_fails_closed_when_the_listing_is_unreadable() -> None:
    fake = FakeVast()
    fake.raise_on["show_instances_v1"] = RuntimeError(
        "boom https://console.vast.ai/api/v0/instances?api_key=SECRETSECRET"
    )
    rep = fe.check_survivors(fleet(fake), [(OPT, PROJ)], sleep=lambda s: None,
                             settle_delays=(1.0,))
    assert not rep.ok and OPT in rep.errors
    assert "SECRETSECRET" not in json.dumps(rep.as_dict())


def test_survivor_check_waits_for_a_destroyed_rental_to_leave_the_listing() -> None:
    fake = FakeVast(instances=[{"id": 3, "label": label(OPT)}])
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        fake.instances = []  # Vast stops listing it during the settle wait

    rep = fe.check_survivors(fleet(fake), [(OPT, PROJ)], sleep=sleep, settle_delays=(30.0, 60.0))
    assert rep.ok and slept == [30.0]


# ------------------------------------------------------------------------------- pair (fakes)


class FakeLab:
    """Stands in for ``uv run lab``: a sweep writes a finished fake run, a wait returns."""

    def __init__(self, runs: Path, *, wait_rc: int = 0, opt_spent: float = 0.40,
                 leak_after: str | None = None, fake_vast: FakeVast | None = None,
                 replies: dict[int, tuple[int, str]] | None = None,
                 opt_skip: tuple[str, ...] = (), opt_kw: dict[str, Any] | None = None,
                 base_kw: dict[str, Any] | None = None) -> None:
        self.runs = runs
        self.calls: list[list[str]] = []
        self.wait_rc = wait_rc
        self.opt_spent = opt_spent
        self.replies = replies or {}  # sweep ordinal -> (rc, stdout), replacing a real sweep
        self.opt_skip = opt_skip
        self.opt_kw = opt_kw or {}
        self.base_kw = base_kw or {}
        self.ids = iter([OPT, BASE, OPT2, BASE2])
        self.leak_after = leak_after
        self.fake_vast = fake_vast

    def __call__(self, cmd: list[str]) -> tuple[int, str]:
        self.calls.append(cmd)
        verb = cmd[cmd.index("lab") + 1]
        if verb == "sweep":
            n = len(self.sweeps()) - 1
            if n in self.replies:
                return self.replies[n]
            run_id = next(self.ids)
            if "--optimize" in cmd:
                full_optimised_run(self.runs, run_id, spent=self.opt_spent, skip=self.opt_skip,
                                   **self.opt_kw)
            else:
                partial_baseline_run(self.runs, run_id, **self.base_kw)
            return 0, json.dumps({"sweep_id": run_id, "count": 1, "job_ids": [run_id]}, indent=2)
        if verb == "wait":
            run_id = cmd[cmd.index("wait") + 1]
            if run_id == self.leak_after and self.fake_vast is not None:
                self.fake_vast.instances.append({"id": 77, "label": label(run_id)})
            return self.wait_rc, json.dumps({"all_terminal": True, "jobs": [
                {"job_id": run_id, "status": "succeeded", "teardown_status": "succeeded"}]})
        raise AssertionError(f"unexpected command {cmd}")

    def sweeps(self) -> list[list[str]]:
        return [c for c in self.calls if c[c.index("lab") + 1] == "sweep"]


def pair_opts(tmp_path: Path, **kw: Any) -> Any:
    base: dict[str, Any] = dict(
        out=tmp_path / "eval" / "pair-1", budget=8.0, workload=fe.parse_workload(WORKLOAD),
        workload_spec=WORKLOAD, spent_so_far=10.0, money_cap=100.0, runs_dir=tmp_path / "runs",
        project=PROJ, settle_delays=(),
    )
    base.update(kw)
    return fe.PairOptions(**base)


def market() -> FakeVast:
    return FakeVast(offers=[
        raw_offer(1, "RTX 3090", 0.05, num_gpus=2),
        raw_offer(2, "Tesla T4", 0.116),
        raw_offer(3, "RTX 4090", 0.60),
    ], instances=[{"id": 1, "label": FOREIGN, "actual_status": "running"}])


def test_pair_runs_optimised_then_sized_baseline(tmp_path: Path) -> None:
    fake = market()
    lab = FakeLab(tmp_path / "runs")
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(fake),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_OK, rec
    sweeps = lab.sweeps()
    assert len(sweeps) == 2
    assert "--optimize" in sweeps[0] and "--yes" in sweeps[0]
    b = sweeps[1]
    assert "--optimize" not in b and "--yes" in b
    # T_opt = the optimised run's time to its last verified task (15 min), not its wall-clock
    # (31 min, recorded beside it): 8 / (0.116 * 15/60) = 275.9 -> 275 -> capped at 20
    assert b[b.index("--accelerators") + 1] == "Tesla_T4"
    assert b[b.index("--machines") + 1] == "20"
    rule = rec["baseline_rule"]
    assert rule["t_opt_s"] == pytest.approx(15 * 60)
    assert rule["t_opt_source"] == "time to the last verified task"
    assert rule["wall_s"] == pytest.approx(31 * 60)
    assert rule["machines_raw"] == 275 and rule["capped"]
    assert [t["take"] for t in rec["baseline_rule_history"]] == [1]
    # Final review minor 18: the recorded filters are the ones VastFleet.search sends -- the
    # upload cap included, which the record left out.
    assert "inet_up<=0.02 $/GB" in rule["offer_filters"]
    assert "inet_down<=0.02 $/GB" in rule["offer_filters"]
    # both arms' spend is recorded, conservatively, plus the pair's total
    assert rec["optimised"]["spent_usd"] == pytest.approx(0.40)
    assert rec["baseline"]["spent_usd"] == pytest.approx(0.232)
    assert rec["total_spent_usd"] == pytest.approx(0.632)
    # identical tasks in both arms
    def task_args(c: list[str]) -> list[str]:
        i = c.index("--seeds")
        return c[i: i + 2] + [a for a in c if a.startswith(("work=", "batch="))]
    assert task_args(sweeps[0]) == task_args(b)
    assert rec["optimised"]["run_id"] == OPT and rec["baseline"]["run_id"] == BASE
    assert rec["status"] == "complete"
    out = tmp_path / "eval" / "pair-1"
    assert json.loads((out / "pair.json").read_text())["baseline"]["run_id"] == BASE
    assert (out / "optimised" / "manifest.json").exists()
    assert (out / "baseline" / "fleet_state.json").exists()
    assert not any(c[0] == "destroy_instance" for c in fake.calls)


def test_pair_refuses_before_anything_when_over_the_money_cap(tmp_path: Path) -> None:
    fake = market()
    lab = FakeLab(tmp_path / "runs")
    rc, rec = fe.run_pair(pair_opts(tmp_path, spent_so_far=92.5), runner=lab,
                          vast=fleet(fake), sleep=lambda s: None)
    assert rc == fe.EXIT_MONEY
    assert lab.calls == [] and fake.calls == []  # no lab command, no Vast call
    assert "money" in rec["status"]


def test_pair_refuses_the_baseline_when_the_optimised_spend_crosses_the_cap(
    tmp_path: Path,
) -> None:
    fake = market()
    lab = FakeLab(tmp_path / "runs", opt_spent=7.5)
    rc, rec = fe.run_pair(pair_opts(tmp_path, spent_so_far=85.0), runner=lab,
                          vast=fleet(fake), sleep=lambda s: None)
    assert rc == fe.EXIT_MONEY  # 85 + 7.5 + 8 > 100
    assert len(lab.sweeps()) == 1 and "--optimize" in lab.sweeps()[0]
    assert rec["optimised"]["run_id"] == OPT and "run_id" not in rec.get("baseline", {})


def test_pair_refuses_the_next_run_while_a_rental_of_ours_survives(tmp_path: Path) -> None:
    fake = market()
    lab = FakeLab(tmp_path / "runs", leak_after=OPT, fake_vast=fake)
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(fake),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_SURVIVOR
    assert len(lab.sweeps()) == 1  # the baseline was never started
    assert any(r["id"] == 77 for r in rec["survivor_check"]["survivors"][OPT])
    assert not any(c[0] == "destroy_instance" for c in fake.calls)  # never destroys itself
    assert any(i["id"] == 77 for i in fake.instances)
    # the rule is taken only after both gates pass, so a refusal leaves no take behind
    assert "baseline_rule" not in rec and not rec.get("baseline_rule_history")
    assert not any(c[0] == "search_offers" for c in fake.calls)


def test_pair_checks_earlier_pairs_runs_before_starting(tmp_path: Path) -> None:
    fake = market()
    prev = tmp_path / "eval" / "pair-1"
    prev.mkdir(parents=True)
    (prev / "pair.json").write_text(json.dumps({
        "optimised": {"run_id": OPT}, "baseline": {"run_id": BASE},
    }))
    fake.instances.append({"id": 55, "label": label(BASE, 3)})
    lab = FakeLab(tmp_path / "runs")
    rc, _ = fe.run_pair(pair_opts(tmp_path, out=tmp_path / "eval" / "pair-2"), runner=lab,
                        vast=fleet(fake), sleep=lambda s: None)
    assert rc == fe.EXIT_SURVIVOR and lab.calls == []


def test_pair_resume_never_resubmits_a_recorded_run(tmp_path: Path) -> None:
    fake = market()
    lab = FakeLab(tmp_path / "runs")
    full_optimised_run(tmp_path / "runs", OPT)
    out = tmp_path / "eval" / "pair-1"
    out.mkdir(parents=True)
    (out / "pair.json").write_text(json.dumps({
        "budget_usd": 8.0, "workload": WORKLOAD, "optimised": {"run_id": OPT},
    }))
    lab.ids = iter([BASE])
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(fake),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_OK, rec
    assert len(lab.sweeps()) == 1 and "--optimize" not in lab.sweeps()[0]


def test_pair_refuses_to_guess_after_an_unrecorded_submit(tmp_path: Path) -> None:
    out = tmp_path / "eval" / "pair-1"
    out.mkdir(parents=True)
    (out / "pair.json").write_text(json.dumps({
        "budget_usd": 8.0, "workload": WORKLOAD,
        "optimised": {"submitting_at": at(0)},
    }))
    lab = FakeLab(tmp_path / "runs")
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and lab.calls == []
    assert "--optimised-run-id" in rec["status"]


def test_pair_stops_when_wait_gives_up(tmp_path: Path) -> None:
    lab = FakeLab(tmp_path / "runs", wait_rc=1)
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and len(lab.sweeps()) == 1


def _without_arm_flags(cmd: list[str]) -> list[str]:
    out, skip = [], 0
    for a in cmd:
        if skip:
            skip -= 1
        elif a in ("--accelerators", "--machines"):
            skip = 1
        elif a != "--optimize":
            out.append(a)
    return out


def test_pair_arms_get_identical_args_apart_from_the_fleet(tmp_path: Path) -> None:
    lab = FakeLab(tmp_path / "runs")
    rc, _ = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                        sleep=lambda s: None)
    assert rc == fe.EXIT_OK
    opt, base = lab.sweeps()
    assert _without_arm_flags(opt) == _without_arm_flags(base)
    for flag, value in (("--budget", "8"), ("--max-machines", "20"), ("--timeout", "120m"),
                        ("--verifier", fe.VERIFIER), ("--command", fe.COMMAND)):
        assert opt[opt.index(flag) + 1] == value == base[base.index(flag) + 1], flag


def test_pair_never_retries_a_sweep_that_exited_0_without_a_readable_id(tmp_path: Path) -> None:
    fake = market()
    lab = FakeLab(tmp_path / "runs", replies={0: (0, "Submitted.\n(no json here)")})
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(fake),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN
    assert rec["optimised"]["submitting_at"]  # kept: the run may exist and bill
    assert "--optimised-run-id" in rec["status"] and "lab list" in rec["status"]
    # a plain re-run refuses to submit again ...
    lab2 = FakeLab(tmp_path / "runs")
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab2, vast=fleet(fake),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and lab2.calls == []
    # ... and adopting the run the operator found resumes without a second optimised sweep
    full_optimised_run(tmp_path / "runs", OPT)
    lab3 = FakeLab(tmp_path / "runs")
    lab3.ids = iter([BASE])
    rc, rec = fe.run_pair(pair_opts(tmp_path, optimised_run_id=OPT), runner=lab3,
                          vast=fleet(fake), sleep=lambda s: None)
    assert rc == fe.EXIT_OK, rec["status"]
    assert len(lab3.sweeps()) == 1 and "--optimize" not in lab3.sweeps()[0]
    assert rec["optimised"]["run_id"] == OPT and rec["optimised"]["adopted"]


def test_pair_retries_a_failed_sweep_only_when_it_named_no_run(tmp_path: Path) -> None:
    lab = FakeLab(tmp_path / "runs", replies={0: (1, "error: preflight refused")})
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and "submitting_at" not in rec["optimised"]
    assert rec["optimised"]["sweep_exit"] == 1
    lab2 = FakeLab(tmp_path / "runs")
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab2, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_OK and len(lab2.sweeps()) == 2


def test_pair_tracks_a_run_id_even_from_a_failing_sweep(tmp_path: Path) -> None:
    full_optimised_run(tmp_path / "runs", OPT)
    reply = json.dumps({"sweep_id": OPT, "count": 1, "job_ids": [OPT]})
    lab = FakeLab(tmp_path / "runs", replies={0: (1, reply)})
    lab.ids = iter([BASE])
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_OK, rec["status"]
    assert rec["optimised"]["run_id"] == OPT and rec["optimised"]["sweep_exit"] == 1
    assert "submitting_at" not in rec["optimised"]


def test_money_gate_never_trusts_a_default_zero_spend(tmp_path: Path) -> None:
    # The manifest says $0 (FleetRuntime's default, written at submit) and there is no
    # fleet_state.json to confirm it: the optimised run counts as the whole budget.
    lab = FakeLab(tmp_path / "runs", opt_spent=0.0, opt_skip=("fleet_state.json",))
    rc, rec = fe.run_pair(pair_opts(tmp_path, spent_so_far=84.5), runner=lab,
                          vast=fleet(market()), sleep=lambda s: None)
    assert rc == fe.EXIT_MONEY, rec["status"]  # 84.5 + 8 (not 0) + 8 > 100
    assert rec["optimised"]["spent_usd"] == pytest.approx(8.0)
    assert "default" in rec["optimised"]["spent_source"]
    assert len(lab.sweeps()) == 1


def test_money_gate_takes_the_state_spend_over_a_zero_manifest(tmp_path: Path) -> None:
    lab = FakeLab(tmp_path / "runs", opt_spent=0.0)
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_OK
    assert rec["optimised"]["spent_usd"] == pytest.approx(0.10 + 0.25 + 0.10 / 3)
    assert rec["optimised"]["spent_source"].endswith("= fleet_state")
    s = fe.summarize_run(fe.load_run(tmp_path / "eval" / "pair-1" / "optimised"))
    assert any("spend disagrees" in p for p in s["problems"])


@pytest.mark.parametrize("wait_rc", [3, 6])
def test_wait_teardown_warnings_continue_to_the_survivor_gate(tmp_path: Path,
                                                              wait_rc: int) -> None:
    fake = market()
    lab = FakeLab(tmp_path / "runs", wait_rc=wait_rc, leak_after=OPT, fake_vast=fake)
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(fake),
                          sleep=lambda s: None)
    # lab wait's warning does not stop the pair; the survivor gate does, on real evidence
    assert rc == fe.EXIT_SURVIVOR and len(lab.sweeps()) == 1
    assert f"exited {wait_rc}" in rec["optimised"]["teardown_warning"]
    assert rec["survivor_check"]["survivors"][OPT]
    # with nothing surviving, the same warning lets the pair finish
    clean = FakeLab(tmp_path / "runs2", wait_rc=wait_rc)
    rc, rec = fe.run_pair(pair_opts(tmp_path, out=tmp_path / "eval2" / "pair-1",
                                    runs_dir=tmp_path / "runs2"),
                          runner=clean, vast=fleet(market()), sleep=lambda s: None)
    assert rc == fe.EXIT_OK and len(clean.sweeps()) == 2
    assert rec["baseline"]["teardown_warning"] and rec["survivor_check"]["ok"]


def test_baseline_rule_is_retaken_on_resume_and_every_take_is_kept(tmp_path: Path) -> None:
    lab = FakeLab(tmp_path / "runs", replies={1: (1, "error: no capacity")})
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and "run_id" not in rec["baseline"]
    assert [t["take"] for t in rec["baseline_rule_history"]] == [1]
    cheaper = FakeVast(offers=[raw_offer(9, "Tesla T4", 0.09)], instances=[])
    lab2 = FakeLab(tmp_path / "runs")
    lab2.ids = iter([BASE])
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab2, vast=fleet(cheaper),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_OK, rec["status"]
    hist = rec["baseline_rule_history"]
    assert [t["take"] for t in hist] == [1, 2] and "re-take" in hist[1]["why"]
    assert hist[0]["dph_cheapest"] == pytest.approx(0.116)
    assert rec["baseline_rule"]["dph_cheapest"] == pytest.approx(0.09)
    assert rec["baseline"]["rule_take"] == 2


def test_baseline_rule_falls_back_to_the_wall_clock_and_says_so(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    d = full_optimised_run(runs, OPT)
    state = json.loads((d / "fleet_state.json").read_text())
    for t in state["tasks"].values():
        t["state"] = "failed"
    (d / "fleet_state.json").write_text(json.dumps(state))
    man = json.loads((d / "manifest.json").read_text())
    man["fleet"].update(tasks_verified=0, tasks_failed=4, cycles_verified=0.0)
    (d / "manifest.json").write_text(json.dumps(man))
    t = fe.t_opt_of(fe.load_run(d))
    assert t["t_opt_s"] == pytest.approx(31 * 60)
    assert t["t_opt_source"].startswith("FALLBACK wall-clock")
    assert "incomplete" in t["t_opt_note"]


def test_resume_refuses_a_changed_max_machines(tmp_path: Path) -> None:
    full_optimised_run(tmp_path / "runs", OPT)  # its fleet_spec says max_machines 20
    out = tmp_path / "eval" / "pair-1"
    out.mkdir(parents=True)
    (out / "pair.json").write_text(json.dumps({
        "budget_usd": 8.0, "workload": WORKLOAD, "optimised": {"run_id": OPT}}))
    lab = FakeLab(tmp_path / "runs")
    rc, rec = fe.run_pair(pair_opts(tmp_path, max_machines=10), runner=lab,
                          vast=fleet(market()), sleep=lambda s: None)
    assert rc == fe.EXIT_USAGE and lab.calls == []
    assert "--max-machines 20" in rec["status"]
    assert "max_machines" not in json.loads((out / "pair.json").read_text())


def test_resume_refuses_an_adopt_id_that_differs_from_the_recorded_one(tmp_path: Path) -> None:
    out = tmp_path / "eval" / "pair-1"
    out.mkdir(parents=True)
    (out / "pair.json").write_text(json.dumps({
        "budget_usd": 8.0, "workload": WORKLOAD, "optimised": {"run_id": OPT}}))
    lab = FakeLab(tmp_path / "runs")
    rc, rec = fe.run_pair(pair_opts(tmp_path, optimised_run_id=OPT2), runner=lab,
                          vast=fleet(market()), sleep=lambda s: None)
    assert rc == fe.EXIT_USAGE and lab.calls == []
    assert OPT2 in rec["status"] and OPT in rec["status"]
    assert json.loads((out / "pair.json").read_text())["optimised"] == {"run_id": OPT}


DESTROY_ROUND = {"teardown_detail": {"status": "succeeded",
                                     "via": "fleet destroy round (instances_for_run)"}}


def test_dead_loop_markers_match_the_backend() -> None:
    backend = pytest.importorskip("lab.backends.fleet")  # Task 6a; absent on this branch
    import inspect
    assert backend.LOOP_DIED == fe.LOOP_DIED
    assert backend.LOOP_NEVER_STARTED.startswith(fe.LOOP_NEVER_STARTED)
    assert backend._NOTHING_RENTED.startswith(fe.NOTHING_RENTED_VIA_PREFIX)
    src = inspect.getsource(backend)
    assert f'"via": "{fe.DEAD_LOOP_VIA_PREFIX}' in src and '"via": "none"' in src


def test_a_dead_loops_empty_state_is_not_a_real_zero(tmp_path: Path) -> None:
    # The loop saved an empty state, rented, and died before its next save: the manifest's 0.0
    # and the state's 0.0 are both stale, and the backend only set stopped_reason.
    d = write_run(tmp_path, OPT, machines={}, tasks={}, decisions=[], spent=0.0,
                  status="failed", end_reason="fleet loop died", manifest_extra=DESTROY_ROUND)
    rf = fe.load_run(d)
    assert rf.state is not None and fe.summarize_run(rf)["spent_state_usd"] == 0.0
    spent, why = fe.conservative_spend(rf, 8.0)
    assert spent == pytest.approx(8.0) and "loop died" in why
    assert fe.loop_failure(rf)["kind"] == "died"  # type: ignore[index]


def test_a_dead_loops_spend_is_the_larger_of_its_evidence_and_the_budget(tmp_path: Path) -> None:
    d = full_optimised_run(tmp_path, spent=9.5, status="failed", end_reason="fleet loop died")
    spent, _ = fe.conservative_spend(fe.load_run(d), 8.0)
    assert spent == pytest.approx(9.5)
    # a cancel that found the loop dead: reason "cancelled by user", the backend's destroy round
    d2 = full_optimised_run(tmp_path / "b", spent=0.4, status="cancelled",
                            end_reason="cancelled by user", manifest_extra=DESTROY_ROUND)
    rf = fe.load_run(d2)
    assert fe.loop_failure(rf)["kind"] == "died"  # type: ignore[index]
    assert fe.conservative_spend(rf, 8.0)[0] == pytest.approx(8.0)
    assert any("void" in x for x in fe.summarize_run(rf)["problems"])
    # a healthy run is not touched
    assert fe.loop_failure(fe.load_run(full_optimised_run(tmp_path / "c"))) is None


def test_pair_stops_before_the_baseline_when_the_optimised_loop_died(tmp_path: Path) -> None:
    fake = market()
    lab = FakeLab(tmp_path / "runs", opt_kw=dict(status="failed", end_reason="fleet loop died"))
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(fake),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and rec["status"].startswith("void:")
    assert "new --out" in rec["status"]
    assert len(lab.sweeps()) == 1  # no baseline bought for a void pair
    assert not any(c[0] == "search_offers" for c in fake.calls)  # no rule taken either
    assert rec["void"]["arm"] == "optimised" and rec["void"]["kind"] == "died"
    assert rec["optimised"]["spent_usd"] == pytest.approx(8.0)  # max(0.40, B)
    # a re-run of the same command stops again, never buys the baseline
    lab2 = FakeLab(tmp_path / "runs")
    rc, _ = fe.run_pair(pair_opts(tmp_path), runner=lab2, vast=fleet(fake),
                        sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and lab2.sweeps() == []


def test_pair_stops_before_the_baseline_when_the_optimised_loop_never_started(
    tmp_path: Path,
) -> None:
    never = {"teardown_detail": {"status": "succeeded", "via": "none: the fleet loop never "
                                 "started, and only the loop rents machines"}}
    lab = FakeLab(tmp_path / "runs", opt_kw=dict(
        status="failed", end_reason="fleet loop never started (its submit did not finish)",
        manifest_extra=never))
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and rec["void"]["kind"] == "never_started"
    assert len(lab.sweeps()) == 1


@pytest.mark.parametrize("reason", [
    "fleet loop error: RuntimeError: R2 refused: 3/4 tasks verified",
    "verifier raised: ValueError: bad csv: 3/4 tasks verified",
    "verifier returned NoneType, not a bool: 0/4 tasks verified",
    "result of t2 attempt 1 could not be verified for 30m (its check is still running): "
    "3/4 tasks verified",
])
def test_pair_stops_before_the_baseline_when_the_optimised_run_ended_on_a_local_fault(
    tmp_path: Path, reason: str
) -> None:
    """Final review minor 17: a run the loop stopped for a fault on this side (its own error,
    the verifier, a check that never finished) measured the harness, not the optimiser -- and a
    baseline bought after it would most likely stop the same way. Stop before buying it (exit
    5), say why, and do the same on a re-run of the same command."""
    fake = market()
    lab = FakeLab(tmp_path / "runs", opt_kw=dict(status="failed", end_reason=reason))
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(fake),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN, rec["status"]
    assert len(lab.sweeps()) == 1  # no baseline bought
    assert not any(c[0] == "search_offers" for c in fake.calls)  # no rule taken either
    assert reason.split(":")[0].split(" (")[0] in rec["status"]
    assert "local fault" in rec["status"] and "no baseline" in rec["status"]
    assert rec["local_fault"]["run_id"] == OPT
    lab2 = FakeLab(tmp_path / "runs")
    rc, _ = fe.run_pair(pair_opts(tmp_path), runner=lab2, vast=fleet(fake),
                        sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and lab2.sweeps() == []


def test_an_ordinary_failed_optimised_run_still_gets_its_baseline(tmp_path: Path) -> None:
    """A run that ran out of budget, or whose tasks failed, measured the optimiser: the pair
    goes on (minor 17 is about faults on this side only)."""
    lab = FakeLab(tmp_path / "runs", opt_kw=dict(
        status="failed", end_reason="budget exhausted: 3/4 tasks verified (spent $8.0000 …)"))
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert len(lab.sweeps()) == 2, rec["status"]
    assert "local_fault" not in rec


def test_a_dead_baseline_loop_voids_the_pair_after_the_survivor_check(tmp_path: Path) -> None:
    lab = FakeLab(tmp_path / "runs", base_kw=dict(manifest_extra=DESTROY_ROUND))
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and rec["status"].startswith("void: the baseline run")
    assert rec["survivor_check"]["ok"] and len(lab.sweeps()) == 2
    assert rec["baseline"]["spent_usd"] == pytest.approx(8.0)
    assert rec["total_spent_usd"] == pytest.approx(8.40)


def test_a_sweep_killed_by_a_signal_is_never_retried(tmp_path: Path) -> None:
    lab = FakeLab(tmp_path / "runs", replies={0: (-9, "")})
    rc, rec = fe.run_pair(pair_opts(tmp_path), runner=lab, vast=fleet(market()),
                          sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and rec["optimised"]["submitting_at"]
    assert "signal 9" in rec["status"] and "--optimised-run-id" in rec["status"]
    lab2 = FakeLab(tmp_path / "runs")
    rc, _ = fe.run_pair(pair_opts(tmp_path), runner=lab2, vast=fleet(market()),
                        sleep=lambda s: None)
    assert rc == fe.EXIT_RUN and lab2.calls == []


def test_baseline_cap_follows_max_machines(tmp_path: Path) -> None:
    lab = FakeLab(tmp_path / "runs", opt_kw=dict(max_machines=5))
    rc, rec = fe.run_pair(pair_opts(tmp_path, max_machines=5), runner=lab,
                          vast=fleet(market()), sleep=lambda s: None)
    assert rc == fe.EXIT_OK, rec["status"]
    b = lab.sweeps()[1]
    assert b[b.index("--machines") + 1] == "5" and rec["baseline_rule"]["cap"] == 5


def _adopt_setup(tmp_path: Path) -> Path:
    out = tmp_path / "eval" / "pair-1"
    out.mkdir(parents=True)
    (out / "pair.json").write_text(json.dumps({
        "budget_usd": 8.0, "workload": WORKLOAD, "optimised": {"submitting_at": at(0)}}))
    return out


@pytest.mark.parametrize("kw, why", [
    (dict(mode="fixed"), "mode is 'fixed'"),
    (dict(budget=6.0), "budget is 6.0"),
    (dict(tasks_wrong=True), "tasks are not"),
    (dict(no_run=True), "cannot be read"),
])
def test_adopting_a_run_that_is_not_this_pairs_is_refused(tmp_path: Path, kw: dict[str, Any],
                                                         why: str) -> None:
    out = _adopt_setup(tmp_path)
    runs = tmp_path / "runs"
    if not kw.get("no_run"):
        d = full_optimised_run(runs, OPT, mode=kw.get("mode", "optimize"),
                               budget=kw.get("budget", 8.0))
        if kw.get("tasks_wrong"):
            spec = json.loads((d / "fleet_spec.json").read_text())
            spec["tasks"][0]["seed"] = 99
            (d / "fleet_spec.json").write_text(json.dumps(spec))
    before = (out / "pair.json").read_text()
    lab = FakeLab(runs)
    rc, rec = fe.run_pair(pair_opts(tmp_path, optimised_run_id=OPT), runner=lab,
                          vast=fleet(market()), sleep=lambda s: None)
    assert rc == fe.EXIT_USAGE and lab.calls == [], rec["status"]
    assert why in rec["status"]
    assert (out / "pair.json").read_text() == before


def test_adopting_the_other_arms_or_another_pairs_run_is_refused(tmp_path: Path) -> None:
    out = _adopt_setup(tmp_path)
    (out / "pair.json").write_text(json.dumps({
        "budget_usd": 8.0, "workload": WORKLOAD, "optimised": {"run_id": OPT},
        "baseline": {"submitting_at": at(40)}}))
    rc, rec = fe.run_pair(pair_opts(tmp_path, baseline_run_id=OPT), runner=FakeLab(tmp_path),
                          vast=fleet(market()), sleep=lambda s: None)
    assert rc == fe.EXIT_USAGE and "both arms" in rec["status"]
    other = tmp_path / "eval" / "pair-0"
    other.mkdir()
    (other / "pair.json").write_text(json.dumps({"baseline": {"run_id": BASE2}}))
    rc, rec = fe.run_pair(pair_opts(tmp_path, baseline_run_id=BASE2), runner=FakeLab(tmp_path),
                          vast=fleet(market()), sleep=lambda s: None)
    assert rc == fe.EXIT_USAGE and "already a run of pair-0" in rec["status"]


def _summ(complete: bool, verified: int, total: int = 4,
          t_last: float | None = 900.0) -> dict[str, Any]:
    return {"complete": complete, "tasks_verified": verified, "tasks_total": total,
            "t_last_verified_s": t_last, "usd_per_gmodmult": 1e-4,
            "avg_gmodmults_per_s": 1.0, "spent_usd": 1.0}


def test_compare_names_a_winner_in_every_case() -> None:
    both = fe.compare(_summ(True, 4, t_last=600.0), _summ(True, 4, t_last=900.0))
    assert both["winner"] == "optimised" and both["time_ratio"] == pytest.approx(1.5)
    only_base = fe.compare(_summ(False, 3), _summ(True, 4))
    assert only_base["winner"] == "baseline" and only_base["time_ratio"] is None
    assert "only the baseline arm" in only_base["outcome"]
    neither = fe.compare(_summ(False, 1), _summ(False, 2))
    assert neither["winner"] == "baseline"
    assert neither["verified_fraction_ratio"] == pytest.approx(0.5)
    assert fe.compare(None, _summ(True, 4))["winner"] is None
    zero = fe.compare(_summ(False, 1), _summ(False, 0))
    assert zero["winner"] == "optimised" and zero["verified_fraction_ratio"] is None
    assert fe.compare(_summ(False, 0), _summ(False, 0))["winner"] == "tie"


# ------------------------------------------------------------------------------- report


def write_pair(eval_dir: Path, name: str, runs: Path, opt: str, base: str,
               opt_spent: float) -> None:
    out = eval_dir / name
    full_optimised_run(runs, opt, spent=opt_spent)
    partial_baseline_run(runs, base)
    fe.snapshot_run(runs / opt, out / "optimised")
    fe.snapshot_run(runs / base, out / "baseline")
    (out / "pair.json").write_text(json.dumps({
        "budget_usd": 8.0, "workload": WORKLOAD, "optimised": {"run_id": opt},
        "baseline": {"run_id": base},
        "baseline_rule": {"gpu_name": "Tesla T4", "dph_cheapest": 0.116, "machines": 20,
                          "machines_raw": 275, "capped": True, "offers_of_model": 1,
                          "t_opt_s": 900.0, "t_opt_source": "time to the last verified task"},
    }))


def test_report_aggregates_pairs_and_spread(tmp_path: Path) -> None:
    eval_dir, runs = tmp_path / "eval", tmp_path / "runs-elsewhere"
    write_pair(eval_dir, "pair-1", runs, OPT, BASE, 0.40)
    write_pair(eval_dir, "pair-2", runs, OPT2, BASE2, 0.80)
    rep = fe.build_report(eval_dir, runs_dir=tmp_path / "no-runs")  # snapshots only
    assert [p["name"] for p in rep["pairs"]] == ["pair-1", "pair-2"]
    c1 = rep["pairs"][0]["comparison"]
    opt_cost = 0.40 / (4 * W / 1e9)
    base_cost = 0.232 / (2 * W / 1e9)
    assert c1["usd_per_gmodmult_ratio"] == pytest.approx(base_cost / opt_cost)
    assert c1["time_ratio"] is None and "incomplete" in c1["time_note"]
    # one arm complete: that arm wins, whatever the ratios say
    assert c1["winner"] == "optimised" and "only the optimised arm" in c1["outcome"]
    assert rep["winners"] == {"optimised": 2}
    assert c1["throughput_ratio"] == pytest.approx((4 * W / 900) / (2 * W / 2400))
    spread = rep["spread"]["usd_per_gmodmult_ratio"]
    assert spread["n"] == 2 and spread["min"] < spread["max"]
    md = fe.render_markdown(rep)
    for heading in ("Per run", "Pairs", "Spread", "GPU models", "Optimiser", "over time"):
        assert heading in md


def test_a_void_pair_counts_in_no_spread(tmp_path: Path) -> None:
    """Final review I-C: a VOID pair measured nothing, yet its ratios went into the spread --
    the median a reader takes away. Its ratio keys are None, and the spread is the valid
    pairs' alone."""
    eval_dir, runs = tmp_path / "eval", tmp_path / "runs-elsewhere"
    write_pair(eval_dir, "pair-2", runs, OPT2, BASE2, 0.80)
    alone = fe.build_report(eval_dir, runs_dir=tmp_path / "no-runs")["spread"]

    out = eval_dir / "pair-1"  # a dead optimised loop beside it: VOID
    full_optimised_run(runs, OPT, spent=0.40, status="failed", end_reason="fleet loop died")
    partial_baseline_run(runs, BASE)
    fe.snapshot_run(runs / OPT, out / "optimised")
    fe.snapshot_run(runs / BASE, out / "baseline")
    (out / "pair.json").write_text(json.dumps({
        "budget_usd": 8.0, "workload": WORKLOAD, "optimised": {"run_id": OPT},
        "baseline": {"run_id": BASE}}))
    rep = fe.build_report(eval_dir, runs_dir=tmp_path / "no-runs")

    void = rep["pairs"][0]["comparison"]
    assert void["winner"] == "void"
    assert all(void[k] is None for k in fe.RATIO_KEYS)
    for k in fe.RATIO_KEYS:
        got, want = rep["spread"][k], alone[k]
        assert {f: got[f] for f in ("n", "min", "median", "max")} == {
            f: want[f] for f in ("n", "min", "median", "max")}, k
    assert rep["spread"]["usd_per_gmodmult_ratio"]["n"] == 1
    md = fe.render_markdown(rep)
    assert "VOID" in md and "None" not in md


def test_report_names_a_missing_arm(tmp_path: Path) -> None:
    eval_dir, runs = tmp_path / "eval", tmp_path / "runs"
    out = eval_dir / "pair-1"
    full_optimised_run(runs, OPT)
    fe.snapshot_run(runs / OPT, out / "optimised")
    (out / "pair.json").write_text(json.dumps({"budget_usd": 8.0, "optimised": {"run_id": OPT}}))
    rep = fe.build_report(eval_dir, runs_dir=runs)
    p = rep["pairs"][0]
    assert p["baseline"] is None and "baseline" in " ".join(p["missing"])
    assert p["comparison"]["usd_per_gmodmult_ratio"] is None
    fe.render_markdown(rep)  # renders without crashing


def test_report_shows_the_cap_the_supply_and_both_spends(tmp_path: Path) -> None:
    eval_dir, runs = tmp_path / "eval", tmp_path / "runs-elsewhere"
    write_pair(eval_dir, "pair-1", runs, OPT, BASE, 0.40)
    md = fe.render_markdown(fe.build_report(eval_dir, runs_dir=tmp_path / "no-runs"))
    assert "20 x Tesla T4 @ $0.1160/h; raw 275, capped" in md
    assert "1 offer(s) of the model < N=20" in md
    assert "0.400 (0.400 / 0.383)" in md  # headline (manifest / state)
    assert "| pair-1 | optimised | only the optimised arm" in md


def test_report_prints_t_opt_note_and_never_none(tmp_path: Path) -> None:
    eval_dir, runs = tmp_path / "eval", tmp_path / "runs-elsewhere"
    write_pair(eval_dir, "pair-1", runs, OPT, BASE, 0.40)
    pj = eval_dir / "pair-1" / "pair.json"
    rec = json.loads(pj.read_text())
    rec["baseline_rule"]["t_opt_note"] = "the optimised run was incomplete (3/4 verified)"
    pj.write_text(json.dumps(rec))
    missing = eval_dir / "pair-2"
    missing.mkdir()
    (missing / "pair.json").write_text(json.dumps({"budget_usd": 8.0}))
    rep = fe.build_report(eval_dir, runs_dir=tmp_path / "no-runs")
    assert rep["winners"] == {"optimised": 1, "undecided": 1}
    md = fe.render_markdown(rep)
    assert "the optimised run was incomplete (3/4 verified)" in md
    assert "None" not in md


def test_report_marks_a_pair_with_a_dead_loop_void(tmp_path: Path) -> None:
    eval_dir, runs = tmp_path / "eval", tmp_path / "runs"
    out = eval_dir / "pair-1"
    full_optimised_run(runs, OPT, status="failed", end_reason="fleet loop died")
    partial_baseline_run(runs, BASE)
    fe.snapshot_run(runs / OPT, out / "optimised")
    fe.snapshot_run(runs / BASE, out / "baseline")
    (out / "pair.json").write_text(json.dumps({
        "budget_usd": 8.0, "optimised": {"run_id": OPT}, "baseline": {"run_id": BASE}}))
    rep = fe.build_report(eval_dir, runs_dir=tmp_path / "no-runs")
    c = rep["pairs"][0]["comparison"]
    assert c["winner"] == "void" and c["outcome"].startswith("VOID")
    assert rep["winners"] == {"void": 1}
    assert "VOID, re-run in a new pair" in fe.render_markdown(rep)


# ------------------------------------------------------------------------------- sizing + extras


def test_size_workload_reproduces_the_protocols_provisional_value() -> None:
    out = fe.size_workload(budget=8.0, usd_per_gmodmult=0.25e-3, rate_mid_gps=0.45,
                           rate_avg_gps=0.6)
    assert out["x"] == 2**21 and out["work_per_task"] == 2**37
    assert out["n_tasks"] == 140
    assert out["tasks"] == "seeds=0-139;work=137438953472;batch=65536;timeout=120m"
    assert out["expected_frac_of_budget"] == pytest.approx(0.60, abs=0.01)
    assert out["task_min_at_rate_mid"] == pytest.approx(2**37 / 0.45e9 / 60)
    assert 30 <= out["est_wall_min"] <= 60
    wl = fe.parse_workload(out["tasks"])  # the harness accepts what the formula prints
    assert wl.n_tasks() == 140


@pytest.mark.parametrize("kw, why", [
    (dict(usd_per_gmodmult=0.0), "positive"),
    # summarize prints Gmodmult/s; modmults/s here would size ~0.6 tasks of ~2^50 steps
    (dict(rate_mid_gps=4.5e8), "Gmodmult/s"),
    (dict(usd_per_gmodmult=0.25), "not \\$ per 10\\^12"),  # $/10^12 instead of $/Gmodmult
    (dict(task_s=60.0), "min at rate_mid"),  # a 1-minute task
    (dict(task_s=1800.0), "min at rate_mid"),  # a 30-minute task
    (dict(usd_per_gmodmult=1e-6), "implausible"),  # ~35,000 tasks
])
def test_size_workload_refuses_nonsense_and_units_slips(kw: dict[str, Any], why: str) -> None:
    args: dict[str, Any] = dict(budget=8.0, usd_per_gmodmult=0.25e-3, rate_mid_gps=0.45)
    args.update(kw)
    with pytest.raises(ValueError, match=why):
        fe.size_workload(**args)


def test_size_cli_takes_gmodmults_per_s_and_refuses_modmults_per_s(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ok = ["size", "--usd-per-gmodmult", "0.00025", "--rate-mid-gmodmults-per-s", "0.45"]
    assert fe.main(ok) == fe.EXIT_OK
    assert json.loads(capsys.readouterr().out)["n_tasks"] == 140
    bad = ["size", "--usd-per-gmodmult", "0.00025", "--rate-mid-gmodmults-per-s", "450000000"]
    assert fe.main(bad) == fe.EXIT_USAGE


def test_exploration_attribution_accepts_offer_ids_and_counts_unmatched(tmp_path: Path) -> None:
    machines = {
        "m01": {**machine("RTX 3090", 0.20, 0, 5, 30), "offer_id": 4242},
        "m02": {**machine("RTX 4090", 0.60, 0, 7, 30), "offer_id": 5151},
    }
    tasks = {"c0-s0": {"state": "verified", "attempts": [attempt("m01", 5, 10)]}}
    decisions = [
        decision(0, "rent", "offer 4242", "exploration: RTX 3090 is unmeasured"),
        decision(0, "rent", "m09", "exploration: a rent Vast never created"),
        decision(0, "rent", "m02", "best predicted $/cycle"),
    ]
    d = write_run(tmp_path, OPT, machines=machines, tasks=tasks, decisions=decisions, spent=0.4)
    s = fe.summarize_run(fe.load_run(d))
    o = s["optimiser"]
    assert o["exploration_usd"] == pytest.approx(0.20 * 0.5)  # m01 only
    assert o["exploration_rents_unmatched"] == 1
    assert o["median_boot_s"] == pytest.approx(6 * 60)  # ready after 5 and 7 min


def test_full_run_reports_median_boot(tmp_path: Path) -> None:
    s = fe.summarize_run(fe.load_run(full_optimised_run(tmp_path)))
    assert s["optimiser"]["median_boot_s"] == pytest.approx(330.0)  # 5 and 6 min; m03 never


# ------------------------------------------------------------------------- Task 13: the tail


def test_dead_launches_are_read_from_the_destroy_line_not_its_text(tmp_path: Path) -> None:
    """Run 1's m05 was destroyed by id after its upgrade release, and the destroy's reason
    quoted the upgrade's "dead launches p=0.28": the text match counted a dead launch that
    never happened. The count reads the Destroy line's structured ``dead_launch`` flag; a log
    written before that flag existed falls back to its ``strike`` flag on a machine the state
    shows never became ready -- never to the reason's text."""
    machines = {
        "m01": machine("GTX 1080 Ti", 0.07, 0, 4, 30),  # upgraded away; destroyed by id
        "m02": machine("RTX 4090", 0.60, 0, 5, 25),  # a wrong result: struck, but it was ready
        "m03": machine("RTX 3090", 0.18, 0, None, 12, end_reason="dead launch"),
        "m04": machine("RTX 3090", 0.18, 0, None, 14, end_reason="dead launch"),
    }
    tasks = {"c0-s0": {"state": "verified", "attempts": [attempt("m01", 4, 20)]}}
    decisions = [
        decision(12, "destroy", "m03", "dead launch: m03 sent no ready status -> destroy "
                 "confirmed", instance_id=3.0, strike=1.0, dead_launch=1.0),
        decision(14, "destroy", "m04", "m04's slice runs out; a dead launch -> destroy "
                 "confirmed", instance_id=4.0, strike=1.0),  # a line from before the flag
        decision(25, "destroy", "m02", "m02 returned a wrong result -> destroy confirmed",
                 instance_id=2.0, strike=1.0),
        decision(30, "destroy", "m01", "m01 is ending (upgrade (cap-bound): ..., p_dead 0.28 "
                 "from 3 dead launches of 9) but is not confirmed gone: destroy by id -> "
                 "destroy confirmed", instance_id=1.0, strike=0.0, dead_launch=0.0),
    ]
    d = write_run(tmp_path, OPT, machines=machines, tasks=tasks, decisions=decisions)
    dl = fe.summarize_run(fe.load_run(d))["dead_launches"]
    assert dl["count"] == 2 and sorted(dl["machines"]) == ["m03", "m04"]
    assert dl["destroy_decisions_dead_launch"] == 2
    assert "destroy_decisions_naming_dead" not in dl


def test_a_loop_that_cannot_name_its_rentals_voids_its_pair(tmp_path: Path) -> None:
    """``LOOP_UNNAMED_VIA``: the loop may have rented and cannot list what -- it measured
    nothing, and nothing it saved bounds its spend. A dead loop, like the backend's markers."""
    loop = pytest.importorskip("lab.fleet.loop")
    assert loop.LOOP_UNNAMED_VIA == fe.LOOP_UNNAMED_VIA
    d = full_optimised_run(tmp_path, spent=0.4, status="failed",
                           end_reason="the run's rentals cannot be listed",
                           manifest_extra={"teardown_status": "unknown", "teardown_detail": {
                               "status": "unknown", "via": fe.LOOP_UNNAMED_VIA}})
    rf = fe.load_run(d)
    f = fe.loop_failure(rf)
    assert f is not None and f["kind"] == "died" and "cannot be named" in f["why"]
    assert fe.conservative_spend(rf, 8.0)[0] == pytest.approx(8.0)
    assert any("void" in p for p in fe.summarize_run(rf)["problems"])


def _tail_run(tmp_path: Path, *, state_backup: bool = True) -> Path:
    """Four tasks; the last first handed out at minute 12 (c0-s3, to the slow m01). At minute
    14 the idle m02 takes a backup of it, which verifies at minute 16; m01's attempt is
    superseded. m03 was released at minute 10 because two tasks waited for faster machines,
    m04 at minute 13 for one. The run ends at minute 18."""
    machines = {
        "m01": machine("GTX 1080 Ti", 0.07, 0, 4, 18),
        "m02": machine("RTX 4090", 0.60, 0, 5, 18),
        "m03": machine("RTX 3060", 0.06, 0, 5, 10),
        "m04": machine("RTX 3060", 0.06, 0, 5, 13),
    }
    backup = attempt("m02", 14, 16, n=2)
    if state_backup:
        backup["backup"] = True
    sup = attempt("m01", 12, 16, outcome="superseded")
    tasks = {
        "c0-s0": {"state": "verified", "attempts": [attempt("m01", 4, 11)]},
        "c0-s1": {"state": "verified", "attempts": [attempt("m02", 5, 9)]},
        "c0-s2": {"state": "verified", "attempts": [attempt("m02", 9, 13)]},
        "c0-s3": {"state": "verified", "attempts": [sup, backup]},
    }
    decisions = [
        decision(10, "release", "m03", "m03 is idle: c0-s2, c0-s3 wait for m02 (sooner by "
                 "more than the hold margin)", held_tasks=2.0, own_end_s=900.0,
                 held_end_s=300.0, hold_margin_s=225.0, regime_code=0.0, strike=0.0),
        decision(13, "release", "m04", "m04 is idle: c0-s3 waits for m02", held_tasks=1.0,
                 own_end_s=900.0, held_end_s=400.0, hold_margin_s=225.0, regime_code=0.0,
                 strike=0.0),
        decision(14, "assign", "m02", "backup of c0-s3 attempt 1 on m01: m02 ends it at +120 s, "
                 "m01 at +600 s", backup=1.0, backup_end_s=120.0, running_end_s=600.0,
                 attempt=2.0),
        decision(16, "skip", "m01", "c0-s3 attempt 1 on m01 is superseded: attempt 2 on m02 "
                 "verified first"),
        decision(17, "stop_all", None, "all tasks verified"),
    ]
    return write_run(tmp_path, OPT, machines=machines, tasks=tasks, decisions=decisions,
                     ended=18.0)


def test_summary_counts_the_tail(tmp_path: Path) -> None:
    s = fe.summarize_run(fe.load_run(_tail_run(tmp_path)))
    t = s["tail"]
    assert t["backups"] == 1 and t["superseded"] == 1
    assert t["held_releases"] == 2 and t["held_tasks_max"] == 2
    assert t["last_task"] == "c0-s3"
    assert t["last_first_assigned_s"] == pytest.approx(12 * 60)
    assert t["tail_s"] == pytest.approx((18 - 12) * 60)  # to the run's end
    assert t["tail_to_last_verified_s"] == pytest.approx((16 - 12) * 60)
    # the accepted attempt is the ok one, not the superseded one listed before it
    assert s["t_last_verified_s"] == pytest.approx(16 * 60)
    assert s["tasks_verified"] == 4 and not [p for p in s["problems"] if "ok attempt" in p]
    # a state written without the backup flag: the assign line's ``backup`` number counts it
    s2 = fe.summarize_run(fe.load_run(_tail_run(tmp_path / "b", state_backup=False)))
    assert s2["tail"]["backups"] == 1


def test_report_shows_the_tail(tmp_path: Path) -> None:
    eval_dir, runs = tmp_path / "eval", tmp_path / "runs-elsewhere"
    write_pair(eval_dir, "pair-1", runs, OPT, BASE, 0.40)
    md = fe.render_markdown(fe.build_report(eval_dir, runs_dir=tmp_path / "no-runs"))
    assert "## The tail" in md
    assert "backups" in md and "superseded" in md and "held releases" in md
