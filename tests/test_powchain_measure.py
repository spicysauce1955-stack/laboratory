"""scripts/powchain_measure.py on synthetic measure-mode run directories. The live/ files are
written by the lab's own ``LiveRun`` (so the call lines carry ``ids``, ``payloads``, ``machines``,
``read_at`` and ``received_at`` exactly as a real run's do); manifest, fleet_state,
fleet_decisions and fleet_spec are written by hand in the shapes the lab writes them."""

from __future__ import annotations

import csv
import importlib.util
import json
import math
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from lab.fleet.live import LiveRun, Message

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("powchain_measure",
                                               REPO / "scripts/powchain_measure.py")
assert _spec is not None and _spec.loader is not None
pm = importlib.util.module_from_spec(_spec)
sys.modules["powchain_measure"] = pm
_spec.loader.exec_module(pm)

T0 = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)  # a whole minute: a multiple of rotate_s
T0S = T0.timestamp()
R = 1 << 20  # tries/s of a fast synthetic machine
K, D = 32, 30  # groups 4 x group_size 8; difficulty 30
PARAMS = {"mode": "measure", "difficulty": str(D), "groups": "4", "group_size": "8-8",
          "key_seed": "7", "prime_seed": "1", "v_mode": "rotate", "rotate_s": "30",
          "measure_target_matches": "1537", "measure_max_s": "1200", "measure_max_tries": "0",
          "work": str(1 << 38)}
GPU = {"sm_mhz": 2617, "mem_mhz": 15001, "temp_c": 61, "power_w": 280.5, "throttle": "0x0"}
KINDS = {"measured", "derived", "estimated", "assumed"}


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def referee(state: dict[str, Any] | None, messages: list[dict[str, Any]],
            params: dict[str, str]) -> dict[str, Any]:
    """A stand-in measure referee: a stat line with ``forged`` is invalid, the rest count."""
    n = 0 if state is None else state["n"]
    verdicts = []
    for m in messages:
        p = m["payload"]
        if p.get("forged"):
            verdicts.append({"verdict": "invalid", "why": "forged match"})
        else:
            n += int(p.get("matches_n", 0))
            verdicts.append({"verdict": "counted", "why": "x"})
    return {"state": {"n": n}, "public": {"mode": "measure", "matches": n}, "verdicts": verdicts,
            "done": False, "reason": "", "summary": {}}


def stat_lines(machine: str, task: str, start_s: float, tries: list[int], owners: list[int],
               gpu: dict[str, Any] | None = None, forged: bool = False) -> list[Message]:
    """One attempt's measure-mode stat lines: line k covers epoch e0 + k and is written at the
    epoch's end (worker clock), read by the worker 0.5 s later and received by the loop 2 s
    after it was written. A ``forged`` extra line follows the last one."""
    e0 = int((T0S + start_s) // 30)
    out = []
    rows = list(zip(tries, owners))
    if forged:
        rows.append((30 * R, 5))
    for k, (tr, ow) in enumerate(rows):
        t = (e0 + k + 1) * 30 + 0.01
        payload: dict[str, Any] = {
            "type": "stat", "mode": "measure", "epoch": e0 + k, "tries": tr, "rows": ow,
            "owners": ow, "matches": [[123 + i, 1, i] for i in range(ow)], "matches_n": ow,
            "gpu": gpu, "t": round(t, 3)}
        if forged and k == len(rows) - 1:
            payload["forged"] = True
        out.append(Message(task_id=task, attempt=1, machine=machine, seq=k + 1,
                           read_at=datetime.fromtimestamp(t + 0.5, UTC),
                           received_at=datetime.fromtimestamp(t + 2.0, UTC), payload=payload))
    return out


def machine(key: str, gpu: str, provider: str, *, billed: float | None, offer: float,
            rented: float, ready: float | None, ended: float | None, end_reason: str,
            interruptible: bool = False) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "key": key, "provider": provider, "instance_id": f"{provider}:{key}", "offer_id": "o",
        "host_id": None, "gpu_name": gpu, "gpu_reported": f"NVIDIA GeForce {gpu}",
        "offer_dph": offer, "billed_dph": billed, "rented_at": at(rented).isoformat(),
        "ready_at": None if ready is None else at(ready).isoformat(),
        "ended_at": None if ended is None else at(ended).isoformat(), "end_reason": end_reason,
        "slice_usd": 0.1, "deadline_at": at(3600).isoformat(),
        "billing_tail_s": 1860.0 if provider == "salad" else None, "phase": "ended"}
    if interruptible:
        rec["interruptible"] = True
    return rec


def build_run(root: Path, name: str, machines: list[dict[str, Any]],
              messages: list[Message], *, end_s: float = 1300.0,
              downs: tuple[float, ...] = ()) -> Path:
    run = root / name
    (run / "tasks").mkdir(parents=True)
    live = LiveRun.open(run, referee, PARAMS, at(0))
    live.state_doc(at(0))  # version 0 published at t=0
    by_time: dict[datetime, list[Message]] = {}
    for m in messages:
        by_time.setdefault(m.received_at, []).append(m)
    for when in sorted(by_time):
        live.deliver(by_time[when], when + timedelta(seconds=0.3))
    for i, d in enumerate(downs):  # down latencies d s: version 0 seen by "machine" i at t=d
        live.note_seen(f"w{i}", [(0, at(d))])
    tasks: dict[str, Any] = {}
    for m in messages:
        tasks.setdefault(m.task_id, {"task_id": m.task_id, "state": "verified", "attempts": [
            {"n": 1, "machine_key": m.machine, "started_at": at(55).isoformat(),
             "ended_at": at(400).isoformat(), "outcome": "ok", "cycles": 1.0}]})
    (run / "fleet_state.json").write_text(json.dumps({
        "machines": {m["key"]: m for m in machines}, "tasks": tasks,
        "stopped_reason": "goal reached", "observed_at": at(end_s).isoformat()}))
    (run / "fleet_decisions.jsonl").write_text("".join(
        json.dumps({"at": m["rented_at"], "kind": "rent", "target": m["key"], "reason": "x",
                    "numbers": {}}) + "\n" for m in machines))
    (run / "fleet_spec.json").write_text(json.dumps({"billing_tail_s": 600, "tick_s": 30}))
    (run / "fleet_loop.log").write_text(
        "2026-12-22T12:00:01Z lab-fleet-loop: run x: 3 task(s), budget $2.50, fixed mode\n")
    (run / "manifest.json").write_text(json.dumps({
        "job_id": name, "status": "succeeded", "end_reason": "goal reached: x",
        "started_at": at(0).isoformat(), "ended_at": at(end_s).isoformat(),
        "code": {"git_commit": "abc"}, "lab_version": "0.15.1",
        "run": {"resolved_config": {"grid": {k: [v] for k, v in PARAMS.items()}}},
        "fleet": {"spent_usd": 0.42, "machines_total": len(machines),
                  "live": {"pass_s": {"n": 3, "median_s": 0.4, "max_s": 0.9}}}}))
    return run


WARM = [10 * R, 20 * R] + [30 * R] * 8  # a partial first epoch, a slow second, then R tries/s
SLOW = [t // 2 for t in WARM]  # the same at R/2


def make_measure_run(root: Path) -> Path:
    """m01 + m02: RTX 5080 on Salad at R; m03: RTX 3090 on Vast at R/2; m04: a Vast RTX 3090
    that never booted (no billed price: offer x 1.10). m01 also sends one forged line."""
    machines = [
        machine("m01", "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=50,
                ended=1200, end_reason="run stopped (goal reached)"),
        machine("m02", "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=50,
                ended=1200, end_reason="run stopped (goal reached)"),
        machine("m03", "RTX 3090", "vast", billed=0.20, offer=0.19, rented=0, ready=80,
                ended=900, end_reason="worker is ending its own rental"),
        machine("m04", "RTX 3090", "vast", billed=None, offer=0.10, rented=0, ready=None,
                ended=300, end_reason="dead launch: never seen ready"),
    ]
    messages = (
        stat_lines("m01", "t-s0", 60, WARM, [0, 1, 0, 2, 1, 0, 1, 1, 0, 1], GPU, forged=True)
        + stat_lines("m02", "t-s1", 60, WARM, [1, 0, 0, 1, 0, 0, 1, 0, 0, 0])
        + stat_lines("m03", "t-s2", 60, SLOW, [0, 0, 1, 0, 0, 0, 0, 0, 0, 1],
                     {"sm_mhz": None, "mem_mhz": None, "temp_c": 70, "power_w": None,
                      "throttle": None}))
    return build_run(root, "20261222-120000-aaa111", machines, messages)


def read_csv(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def setup(rows: list[dict[str, str]], card: str, vendor: str) -> dict[str, dict[str, str]]:
    return {r["quantity"]: r for r in rows if r["card"] == card and r["vendor"] == vendor}


def run_tool(tmp_path: Path, *runs: Path) -> Path:
    out = tmp_path / "out"
    assert pm.main([*(str(r) for r in runs), "--out", str(out), "--label", "test"]) == 0
    return out


# ---- the four named in the plan ----------------------------------------------------------------


def test_setups_expected_matches_and_ratio_ci(tmp_path: Path) -> None:
    out = run_tool(tmp_path, make_measure_run(tmp_path))
    rows = read_csv(out / "setups.csv")
    s = setup(rows, "RTX 5080", "salad")
    # m01 + m02, the forged line left out: 2 x 270 R tries, 7 + 3 matches
    tries = 540 * R
    expected = tries * K / 2**D  # 16.875
    assert float(s["log2_tries"]["value"]) == pytest.approx(math.log2(tries))
    assert s["log2_tries"]["unit"] == "2^x tries"
    assert int(s["matches_observed"]["value"]) == 10
    assert float(s["matches_expected"]["value"]) == pytest.approx(expected)
    ratio = s["match_ratio"]
    assert float(ratio["value"]) == pytest.approx(10 / expected)
    # exact (Garwood) Poisson 95% interval of 10 counts, over the expected count
    assert float(ratio["ci_lo"]) == pytest.approx(4.7953886961324335 / expected, rel=1e-7)
    assert float(ratio["ci_hi"]) == pytest.approx(18.39035604201778 / expected, rel=1e-7)
    assert int(ratio["n"]) == 10
    assert (s["matches_observed"]["kind"], s["matches_expected"]["kind"],
            ratio["kind"]) == ("measured", "derived", "derived")
    assert s["log2_tries_per_s"]["value"] and float(s["log2_tries_per_s"]["value"]) == 20.0
    assert int(s["log2_tries_per_s"]["n"]) == 2
    # the 3090 setup: 2 matches in 135 R tries
    v = setup(rows, "RTX 3090", "vast")
    exp3 = 135 * R * K / 2**D
    assert float(v["match_ratio"]["ci_lo"]) == pytest.approx(0.24220927854396496 / exp3,
                                                             rel=1e-7)
    assert float(v["match_ratio"]["ci_hi"]) == pytest.approx(7.22468766772396 / exp3, rel=1e-7)
    assert float(v["log2_tries_per_s"]["value"]) == 19.0
    # the run's pooled row: every machine
    a = setup(rows, "all", "all")
    assert int(a["matches_observed"]["value"]) == 12
    assert float(a["matches_expected"]["value"]) == pytest.approx(675 * R * K / 2**D)
    assert {r["K"] for r in rows} == {"32"} and {r["D"] for r in rows} == {"30"}
    assert {r["log2_K"] for r in rows} == {"5"}
    summary = json.loads((out / "summary.json").read_text())
    run = summary["runs"][0]
    assert run["invalid_stat_lines"]["value"] == 1 and run["K"]["value"] == 32
    pooled = summary["pooled_by_D"]["30"]["match_ratio"]
    assert pooled["value"] == pytest.approx(12 / (675 * R * K / 2**D))
    assert pooled["kind"] == "derived" and pooled["n"] == 12


def test_cost_bases_and_tail_k(tmp_path: Path) -> None:
    out = run_tool(tmp_path, make_measure_run(tmp_path))
    rows = read_csv(out / "setups.csv")
    s = setup(rows, "RTX 5080", "salad")
    # in-task: billed $/h over sustained tries/s, per 2^40 tries (median over m01, m02)
    in_task = 0.15 / 3600 / R * 2**40
    assert float(s["usd_per_2p40_in_task"]["value"]) == pytest.approx(in_task)
    # Salad's price is its list price, assumed to be what it bills (spec 8a)
    assert s["usd_per_2p40_in_task"]["kind"] == "assumed"
    rented = 2 * 0.15 * 1200 / 3600
    tail = 2 * 0.15 * 1860 / 3600  # Salad's assumed 1,860 s tail
    per = 2**40 / (540 * R)
    for k, q in enumerate(("usd_per_2p40_all_rented", "usd_per_2p40_all_rented_tail_k1",
                           "usd_per_2p40_all_rented_tail_k2")):
        assert float(s[q]["value"]) == pytest.approx((rented + k * tail) * per)
        assert s[q]["unit"] == "$ per 2^40 tries"
    v = setup(rows, "RTX 3090", "vast")
    assert float(v["usd_per_2p40_in_task"]["value"]) == pytest.approx(0.20 / 3600 / (R / 2)
                                                                      * 2**40)
    assert v["usd_per_2p40_in_task"]["kind"] == "derived"  # Vast's billed dph_total: measured
    # all rented time: the dead launch (m04, offer 0.10 x 1.10, 300 s) is in it, estimated
    rented3 = (0.20 * 900 + 0.11 * 300) / 3600
    tail3 = (0.20 + 0.11) * 600 / 3600  # Vast: the lab's 600 s rule
    per3 = 2**40 / (135 * R)
    assert float(v["usd_per_2p40_all_rented"]["value"]) == pytest.approx(rented3 * per3)
    assert v["usd_per_2p40_all_rented"]["kind"] == "estimated"
    assert float(v["usd_per_2p40_all_rented_tail_k1"]["value"]) == pytest.approx(
        (rented3 + tail3) * per3)
    assert float(v["usd_per_2p40_all_rented_tail_k2"]["value"]) == pytest.approx(
        (rented3 + 2 * tail3) * per3)
    assert v["usd_per_2p40_all_rented_tail_k1"]["kind"] == "assumed"
    assert v["usd_per_2p40_all_rented_tail_k2"]["kind"] == "assumed"
    # matches per $ on each basis: expected matches per try (K / 2^D) over $ per try
    mpu = float(v["matches_per_usd_in_task"]["value"])
    assert mpu == pytest.approx(K / 2**D * 2**40 / float(v["usd_per_2p40_in_task"]["value"]))
    assert float(v["matches_per_usd_all_rented_tail_k2"]["value"]) == pytest.approx(
        K / 2**D / ((rented3 + 2 * tail3) / (135 * R)))
    summary = json.loads((out / "summary.json").read_text())
    tails = summary["assumptions"]["billing_tail_s"]
    assert tails["salad"]["value"] == 1860 and tails["salad"]["kind"] == "assumed"
    assert tails["vast"]["value"] == 600 and tails["vast"]["kind"] == "assumed"
    assert "lab rule" in tails["vast"]["note"]
    run = summary["runs"][0]
    assert run["rented_usd"]["value"] == pytest.approx(rented + rented3)
    assert run["tail_usd"]["value"] == pytest.approx(tail + tail3)
    assert run["tail_usd"]["kind"] == "assumed"
    spent = run["lab_spent_usd"]
    assert (spent["value"], spent["kind"], spent["unit"]) == (0.42, "assumed", "$")


def scaling_runs(root: Path) -> tuple[Path, Path]:
    """S: one RTX 5080 at R. F: four alive, three searching at R and one idle throughout."""
    def alive(key: str) -> dict[str, Any]:
        return machine(key, "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=30,
                       ended=1200, end_reason="run stopped")
    flat = [30 * R] * 30
    none = [0] * 30
    single = build_run(root, "20261222-120000-bbb222", [alive("m01")],
                       stat_lines("m01", "s-s0", 60, flat, none))
    msgs = [m for i, k in enumerate(("m01", "m02", "m03"))
            for m in stat_lines(k, f"f-s{i}", 60, flat, none)]
    fleet = build_run(root, "20261222-120000-ccc333",
                      [alive(k) for k in ("m01", "m02", "m03", "m04")], msgs,
                      downs=(1.0, 2.0, 3.0, 4.0, 10.0))
    return single, fleet


def test_scaling_efficiency(tmp_path: Path) -> None:
    single, fleet = scaling_runs(tmp_path)
    out = run_tool(tmp_path, single, fleet)
    rows = read_csv(out / "scaling.csv")
    by = {(r["run"], r["quantity"]): r for r in rows}
    f = fleet.name
    assert int(float(by[(f, "machines_alive")]["value"])) == 4
    assert float(by[(f, "log2_aggregate_tries_per_s")]["value"]) == pytest.approx(
        math.log2(3 * R))
    assert by[(f, "log2_aggregate_tries_per_s")]["unit"] == "2^x tries/s"
    eff = by[(f, "efficiency")]
    assert float(eff["value"]) == pytest.approx(0.75)
    assert eff["kind"] == "derived" and single.name in eff["method"]
    assert float(by[(single.name, "efficiency")]["value"]) == pytest.approx(1.0)
    # latencies: up = the loop's call minus the worker's read (1.8 s each); down from seen lines
    assert float(by[(f, "up_s_p50")]["value"]) == pytest.approx(1.8)
    assert float(by[(f, "up_s_p95")]["value"]) == pytest.approx(1.8)
    assert int(by[(f, "up_s_p50")]["n"]) == 90
    assert float(by[(f, "down_s_p50")]["value"]) == pytest.approx(3.0)
    assert float(by[(f, "down_s_p95")]["value"]) == pytest.approx(8.8)
    assert by[(f, "down_s_p95")]["kind"] == "measured"
    # pass: the lab's own median (manifest); tick: not in fleet_loop.log -- empty, said so
    assert float(by[(f, "pass_s_p50")]["value"]) == pytest.approx(0.4)
    assert by[(f, "pass_s_p95")]["value"] == "" and by[(f, "pass_s_p95")]["kind"] == "missing"
    assert by[(f, "tick_s_p95")]["value"] == "" and "fleet_loop.log" in by[(f, "tick_s_p95")][
        "note"]
    # alone, the fleet run is its own reference (its median machine): still 0.75 here
    out2 = tmp_path / "out2"
    assert pm.main([str(fleet), "--out", str(out2)]) == 0
    eff2 = {r["quantity"]: r for r in read_csv(out2 / "scaling.csv")}["efficiency"]
    assert float(eff2["value"]) == pytest.approx(0.75) and "median machine" in eff2["method"]


def test_scaling_steady_state_survives_a_late_replacement(tmp_path: Path) -> None:
    """A machine that joins late (a replacement) must not push the ramp's end past the run:
    the steady minutes start once 90% of the most warm machines are warm."""
    def alive(key: str, ready: float) -> dict[str, Any]:
        return machine(key, "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0,
                       ready=ready, ended=1200, end_reason="run stopped")
    flat = [30 * R] * 30
    none = [0] * 30
    msgs = [m for i, k in enumerate(("m01", "m02", "m03", "m04", "m05", "m06", "m07", "m08",
                                     "m09", "m10"))
            for m in stat_lines(k, f"f-s{i}", 60, flat, none)]
    msgs += stat_lines("m11", "f-s10", 780, [30 * R] * 6, [0] * 6)  # joins at 13 min
    keys = [f"m{i:02d}" for i in range(1, 11)]
    run = build_run(tmp_path, "20261222-120000-eee555",
                    [alive(k, 30) for k in keys] + [alive("m11", 760)], msgs)
    out = run_tool(tmp_path, run)
    by = {r["quantity"]: r for r in read_csv(out / "scaling.csv")}
    assert by["efficiency"]["value"] != "" and int(by["efficiency"]["n"]) >= 8
    assert float(by["efficiency"]["value"]) == pytest.approx(1.0)


_TRIES = re.compile(r"tries", re.I)


RAW = ("stat_lines.csv", "tries")  # each line's exact count: raw data, kept to re-derive


def _labels(out: Path, summary: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for p in sorted(out.glob("*.csv")):
        with open(p, newline="", encoding="utf-8") as f:
            rows = list(csv.reader(f))
        head = rows[0]
        labels += [h for h in head if (p.name, h) != RAW]
        if "unit" in head:
            i = head.index("unit")
            labels += [r[i] for r in rows[1:]]
    for name, cols in summary["columns"].items():
        for col, meta in cols.items():
            if (name, col) != RAW:
                labels += [col, meta["unit"]]
    for fig in summary["figures"].values():
        labels += [fig["title"], fig["x_label"], fig["y_label"]]

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            labels.extend(str(k) for k in v)
            for k, x in v.items():
                if k == "unit":
                    labels.append(str(x))
                if k != "params":  # the experiment's own config keys, as it names them
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk({k: v for k, v in summary.items() if k not in ("figures", "columns")})
    return labels


def test_units_are_powers_of_two_in_labels(tmp_path: Path) -> None:
    single, fleet = scaling_runs(tmp_path)
    out = run_tool(tmp_path, make_measure_run(tmp_path), single, fleet)
    summary = json.loads((out / "summary.json").read_text())
    labels = _labels(out, summary)
    assert labels
    tries_labels = [x for x in labels if _TRIES.search(x)]
    assert tries_labels
    for x in tries_labels:  # every label about tries is in powers of two
        assert ("log2" in x or "2^" in x or "2p40" in x), x
    for x in labels:  # and nothing in decimal multiples
        low = x.lower()
        assert not re.search(r"1e\d|e\+\d|10\^|\bg/s\b|giga|per_?1e|1e12|per 10", low), x
    units = {r["unit"] for name in ("setups.csv", "scaling.csv")
             for r in read_csv(out / name)}
    for u in units:
        if _TRIES.search(u):
            assert u in {"2^x tries", "2^x tries/s", "$ per 2^40 tries"}, u


# ---- the rest of the outputs -------------------------------------------------------------------


def test_poisson_helpers() -> None:
    assert pm.poisson_ci(0) == (0.0, pytest.approx(3.6888794541139354, rel=1e-9))
    lo, hi = pm.poisson_ci(3)
    assert lo == pytest.approx(0.6186721228956014, rel=1e-9)
    assert hi == pytest.approx(8.767273069742323, rel=1e-9)
    lo, hi = pm.poisson_ci(20000)  # large counts stay exact and fast
    assert lo < 20000 < hi and (hi - lo) / 2 / 20000 == pytest.approx(1.96 / 20000**0.5,
                                                                       rel=0.01)
    assert (pm.poisson_quantile(16.875, 0.025), pm.poisson_quantile(16.875, 0.975)) == (9, 25)
    assert pm.chi2_sf(12.0, 7) == pytest.approx(0.10055886850835878, rel=1e-8)
    assert pm.percentile([1.0, 2.0, 3.0, 4.0, 10.0], 95) == pytest.approx(8.8)
    assert pm.group_count_k("4", "8-8", 7) == 32
    # lo-hi sizes are drawn per group exactly as experiments/powchain/derive.py draws them
    sys.path.insert(0, str(REPO / "experiments/powchain"))
    try:
        import derive  # type: ignore[import-not-found]
    finally:
        sys.path.pop(0)
    assert pm.group_count_k("1024", "3072-5120", 1) == sum(derive.group_sizes(1, 1024,
                                                                              "3072-5120"))


def test_stat_lines_and_machines(tmp_path: Path) -> None:
    out = run_tool(tmp_path, make_measure_run(tmp_path))
    lines = read_csv(out / "stat_lines.csv")
    assert len(lines) == 31  # 30 + the forged one, which is marked and not counted
    forged = [r for r in lines if r["verdict"] == "invalid"]
    assert len(forged) == 1 and forged[0]["counted"] == "False"
    m1 = [r for r in lines if r["machine"] == "m01" and r["counted"] == "True"]
    assert [int(r["tries"]) for r in m1] == WARM
    assert (m1[0]["card"], m1[0]["vendor"], float(m1[0]["dph"])) == ("RTX 5080", "salad", 0.15)
    assert m1[0]["dph_kind"] == "assumed"
    assert (m1[0]["gpu_sm_mhz"], m1[0]["gpu_power_w"], m1[0]["gpu_throttle"]) == (
        "2617", "280.5", "0x0")
    assert [r["sustained"] for r in m1] == ["False"] * 2 + ["True"] * 8
    assert float(m1[5]["log2_tries_per_s"]) == pytest.approx(20.0)
    m3 = [r for r in lines if r["machine"] == "m03"]
    assert m3[0]["gpu_sm_mhz"] == "" and m3[0]["gpu_temp_c"] == "70"
    assert m3[0]["dph_kind"] == "measured"
    ms = {r["machine"]: r for r in read_csv(out / "machines.csv")}
    assert float(ms["m01"]["log2_tries_per_s_sustained"]) == pytest.approx(20.0)
    assert int(ms["m01"]["sustained_lines"]) == 8
    assert float(ms["m03"]["boot_s"]) == pytest.approx(80.0)
    assert float(ms["m03"]["life_s"]) == pytest.approx(900.0)
    assert ms["m03"]["end_reason"] == "worker is ending its own rental"
    assert float(ms["m03"]["rented_usd"]) == pytest.approx(0.20 * 900 / 3600)
    assert ms["m04"]["boot_s"] == "" and ms["m04"]["log2_tries_per_s_sustained"] == ""
    assert float(ms["m04"]["dph"]) == pytest.approx(0.11) and ms["m04"]["dph_kind"] == "estimated"
    assert float(ms["m04"]["tail_s"]) == 600.0 and float(ms["m01"]["tail_s"]) == 1860.0
    summary = json.loads((out / "summary.json").read_text())
    cols = summary["columns"]
    for name in ("stat_lines.csv", "machines.csv", "matches_t.csv"):
        head = list(read_csv(out / name)[0])
        for h in head:  # every column of the wide tables has a unit and a kind on record
            assert h in cols[name], (name, h)
            assert cols[name][h]["kind"] in KINDS | {"label", "per row"}, (name, h)


def test_matches_t_and_rescaling(tmp_path: Path) -> None:
    out = run_tool(tmp_path, make_measure_run(tmp_path))
    rows = read_csv(out / "matches_t.csv")
    obs = [int(r["cum_matches_observed"]) for r in rows]
    assert obs == sorted(obs) and obs[-1] == 12
    last = rows[-1]
    assert float(last["cum_matches_expected"]) == pytest.approx(675 * R * K / 2**D)
    assert float(last["log2_cum_tries"]) == pytest.approx(math.log2(675 * R))
    assert all(int(r["band_lo"]) <= float(r["cum_matches_expected"]) <= int(r["band_hi"])
               for r in rows if float(r["cum_matches_expected"]) > 0)
    assert [int(r["minute"]) for r in rows] == list(range(1, len(rows) + 1))
    summary = json.loads((out / "summary.json").read_text())
    resc = summary["runs"][0]["rescaling"]
    assert resc["kind"] == "derived" and 0.0 <= resc["p_value"] <= 1.0


def test_every_number_has_a_kind(tmp_path: Path) -> None:
    single, fleet = scaling_runs(tmp_path)
    out = run_tool(tmp_path, make_measure_run(tmp_path), single, fleet)
    for name in ("setups.csv", "scaling.csv"):
        for r in read_csv(out / name):
            if r["value"] == "":
                assert r["kind"] == "missing" and r["note"], r
            else:
                assert r["kind"] in KINDS, r
    summary = json.loads((out / "summary.json").read_text())

    def walk(v: Any, path: str) -> None:
        if isinstance(v, dict):
            if "value" in v:
                assert v.get("kind") in KINDS | {"missing"}, path
            for k, x in v.items():
                if k not in ("columns", "figures"):
                    walk(x, f"{path}.{k}")
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, f"{path}[{i}]")
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            # a bare number is allowed only as part of a kinded record (value/ci/n) or a param
            assert re.search(r"\.(value|ci_lo|ci_hi|n|p_value|statistic|df|bins)$", path), path
    walk(summary, "")


def test_figures(tmp_path: Path) -> None:
    pytest.importorskip("matplotlib")
    single, fleet = scaling_runs(tmp_path)
    out = run_tool(tmp_path, make_measure_run(tmp_path), single, fleet)
    summary = json.loads((out / "summary.json").read_text())
    names = set(summary["figures"])
    assert names == {"matches_t", "tries_per_s", "matches_per_usd_vs_k", "scaling_efficiency"}
    for fig in summary["figures"].values():
        png = out / fig["file"]
        assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_partial_and_missing_runs(tmp_path: Path) -> None:
    run = tmp_path / "20261222-130000-ddd444"
    run.mkdir()
    (run / "manifest.json").write_text("{not json")
    out = tmp_path / "out"
    assert pm.main([str(run), "--out", str(out)]) == 0
    summary = json.loads((out / "summary.json").read_text())
    assert any("manifest.json" in p for p in summary["problems"])
    assert any("live/log.jsonl" in p for p in summary["problems"])
    assert (out / "setups.csv").exists()
    assert pm.main([str(tmp_path / "nope"), "--out", str(out)]) == 2
