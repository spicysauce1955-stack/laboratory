"""scripts/powchain_measure.py on synthetic measure-mode run directories. The live/ files are
written by the lab's own ``LiveRun`` (so the call lines carry ``ids``, ``payloads``, ``machines``,
``read_at`` and ``received_at`` exactly as a real run's do); manifest, fleet_state,
fleet_decisions and fleet_spec are written by hand in the shapes the lab writes them."""

from __future__ import annotations

import csv
import hashlib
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
GPU = {"sm_mhz": 2617, "mem_mhz": 15001, "temp_c": 61, "power_w": 280.5, "throttle": "0x0",
       "read_s": 0.042}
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
               gpu: dict[str, Any] | None = None, forged: bool = False,
               invalid: tuple[int, ...] = (), bare: tuple[int, ...] = ()) -> list[Message]:
    """One attempt's measure-mode stat lines: line k covers epoch e0 + k and is written at the
    epoch's end (worker clock), read by the worker 0.5 s later and received by the loop 2 s
    after it was written. A ``forged`` extra line follows the last one; lines in ``invalid``
    are forged too (the referee rejects them); lines in ``bare`` carry no match fields."""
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
        if (forged and k == len(rows) - 1) or k in invalid:
            payload["forged"] = True
        if k in bare:
            for f in ("owners", "matches", "matches_n", "rows"):
                del payload[f]
        out.append(Message(task_id=task, attempt=1, machine=machine, seq=k + 1,
                           read_at=datetime.fromtimestamp(t + 0.5, UTC),
                           received_at=datetime.fromtimestamp(t + 2.0, UTC), payload=payload))
    return out


def machine(key: str, gpu: str, provider: str, *, billed: float | None, offer: float | None,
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
              downs: tuple[float, ...] = (), params: dict[str, str] | None = None,
              loop_log: str = "") -> Path:
    params = PARAMS if params is None else params
    run = root / name
    (run / "tasks").mkdir(parents=True)
    live = LiveRun.open(run, referee, params, at(0))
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
        "2026-12-22T12:00:01Z lab-fleet-loop: run x: 3 task(s), budget $2.50, fixed mode\n"
        + loop_log)
    (run / "manifest.json").write_text(json.dumps({
        "job_id": name, "status": "succeeded", "end_reason": "goal reached: x",
        "started_at": at(0).isoformat(), "ended_at": at(end_s).isoformat(),
        "code": {"git_commit": "abc"}, "lab_version": "0.15.1",
        "run": {"resolved_config": {"grid": {k: [v] for k, v in params.items()}}},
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
    assert eff["kind"] == "derived" and single.name in eff["method"] and eff["reason"] == ""
    assert float(by[(single.name, "efficiency")]["value"]) == pytest.approx(1.0)
    # latencies: up = the loop's call minus the worker's read (1.8 s each); down from seen lines
    assert float(by[(f, "up_s_p50")]["value"]) == pytest.approx(1.8)
    assert float(by[(f, "up_s_p95")]["value"]) == pytest.approx(1.8)
    assert int(by[(f, "up_s_p50")]["n"]) == 90
    assert float(by[(f, "down_s_p50")]["value"]) == pytest.approx(3.0)
    assert float(by[(f, "down_s_p95")]["value"]) == pytest.approx(8.8)
    assert by[(f, "down_s_p95")]["kind"] == "measured"
    # pass: the lab's own median (manifest); tick: no [tick] lines in this log -- empty, said so
    assert float(by[(f, "pass_s_p50")]["value"]) == pytest.approx(0.4)
    assert by[(f, "pass_s_p95")]["value"] == "" and by[(f, "pass_s_p95")]["kind"] == "missing"
    tick = by[(f, "tick_s_p95_scheduled")]
    assert tick["value"] == "" and "[tick]" in tick["note"]
    # alone, the fleet run has no one-machine reference: its own median machine stands in,
    # which is a fallback -- estimated, and the reason says so
    out2 = tmp_path / "out2"
    assert pm.main([str(fleet), "--out", str(out2)]) == 0
    eff2 = {r["quantity"]: r for r in read_csv(out2 / "scaling.csv")}["efficiency"]
    assert float(eff2["value"]) == pytest.approx(0.75)
    assert eff2["kind"] == "estimated" and "median machine" in eff2["reason"]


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
    assert m1[0]["gpu_read_s"] == "0.042"  # the read's own duration (M1)
    assert m3[0]["gpu_sm_mhz"] == "" and m3[0]["gpu_temp_c"] == "70"
    assert m3[0]["gpu_read_s"] == ""  # a worker before read_s: an empty cell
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
    assert names == {"matches_t", "tries_per_s", "matches_per_usd_vs_k", "scaling_efficiency",
                     "solved_groups_t"}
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


# ---- fix round 1 (review of Task 5) ------------------------------------------------------------


def test_rates_across_an_uncounted_line_and_bare_lines_keep_tries(tmp_path: Path) -> None:
    """dt runs to the attempt's previous line whether or not that line counted; a line with no
    match fields keeps its tries (rates, cost) but is left out of observed/expected; lines
    delivered out of order are put back in the worker's order."""
    machines = [machine("m01", "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=50,
                        ended=1200, end_reason="x"),
                machine("m02", "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=50,
                        ended=1200, end_reason="x")]
    m1 = stat_lines("m01", "t-s0", 60, WARM, [1] * 10, invalid=(5,), bare=(7,))
    m2 = stat_lines("m02", "t-s1", 60, WARM, [0] * 10)
    # m02's lines 4 and 5 reach the loop in the opposite order
    a, b = m2[4], m2[5]
    m2[4] = Message(a.task_id, a.attempt, a.machine, a.seq, a.read_at, b.received_at, a.payload)
    m2[5] = Message(b.task_id, b.attempt, b.machine, b.seq, b.read_at, a.received_at, b.payload)
    out = run_tool(tmp_path, build_run(tmp_path, "20261222-120000-fff666", machines, m1 + m2))
    lines = read_csv(out / "stat_lines.csv")
    r1 = [r for r in lines if r["machine"] == "m01"]
    assert r1[5]["counted"] == "False" and r1[5]["log2_tries_per_s"] == ""
    assert float(r1[6]["log2_tries_per_s"]) == pytest.approx(20.0)  # not 19 (two intervals)
    assert r1[7]["counted"] == "True" and r1[7]["matches_n"] == ""
    assert float(r1[7]["log2_tries_per_s"]) == pytest.approx(20.0)
    r2 = [r for r in lines if r["machine"] == "m02"]
    assert all(float(r["log2_tries_per_s"]) == pytest.approx(20.0) for r in r2[2:])
    ms = {r["machine"]: r for r in read_csv(out / "machines.csv")}
    assert float(ms["m01"]["log2_tries"]) == pytest.approx(math.log2(240 * R))
    assert int(ms["m01"]["sustained_lines"]) == 7 and int(ms["m02"]["sustained_lines"]) == 8
    s = setup(read_csv(out / "setups.csv"), "RTX 5080", "salad")
    assert float(s["log2_tries"]["value"]) == pytest.approx(math.log2(510 * R))
    # observed/expected only over lines whose matches are known: m01 without lines 5 and 7
    assert int(s["matches_observed"]["value"]) == 8
    assert float(s["matches_expected"]["value"]) == pytest.approx(480 * R * K / 2**D)
    assert "1 line(s)" in s["matches_expected"]["note"]
    run = json.loads((out / "summary.json").read_text())["runs"][0]
    assert run["stat_lines_matches_unknown"]["value"] == 1


def _one(root: Path, name: str, *, d: int = D, machines_n: int = 1, rated: int = 1) -> Path:
    """A run of ``machines_n`` RTX 5080 machines on Salad, ``rated`` of them searching at R."""
    ms = [machine(f"m{i:02d}", "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=30,
                  ended=1200, end_reason="x") for i in range(1, machines_n + 1)]
    msgs = [m for i in range(1, rated + 1)
            for m in stat_lines(f"m{i:02d}", f"o-s{i}", 60, [30 * R] * 30, [0] * 30)]
    return build_run(root, name, ms, msgs, params=dict(PARAMS, difficulty=str(d)))


def test_scaling_reference_matches_card_vendor_k_d(tmp_path: Path) -> None:
    single, fleet = scaling_runs(tmp_path)
    other_d = _one(tmp_path, "20261222-120000-ggg777", d=D + 1)
    survivor = _one(tmp_path, "20261222-120000-hhh888", machines_n=2, rated=1)
    out = run_tool(tmp_path, fleet, other_d, survivor)  # no true reference among them
    by = {(r["run"], r["quantity"]): r for r in read_csv(out / "scaling.csv")}
    eff = by[(fleet.name, "efficiency")]
    assert eff["kind"] == "estimated" and other_d.name not in eff["method"]
    assert survivor.name not in eff["method"] and "no one-machine run" in eff["reason"]
    out2 = tmp_path / "out2"
    assert pm.main([str(fleet), str(single), str(other_d), "--out", str(out2)]) == 0
    by2 = {(r["run"], r["quantity"]): r for r in read_csv(out2 / "scaling.csv")}
    assert by2[(fleet.name, "efficiency")]["kind"] == "derived"
    # other_d (D=31) has no reference of its own D: single (D=30) is not used for it
    assert by2[(other_d.name, "efficiency")]["kind"] == "derived"  # it is its own reference
    assert single.name not in by2[(other_d.name, "efficiency")]["method"]


def test_scaling_counts_only_the_machines_it_divides_by(tmp_path: Path) -> None:
    ms = [machine(k, "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=30,
                  ended=1200, end_reason="x") for k in ("m01", "m02")]
    ms.append(machine("m03", "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=None,
                      ended=1200, end_reason="never seen ready"))
    msgs = [m for i, k in enumerate(("m01", "m02", "m03", "m99"))  # m99: not in fleet_state
            for m in stat_lines(k, f"n-s{i}", 60, [30 * R] * 30, [0] * 30)]
    out = run_tool(tmp_path, build_run(tmp_path, "20261222-120000-iii999", ms, msgs))
    by = {r["quantity"]: r for r in read_csv(out / "scaling.csv")}
    assert float(by["log2_aggregate_tries_per_s"]["value"]) == pytest.approx(math.log2(2 * R))
    assert float(by["efficiency"]["value"]) == pytest.approx(1.0)


def test_tails_only_where_assumed_and_prices(tmp_path: Path) -> None:
    ms = [machine("m01", "RTX 5080", "runpod", billed=None, offer=0.30, rented=0, ready=50,
                  ended=1200, end_reason="x"),
          machine("m02", "RTX 5080", "vast", billed=0.20, offer=0.20, rented=0, ready=50,
                  ended=1200, end_reason="x"),
          machine("m03", "RTX 5080", "vast", billed=None, offer=None, rented=0, ready=50,
                  ended=1200, end_reason="x"),
          machine("m04", "RTX 5080", "vast", billed=0.20, offer=0.20, rented=600, ready=None,
                  ended=500, end_reason="clock trouble")]
    msgs = (stat_lines("m01", "p-s0", 60, WARM, [0] * 10)
            + stat_lines("m02", "p-s1", 60, WARM, [0] * 10)
            + stat_lines("m03", "p-s2", 60, WARM, [0] * 10))
    out = run_tool(tmp_path, build_run(tmp_path, "20261222-120000-jjj000", ms, msgs))
    rows = read_csv(out / "setups.csv")
    rp = setup(rows, "RTX 5080", "runpod")
    for k in (1, 2):  # RunPod has no assumed tail: no tail rows, said why
        row = rp[f"usd_per_2p40_all_rented_tail_k{k}"]
        assert row["value"] == "" and row["kind"] == "missing" and "runpod" in row["note"]
        assert rp[f"matches_per_usd_all_rented_tail_k{k}"]["value"] == ""
    assert rp["usd_per_2p40_all_rented"]["value"] != ""
    ms_rows = {r["machine"]: r for r in read_csv(out / "machines.csv")}
    # the 1.10 estimate is Vast's rule (R39); RunPod's offer stands in as it is, estimated
    assert float(ms_rows["m01"]["dph"]) == pytest.approx(0.30)
    assert ms_rows["m01"]["dph_kind"] == "estimated"
    assert ms_rows["m01"]["tail_s"] == ""
    # a negative lifetime (ended before rented) is clamped to 0 and flagged
    assert float(ms_rows["m04"]["life_s"]) == 0.0 and ms_rows["m04"]["life_kind"] == "estimated"
    v = setup(rows, "RTX 5080", "vast")
    # m03 has no price: left out of the cost, named, with the reason
    assert "m03" in v["usd_per_2p40_all_rented"]["note"]
    assert "no $/h" in v["usd_per_2p40_all_rented"]["note"]
    summary = json.loads((out / "summary.json").read_text())
    assert any("m04" in p and "before" in p for p in summary["problems"])
    run = summary["runs"][0]
    assert run["tail_usd"]["kind"] == "missing" and "m01" in run["tail_usd"]["note"]


def test_figures_failure_never_stops_the_tables(tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("renderer exploded")
    monkeypatch.setattr(pm, "figures", boom)
    out = tmp_path / "out"
    assert pm.main([str(make_measure_run(tmp_path)), "--out", str(out)]) == 0
    summary = json.loads((out / "summary.json").read_text())
    assert any("figures" in p and "renderer exploded" in p for p in summary["problems"])
    assert summary["figures"] == {}
    for name in ("stat_lines", "machines", "setups", "matches_t", "scaling"):
        assert (out / f"{name}.csv").stat().st_size > 0


def test_log_duplicates_and_key_seed(tmp_path: Path) -> None:
    single, fleet = scaling_runs(tmp_path)
    log = fleet / "live" / "log.jsonl"
    calls = [json.loads(x) for x in log.read_text().splitlines()
             if json.loads(x).get("kind") == "call" and json.loads(x).get("ids")]
    again = dict(calls[-1])  # a repeated call line, and the same one without digests
    bare = {k: v for k, v in calls[-2].items() if k != "payload_sha256"}
    with open(log, "a") as f:
        f.write(json.dumps(again) + "\n" + json.dumps(bare) + "\n")
    out = run_tool(tmp_path, fleet)
    assert len(read_csv(out / "stat_lines.csv")) == 90
    by = {r["quantity"]: r for r in read_csv(out / "scaling.csv")}
    assert int(by["up_s_p50"]["n"]) == 90
    # key_seed missing: drawn group sizes cannot be known (an error, not seed 0)
    params = {k: v for k, v in PARAMS.items() if k != "key_seed"}
    p2 = build_run(tmp_path, "20261222-120000-kkk111", [], [],
                   params=dict(params, group_size="3072-5120"))
    out2 = tmp_path / "out2"
    assert pm.main([str(p2), "--out", str(out2)]) == 0
    s2 = json.loads((out2 / "summary.json").read_text())
    assert s2["runs"][0]["K"]["kind"] == "missing"
    assert any("key_seed" in p for p in s2["problems"])
    p3 = build_run(tmp_path, "20261222-120000-lll222", [], [], params=params)  # 8-8: no draw
    out3 = tmp_path / "out3"
    assert pm.main([str(p3), "--out", str(out3)]) == 0
    assert json.loads((out3 / "summary.json").read_text())["runs"][0]["K"]["value"] == 32


def test_tick_lines_from_fleet_loop_log(tmp_path: Path) -> None:
    """R-M3: ``[tick] n=<int> kind=<scheduled|handoff> s=<float> machines=<int>``."""
    log = "".join(f"2026-12-22T12:0{i}:00Z lab-fleet-loop: [tick] n={i} kind=scheduled "
                  f"s={s} machines=4\n" for i, s in enumerate((10.0, 12.0, 14.0, 16.0, 30.0)))
    log += ("2026-12-22T12:05:01Z lab-fleet-loop: [tick] n=5 kind=handoff s=1.0 machines=4\n"
            "2026-12-22T12:05:02Z lab-fleet-loop: [tick] n=6 kind=handoff s=2.0 machines=4\n"
            "2026-12-22T12:05:03Z lab-fleet-loop: [tick] n=7 kind=weird s=9 machines=4\n"
            "2026-12-22T12:05:04Z lab-fleet-loop: m01 rented on Salad: [tick] n=x\n")
    ms = [machine("m01", "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=30,
                  ended=1200, end_reason="x")]
    run = build_run(tmp_path, "20261222-120000-mmm333", ms,
                    stat_lines("m01", "q-s0", 60, [30 * R] * 30, [0] * 30), loop_log=log)
    out = run_tool(tmp_path, run)
    by = {r["quantity"]: r for r in read_csv(out / "scaling.csv")}
    assert float(by["tick_s_p50_scheduled"]["value"]) == pytest.approx(14.0)
    assert float(by["tick_s_p95_scheduled"]["value"]) == pytest.approx(27.2)
    assert int(by["tick_s_p95_scheduled"]["n"]) == 5
    assert by["tick_s_p95_scheduled"]["kind"] == "measured"
    assert float(by["tick_s_p50_handoff"]["value"]) == pytest.approx(1.5)
    assert float(by["tick_s_p95_handoff"]["value"]) == pytest.approx(1.95)
    assert int(by["tick_s_p50_handoff"]["n"]) == 2


def _rate_line(seq: int, t: float | None, tries: int = 1000) -> dict[str, Any]:
    return {"task": "t", "attempt": 1, "seq": seq, "t": t, "epochs": 1, "counted": True,
            "tries": tries, "dt_s": None, "log2_tries_per_s": None, "rate": None,
            "sustained": False}


def test_rate_gap_limit_is_rotate_plus_max_10_or_two_launches() -> None:
    """epochs x rotate_s + max(10 s, 2 x launch_s): 38 s passes at the default (30 + 10) and
    fails with a 2 s launch only when over 40; a 10 s launch widens the limit to 50 s."""
    for launch_s, gap, rated in ((2.0, 39.0, True), (2.0, 41.0, False),
                                 (10.0, 49.0, True), (10.0, 51.0, False)):
        lines = [_rate_line(1, 0.0), _rate_line(2, gap)]
        pm._rates(lines, 30.0, launch_s)
        assert (lines[1]["rate"] is not None) is rated, (launch_s, gap)


def test_rate_chain_survives_a_line_without_t() -> None:
    """A stat line without ``t`` gets no rate and leaves the chain intact: the next line's
    rate is measured from the last line that has a ``t``."""
    lines = [_rate_line(1, 0.0), _rate_line(2, None), _rate_line(3, 30.0)]
    pm._rates(lines, 30.0, 2.0)
    assert lines[1]["rate"] is None
    assert lines[2]["rate"] == pytest.approx(1000 / 30.0)


# ---- analysis fix: pooled rows, checks, dispersion, solved groups -----------------------------


def one_machine(key: str = "m01") -> list[dict[str, Any]]:
    return [machine(key, "RTX 5080", "salad", billed=0.15, offer=0.15, rented=0, ready=50,
                    ended=1200, end_reason="run stopped (goal reached)")]


def set_hits(msgs: list[Message], hits: list[list[list[int]]],
             matches_n: list[int] | None = None) -> list[Message]:
    """Replace line k's listed records (and, when given, its matches_n)."""
    for k, m in enumerate(msgs):
        m.payload["matches"] = hits[k]
        m.payload["matches_n"] = m.payload["owners"] = (
            len(hits[k]) if matches_n is None else matches_n[k])
        m.payload["rows"] = m.payload["owners"]
    return msgs


def write_result(run: Path, task: str, n_hits: int) -> None:
    d = run / "tasks" / task
    d.mkdir(parents=True, exist_ok=True)
    (d / "result.json").write_text(json.dumps({"matches": [{"b": i} for i in range(n_hits)]}))


def check_by(rows: list[dict[str, str]], check: str) -> list[dict[str, str]]:
    return [r for r in rows if r["check"] == check]


def test_all_rows_stay_and_solved_rows_have_their_own_card(tmp_path: Path) -> None:
    # one setup: the pooled `all` rows stay (downstream readers use them), equal to the setup
    msgs = stat_lines("m01", "t-s0", 60, WARM, [1] * 10)
    run = build_run(tmp_path, "20261222-140000-aaa111", one_machine(), msgs)
    rows = read_csv(run_tool(tmp_path, run) / "setups.csv")
    one, pooled1 = setup(rows, "RTX 5080", "salad"), setup(rows, "all", "all")
    assert pooled1["matches_observed"]["value"] == one["matches_observed"]["value"] == "10"
    assert not any(r["quantity"].startswith("solved") for r in rows if r["card"] == "all")
    assert setup(rows, "run", "run")["solved_groups_observed"]["value"]
    # two setups: the pooled row sums, it copies neither (make_measure_run's 10 + 2)
    rows = read_csv(run_tool(tmp_path / "x", make_measure_run(tmp_path)) / "setups.csv")
    pooled = setup(rows, "all", "all")
    assert pooled["matches_observed"]["value"] == "12"


def test_matches_sum_against_result_and_restarted_pass(tmp_path: Path) -> None:
    ok = stat_lines("m01", "t-s0", 60, WARM, [1] * 10)
    # t-s1: a pass of 3 lines, then the same attempt restarts from seq 1 and runs the full 10
    first = stat_lines("m01", "t-s1", 60, WARM[:3], [2, 2, 2])
    again = stat_lines("m01", "t-s1", 60 + 3 * 30, WARM, [1] * 10)
    short = stat_lines("m01", "t-s2", 60, WARM, [1] * 10)
    run = build_run(tmp_path, "20261222-140100-bbb222", one_machine(), ok + first + again + short)
    write_result(run, "t-s0", 10)
    write_result(run, "t-s1", 10)
    write_result(run, "t-s2", 9)  # one hit fewer than its lines sum to
    out = run_tool(tmp_path, run)
    rows = check_by(read_csv(out / "checks.csv"), "matches_sum")
    by = {r["task"]: r for r in rows}
    assert by["t-s0"]["status"] == "ok" and by["t-s0"]["observed"] == "10"
    assert by["t-s1"]["status"] == "explained_restart" and by["t-s1"]["observed"] == "16"
    assert "last one equals the result" in by["t-s1"]["detail"]
    assert by["t-s2"]["status"] == "mismatch" and by["t-s2"]["expected"] == "9"
    c = json.loads((out / "summary.json").read_text())["runs"][0]["checks"]
    assert (c["tasks_with_result"]["value"], c["tasks_mismatch"]["value"],
            c["tasks_explained_restart"]["value"]) == (3, 1, 1)
    problems = json.loads((out / "summary.json").read_text())["problems"]
    assert any("1 of 3 task(s)" in p for p in problems)
    assert any("explained_restart" in p for p in problems)


def test_task_without_result_file_is_not_checked(tmp_path: Path) -> None:
    run = build_run(tmp_path, "20261222-140200-ccc333", one_machine(),
                    stat_lines("m01", "t-s0", 60, WARM, [1] * 10))
    out = run_tool(tmp_path, run)
    assert check_by(read_csv(out / "checks.csv"), "matches_sum") == []


def test_duplicate_hit_records_across_lines_and_machines(tmp_path: Path) -> None:
    a = set_hits(stat_lines("m01", "t-s0", 60, WARM[:3], [1, 1, 1]),
                 [[[10, 1, 1]], [[11, 2, 1]], [[12, 3, 1]]])
    # the same (epoch, b, i, j) on another machine: the epoch is the line's, so make it match
    b = set_hits(stat_lines("m02", "t-s1", 60, WARM[:3], [1, 1, 1]),
                 [[[10, 1, 1]], [[11, 2, 2]], [[12, 3, 1]]])
    ms = one_machine("m01") + one_machine("m02")
    run = build_run(tmp_path, "20261222-140300-ddd444", ms, a + b)
    out = run_tool(tmp_path, run)
    dups = check_by(read_csv(out / "checks.csv"), "duplicate_hit")
    assert len(dups) == 2  # lines 1 and 3 repeat on the other machine; line 2 differs in j
    assert all(d["status"] == "flag" and d["observed"] == "2" for d in dups)
    c = json.loads((out / "summary.json").read_text())["runs"][0]["checks"]
    assert (c["duplicate_keys"]["value"], c["duplicate_extra_records"]["value"],
            c["hits_listed"]["value"]) == (2, 2, 6)
    # records with a different epoch are different records
    b2 = set_hits(stat_lines("m02", "t-s1", 90, WARM[:3], [1, 1, 1]),
                  [[[10, 1, 1]], [[11, 2, 1]], [[12, 3, 1]]])
    run2 = build_run(tmp_path, "20261222-140301-ddd445", ms, a + b2)
    out2 = run_tool(tmp_path / "y", run2)
    assert check_by(read_csv(out2 / "checks.csv"), "duplicate_hit") == []


def test_dispersion_flags_overdispersed_lines_and_never_filters(tmp_path: Path) -> None:
    lam = 30 * R * K / 2**D  # 0.9375 per full line
    n = 40
    poisson_like = [0, 1, 1, 2, 0, 1, 1, 0, 2, 1] * 4  # mean 0.9, variance ~ 0.5
    msgs = stat_lines("m01", "t-s0", 60, [30 * R] * n, poisson_like)
    clean = run_tool(tmp_path / "a", build_run(tmp_path, "20261222-140400-eee555",
                                               one_machine(), msgs))
    d = check_by(read_csv(clean / "checks.csv"), "dispersion")[0]
    assert d["status"] == "ok" and float(d["observed"]) < 1.0
    wild = [0, 0, 0, 0, 9, 0, 0, 0, 0, 0] * 4
    msgs2 = stat_lines("m01", "t-s0", 60, [30 * R] * n, wild)
    out = run_tool(tmp_path / "b", build_run(tmp_path, "20261222-140401-eee556",
                                             one_machine(), msgs2))
    rows = read_csv(out / "checks.csv")
    d = check_by(rows, "dispersion")[0]
    assert d["status"] == "flag"
    tot = sum(wild)  # conditional on the total, equal tries: expected tot / n per line
    chi_c = sum((x - tot / n) ** 2 / (tot / n) for x in wild)
    assert float(d["observed"]) == pytest.approx(chi_c / (n - 1))
    chi_u = sum((x - lam) ** 2 / lam for x in wild)
    assert float(d["observed_unconditional"]) == pytest.approx(chi_u / n)
    assert float(d["p_value"]) < 1e-6
    lines_flagged = check_by(rows, "dispersion_line")
    assert len(lines_flagged) == 4 and all(r["observed"] == "9" for r in lines_flagged)
    p_tail = 1 - sum(math.exp(-lam) * lam**k / math.factorial(k) for k in range(9))
    p2 = min(1.0, 2 * p_tail)  # two-sided: the side was picked after looking
    assert float(lines_flagged[0]["p_value"]) == pytest.approx(1 - (1 - p2) ** n, rel=1e-6)
    s = setup(read_csv(out / "setups.csv"), "RTX 5080", "salad")
    assert s["matches_observed"]["value"] == str(sum(wild))  # flag only


def _poisson(rng: Any, lam: float) -> int:
    if lam > 50:  # normal approximation is plenty for a test of the test
        return max(0, round(rng.gauss(lam, math.sqrt(lam))))
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


@pytest.mark.parametrize("mean", [0.05, 0.5, 5.0])
def test_dispersion_false_flag_rate_is_near_nominal_at_small_means(mean: float) -> None:
    import random
    rng = random.Random(20261222)
    flagged_c = flagged_u = trials = 0
    for _ in range(300):
        lams = [mean * rng.choice([0.25, 1.0, 1.0, 4.0]) for _ in range(120)]
        xs = [_poisson(rng, lm) for lm in lams]
        if sum(xs) == 0:
            continue
        ds = pm.dispersion_stats(xs, lams)
        trials += 1
        flagged_c += 2 * min(ds["p_c_over"], ds["p_c_under"]) < 0.01
        flagged_u += 2 * min(ds["p_u_over"], ds["p_u_under"]) < 0.01
    assert trials > 250
    assert flagged_c / trials < 0.04 and flagged_u / trials < 0.04, (flagged_c, flagged_u)


def test_rate_mismatch_raises_unconditional_but_not_conditional_dispersion() -> None:
    import random
    rng = random.Random(5)
    lams = [200.0] * 100
    xs = [_poisson(rng, 1.15 * lm) for lm in lams]  # Poisson, but 15% above K / 2^D
    ds = pm.dispersion_stats(xs, lams)
    assert 2 * min(ds["p_u_over"], ds["p_u_under"]) < 1e-6
    assert 2 * min(ds["p_c_over"], ds["p_c_under"]) > 0.01


def test_line_outlier_p_is_two_sided() -> None:
    lam = 4.0
    up = 1 - sum(math.exp(-lam) * lam**k / math.factorial(k) for k in range(10))  # P(X >= 10)
    p, side = pm._poisson_tail(10, lam)
    assert side == "upper" and p == pytest.approx(2 * up)
    assert pm._poisson_tail(4, lam)[0] == 1.0  # at the mean: capped at 1


def test_solved_groups_through_time_and_setups_row(tmp_path: Path) -> None:
    tries = [30 * R] * 3
    # groups are the second record element: line 1 solves 1 and 2, line 2 repeats 2 and adds 3,
    # line 3 repeats 1
    msgs = set_hits(stat_lines("m01", "t-s0", 60, tries, [0, 0, 0]),
                    [[[1, 1, 1], [2, 2, 1], [3, 2, 2]], [[4, 2, 3], [5, 3, 1]], [[6, 1, 2]]])
    run = build_run(tmp_path, "20261222-140500-fff666", one_machine(), msgs)
    out = run_tool(tmp_path, run)
    rows = read_csv(out / "solved_groups_t.csv")
    assert [r["cum_solved_observed"] for r in rows] == ["2", "3", "3"]
    assert [r["cum_hits"] for r in rows] == ["3", "5", "6"]
    for k, r in enumerate(rows, 1):
        assert float(r["log2_cum_tries"]) == pytest.approx(math.log2(30 * R * k))
    first = float(rows[0]["s_since_run_start"])
    assert first == pytest.approx(60 + 30 + 0.01 + 2.0)  # run.t0 = T0; line 1 received then
    assert [float(r["s_since_run_start"]) - first for r in rows] == pytest.approx([0, 30, 60])
    mt = read_csv(out / "matches_t.csv")  # the same origin: minute m ends at 60 m s after t0
    assert float(mt[0]["minute"]) == 1 and first > 60
    assert {r["lower_bound"] for r in rows} == {"False"}
    for k, r in enumerate(rows, 1):
        t = 30 * R * k
        p = 1 - math.exp(-t * 8 / 2**D)
        assert float(r["cum_solved_expected"]) == pytest.approx(4 * p)
        sd = math.sqrt(4 * p * (1 - p))
        assert float(r["band_lo"]) == pytest.approx(max(0.0, 4 * p - 1.96 * sd))
        assert float(r["band_hi"]) == pytest.approx(4 * p + 1.96 * sd)
    sr = setup(read_csv(out / "setups.csv"), "run", "run")
    assert sr["solved_groups_observed"]["value"] == "3"
    assert float(sr["solved_groups_expected"]["value"]) == pytest.approx(
        float(rows[-1]["cum_solved_expected"]))
    assert float(sr["solved_groups_ratio"]["value"]) == pytest.approx(
        3 / float(rows[-1]["cum_solved_expected"]))
    assert sr["solved_groups_expected"]["ci_lo"] and sr["solved_groups_observed"]["kind"] == "measured"


def test_solved_groups_marks_a_line_at_the_list_cap(tmp_path: Path) -> None:
    listed = [[[100 + k, 1 + k % 4, k] for k in range(40)], [[5, 1, 1]]]
    msgs = set_hits(stat_lines("m01", "t-s0", 60, [30 * R] * 2, [0, 0]), listed, [47, 1])
    run = build_run(tmp_path, "20261222-140600-ggg777", one_machine(), msgs)
    out = run_tool(tmp_path, run)
    rows = read_csv(out / "solved_groups_t.csv")
    assert [r["lower_bound"] for r in rows] == ["True", "True"]
    assert [r["lines_at_cap"] for r in rows] == ["1", "1"]
    assert rows[0]["cum_hits"] == "47"  # matches_n is exact; only the records are missing
    note = setup(read_csv(out / "setups.csv"), "run", "run")["solved_groups_observed"]["note"]
    assert "lower bound" in note and "7 hits unlisted" in note
    # a line with exactly 40 hits listed in full is not at the cap
    full = set_hits(stat_lines("m01", "t-s0", 60, [30 * R], [0]), [listed[0]])
    run2 = build_run(tmp_path, "20261222-140601-ggg778", one_machine(), full)
    rows2 = read_csv(run_tool(tmp_path / "z", run2) / "solved_groups_t.csv")
    assert rows2[0]["lower_bound"] == "False"


def test_expected_solved_groups_with_drawn_sizes(tmp_path: Path) -> None:
    params = dict(PARAMS, group_size="4-12", groups="16")
    msgs = set_hits(stat_lines("m01", "t-s0", 60, [30 * R], [0]), [[[1, 1, 1]]])
    run = build_run(tmp_path, "20261222-140700-hhh888", one_machine(), msgs, params=params)
    out = run_tool(tmp_path, run)
    r = read_csv(out / "solved_groups_t.csv")[0]
    sizes = [4 + int.from_bytes(hashlib.sha256(b"powchain-size:7:%d" % i).digest()) % 9
             for i in range(1, 17)]
    assert float(r["cum_solved_expected"]) == pytest.approx(
        sum(1 - math.exp(-30 * R * m / 2**D) for m in sizes))
    assert r["N"] == "16"
    note = setup(read_csv(out / "setups.csv"), "run", "run")["solved_groups_expected"]["method"]
    assert "as drawn from key_seed" in note


def test_out_of_range_group_index_is_counted_and_not_solved(tmp_path: Path) -> None:
    msgs = set_hits(stat_lines("m01", "t-s0", 60, [30 * R] * 2, [0, 0]),
                    [[[1, 1, 1], [2, 9, 1]], [[3, 0, 1]]])  # N = 4: groups 9 and 0 do not exist
    run = build_run(tmp_path, "20261222-140800-iii999", one_machine(), msgs)
    out = run_tool(tmp_path, run)
    bad = check_by(read_csv(out / "checks.csv"), "hit_out_of_range")
    assert len(bad) == 2 and {b["observed"] for b in bad} == {"9", "0"}
    c = json.loads((out / "summary.json").read_text())["runs"][0]["checks"]
    assert c["hits_out_of_range"]["value"] == 2
    assert read_csv(out / "solved_groups_t.csv")[-1]["cum_solved_observed"] == "1"


def test_two_sided_p_keeps_an_underflowed_zero() -> None:
    ds = pm.dispersion_stats([10000] * 3 + [0], [1.0] * 4)
    assert ds["p_u_over"] is not None and ds["p_u_over"] < 1e-12  # may underflow to 0.0
    p = pm.two_sided(ds["p_u_over"], ds["p_u_under"])
    assert p is not None and p < 1e-12  # 0.0 is not "missing": it must not read as 1.0
    assert pm.two_sided(0.4, 0.7) == pytest.approx(0.8)
    assert pm.two_sided(0.7, 0.9) == 1.0
    assert pm.two_sided(None, 0.5) is None
