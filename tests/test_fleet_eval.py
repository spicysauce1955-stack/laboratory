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
from lab.fleet.vast import Offer, VastFleet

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
WORKLOAD = "seeds=0-3;work=137438953472;batch=65536;timeout=60m"


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


def offer(i: int, gpu: str, dph: float, num_gpus: int = 1) -> Offer:
    o = Offer.from_vast({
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
            *, billed: float | None = None, end_reason: str | None = None) -> dict[str, Any]:
    return {
        "key": "", "instance_id": 1, "offer_id": 1, "vast_machine_id": 1, "gpu_name": gpu,
        "offer_dph": dph, "billed_dph": billed, "rented_at": at(rented),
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
) -> Path:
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
    }
    spec = {
        "run_id": run_id, "project": PROJ, "command": "python experiments/modmult/modmult.py",
        "uv_project": "experiments/modmult", "budget_usd": budget, "mode": mode,
        "image": "vastai/base-image:cuda-12.8.1-auto", "disk_gb": 30,
        "verifier": "experiments/modmult/verify.py:check", "cycles_metric": "modmults",
        "tasks": [{"task_id": t, "overrides": [], "seed": i, "cycles": W}
                  for i, t in enumerate(tasks)],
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
    assert args[args.index("--timeout") + 1] == "60m"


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


def test_summary_of_a_complete_optimised_run(tmp_path: Path) -> None:
    s = fe.summarize_run(fe.load_run(full_optimised_run(tmp_path)), bin_s=300)
    assert s["missing"] == []
    assert s["tasks_verified"] == 4 and s["tasks_total"] == 4 and s["complete"]
    assert s["t_last_verified_s"] == pytest.approx(15 * 60)
    assert s["wall_s"] == pytest.approx(31 * 60)
    assert s["spent_usd"] == pytest.approx(0.40)  # the run's own figure
    # state-derived spend: 0.20*0.5h + 0.60*25/60 h + 0.10*20/60 h
    assert s["spent_state_usd"] == pytest.approx(0.10 + 0.25 + 0.10 / 3)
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
                 leak_after: str | None = None, fake_vast: FakeVast | None = None) -> None:
        self.runs = runs
        self.calls: list[list[str]] = []
        self.wait_rc = wait_rc
        self.opt_spent = opt_spent
        self.ids = iter([OPT, BASE, OPT2, BASE2])
        self.leak_after = leak_after
        self.fake_vast = fake_vast

    def __call__(self, cmd: list[str]) -> tuple[int, str]:
        self.calls.append(cmd)
        verb = cmd[cmd.index("lab") + 1]
        if verb == "sweep":
            run_id = next(self.ids)
            if "--optimize" in cmd:
                full_optimised_run(self.runs, run_id, spent=self.opt_spent)
            else:
                partial_baseline_run(self.runs, run_id)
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
    # T_opt = the optimised run's wall (31 min); 8 / (0.116 * 31/60) = 133 -> capped at 20
    assert b[b.index("--accelerators") + 1] == "Tesla_T4"
    assert b[b.index("--machines") + 1] == "20"
    assert rec["baseline_rule"]["t_opt_s"] == pytest.approx(31 * 60)
    assert rec["baseline_rule"]["machines_raw"] == 133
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
        "baseline_rule": {"gpu_name": "Tesla T4", "dph_cheapest": 0.116, "machines": 2,
                          "t_opt_s": 1860.0},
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
    assert c1["throughput_ratio"] == pytest.approx((4 * W / 900) / (2 * W / 2400))
    spread = rep["spread"]["usd_per_gmodmult_ratio"]
    assert spread["n"] == 2 and spread["min"] < spread["max"]
    md = fe.render_markdown(rep)
    for heading in ("Per run", "Pairs", "Spread", "GPU models", "Optimiser", "over time"):
        assert heading in md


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


# ------------------------------------------------------------------------------- sizing + extras


def test_size_workload_reproduces_the_protocols_provisional_value() -> None:
    out = fe.size_workload(budget=8.0, usd_per_gmodmult=0.25e-3, rate_mid=4.5e8, rate_avg=6e8)
    assert out["x"] == 2**21 and out["work_per_task"] == 2**37
    assert out["n_tasks"] == 140
    assert out["tasks"] == "seeds=0-139;work=137438953472;batch=65536;timeout=120m"
    assert out["expected_frac_of_budget"] == pytest.approx(0.60, abs=0.01)
    assert 30 <= out["est_wall_min"] <= 60
    wl = fe.parse_workload(out["tasks"])  # the harness accepts what the formula prints
    assert wl.n_tasks() == 140


def test_size_workload_refuses_nonsense() -> None:
    with pytest.raises(ValueError):
        fe.size_workload(budget=8.0, usd_per_gmodmult=0.0, rate_mid=4.5e8)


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
