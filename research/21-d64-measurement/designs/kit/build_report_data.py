#!/usr/bin/env python3
"""Build report-data.json: the compact data behind every figure of the full D=64 report.

Read-only on its inputs; writes only report-data.json next to this script (or --out).
Every number is copied from facts.json or from the saved analysis CSV/JSON files; the only
quantities computed here are (a) down-sampling of time series, (b) sums of machines.csv columns
by block and provider, and (c) the closed-form projection curves 1 - exp(-t M / 2^D) summed over
equal groups (the same formula derive_facts.py uses), tabulated at fixed tries.

    python build_report_data.py [--root WORKTREES_DIR] [--out PATH]
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_ROOT = HERE.parents[4]  # .../.worktrees (kit, designs, 21-..., research, measure, .worktrees)
MAX_PTS = 300


def rnd(x, nd=4):
    if x is None or x == "":
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return x
    if math.isnan(v):
        return None
    return round(v, nd)


def read_csv(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def downsample_time(rows, tkey, n=MAX_PTS):
    """Step-hold resample onto n evenly spaced times; keeps the first and the last row."""
    rows = sorted(rows, key=lambda r: float(r[tkey]))
    if len(rows) <= n:
        return rows
    t0, t1 = float(rows[0][tkey]), float(rows[-1][tkey])
    out, j = [], 0
    for k in range(n):
        t = t0 + (t1 - t0) * k / (n - 1)
        while j + 1 < len(rows) and float(rows[j + 1][tkey]) <= t:
            j += 1
        out.append(rows[j])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    ap.add_argument("--out", type=Path, default=HERE / "report-data.json")
    a = ap.parse_args()
    wt = a.root
    meas = wt / "measure"
    run = wt / "d64-run"
    kdir = meas / "research/21-d64-measurement"
    ana = run / "programme/analysis"
    facts = json.loads((kdir / "facts.json").read_text())
    plan = json.loads((meas / "scripts/powchain_programme_d64.json").read_text())
    ledger = [json.loads(line) for line in (run / "programme.jsonl").read_text().splitlines() if line]
    summ = json.loads((ana / "all/summary.json").read_text())

    def F(k, field="value"):
        return facts[k][field] if k in facts else None

    data: dict[str, dict] = {}

    # ---------------------------------------------------------------- run directory
    name_of, rid_of, launch_at, done_at, cancel_why, tasks_of = {}, {}, {}, {}, {}, {}
    for e in ledger:
        if e["action"] == "launch":
            av = e["argv"]
            lo, hi = av[av.index("--seeds") + 1].split("-")
            tasks_of[e["name"]] = int(hi) - int(lo) + 1
        if e["action"] == "launch_intent":
            launch_at[e["name"]] = e["at"]
        if e["action"] == "done":
            rid_of[e["name"]] = e["run_id"]
            name_of[e["run_id"]] = e["name"]
            done_at[e["name"]] = e["at"]
        if e["action"] == "cancel":
            cancel_why[e["name"]] = e["why"]

    def mins(a_, b_):
        from datetime import datetime
        f = lambda s: datetime.fromisoformat(s)
        return (f(b_) - f(a_)).total_seconds() / 60.0

    runs = {r["run"]: r for r in summ["runs"]}
    setups = read_csv(ana / "all/setups.csv")

    def setup_val(rid, quantity, card="all"):
        rows = [r for r in setups if r["run"] == rid and r["quantity"] == quantity]
        pick = [r for r in rows if r["card"] == card] or rows
        if not pick:
            return None
        if card == "all" and not any(r["card"] == "all" for r in rows):
            return sum(float(r["value"]) for r in pick if r["value"] != "")
        return float(pick[0]["value"]) if pick[0]["value"] != "" else None

    mt_all = read_csv(ana / "all/matches_t.csv")
    window = defaultdict(float)
    for r in mt_all:
        window[r["run"]] = max(window[r["run"]], float(r["minute"]))
    sg_all = read_csv(ana / "all/solved_groups_t.csv")
    solved_last = {}
    for r in sg_all:
        solved_last[r["run"]] = r  # file is time-ordered per run
    setup_rows = [r for r in setups if r["quantity"] in ("solved_groups_observed", "solved_groups_expected")]

    cols = ["name", "block", "run_id", "card", "providers", "D", "N", "M", "log2_K", "requested",
            "rented", "searching", "bid", "tasks", "log2_work", "budget_usd", "cap_s", "target", "wall_min", "window_min", "log2_tries", "matches",
            "expected", "ratio", "ci_lo", "ci_hi", "stop_rule", "lab_spent_usd", "status"]
    rows = []
    for blk, entries in plan["blocks"].items():
        for e in entries:
            xtra = [tasks_of.get(e["name"]), rnd(math.log2(e["work"]), 0), e["budget_usd"],
                    e["measure_max_s"], e["measure_target_matches"]]
            rid = rid_of.get(e["name"])
            r = runs.get(rid)
            wall = mins(launch_at[e["name"]], done_at[e["name"]]) if e["name"] in done_at else None
            if r is None:
                rows.append([e["name"], int(blk), rid, e["accelerator"], "+".join(e["providers"]),
                             e["difficulty"], e["groups"], e["group_size"], None, e["machines"], 0, 0,
                             0, *xtra, rnd(wall, 1), None, None, None, None, None, None, None,
                             "cancelled", 0.0,
                             "cancelled: " + cancel_why.get(e["name"], "")])
                continue
            end = r["end_reason"]
            stop = "target matches" if "measure_target_matches reached" in end else (
                "time cap" if "measure_max_s reached" in end else "other")
            gs = r["params"].get("group_size", e["group_size"])
            mr = r["match_ratio"]
            bid = setup_val(rid, "machines_bid")
            rows.append([e["name"], int(blk), rid, e["accelerator"], "+".join(e["providers"]),
                         r["D"]["value"], r["N"]["value"], gs, r["log2_K"]["value"], e["machines"],
                         setup_val(rid, "machines"), setup_val(rid, "machines_searching"), bid,
                         *xtra, rnd(wall, 1), rnd(window.get(rid), 0), rnd(r["log2_tries"]["value"], 2),
                         r["matches_observed"]["value"], rnd(r["matches_expected"]["value"], 1),
                         rnd(mr["value"], 4), rnd(mr.get("ci_lo"), 4), rnd(mr.get("ci_hi"), 4), stop,
                         rnd(r["lab_spent_usd"]["value"], 3), r["status"]])
    data["run_table"] = {
        "note": "One row per plan entry (36 runs), plan order. Sources: scripts/powchain_programme_d64.json "
                "(requested, card, providers, D, N), programme.jsonl (run_id, wall_min = launch intent "
                "to done), analysis/all/summary.json (log2_tries, matches, expected, ratio with Garwood "
                "95% interval, K, status, lab_spent_usd), analysis/all/setups.csv (rented, searching, "
                "bid), analysis/all/matches_t.csv (window_min = last minute with lines). The smoke run is "
                "b2-rtx5080-salad-d52 (counted once, in block 2). M is the group-size spec: a range "
                "means sizes drawn in that range (mean 4,096).",
        "columns": cols, "rows": rows}

    # ---------------------------------------------------------------- fig 1/2: block 5 time series
    b5 = rid_of["b5-rtx5080-d64-full"]
    mt5 = [r for r in mt_all if r["run"] == b5]
    data["b5_matches_t"] = {
        "note": "analysis/block5/matches_t.csv: cumulative matches against minutes since the run started "
                "(loop clock), expected = tries x K / 2^D, band = 2.5%/97.5% Poisson quantiles of the "
                "expected. All 104 minute marks. machines_reporting = machines with a line that minute.",
        "columns": ["minute", "observed", "expected", "band_lo", "band_hi", "machines_reporting"],
        "rows": [[int(float(r["minute"])), int(float(r["cum_matches_observed"])),
                  rnd(r["cum_matches_expected"], 2), rnd(r["band_lo"], 0), rnd(r["band_hi"], 0),
                  int(float(r["machines_reporting"]))] for r in mt5]}
    sg5 = downsample_time([r for r in sg_all if r["run"] == b5], "s_since_run_start")
    data["b5_solved_t"] = {
        "note": "analysis/block5/solved_groups_t.csv (20,106 stat lines) step-held onto 300 evenly spaced "
                "times. observed = distinct groups with a listed hit; expected = sum_g 1-exp(-tries M_g/2^D); "
                "band = expected +/- 1.96 sd with variance sum p_g(1-p_g). Pointwise band, serially "
                "correlated points: not a test.",
        "columns": ["minute", "log2_tries", "observed", "expected", "band_lo", "band_hi"],
        "rows": [[rnd(float(r["s_since_run_start"]) / 60, 2), rnd(r["log2_cum_tries"], 3),
                  int(float(r["cum_solved_observed"])), rnd(r["cum_solved_expected"], 2),
                  rnd(r["band_lo"], 2), rnd(r["band_hi"], 2)] for r in sg5]}

    # block 4 largest run
    b4 = rid_of["b4-rtx5080-mmax"]
    mt4 = [r for r in mt_all if r["run"] == b4]
    data["b4max_matches_t"] = {
        "note": "Block 4 largest rung (b4-rtx5080-mmax, D=52, K=2^22, 113 rented / 101 searching), "
                "analysis/block4/matches_t.csv, same columns as b5_matches_t. All minute marks.",
        "columns": ["minute", "observed", "expected", "band_lo", "band_hi", "machines_reporting"],
        "rows": [[int(float(r["minute"])), int(float(r["cum_matches_observed"])),
                  rnd(r["cum_matches_expected"], 2), rnd(r["band_lo"], 0), rnd(r["band_hi"], 0),
                  int(float(r["machines_reporting"]))] for r in mt4]}
    sg4 = downsample_time([r for r in sg_all if r["run"] == b4], "s_since_run_start")
    data["b4max_solved_t"] = {
        "note": "Block 4 largest rung, analysis/block4/solved_groups_t.csv (4,001 lines) step-held onto up to "
                "300 times. At D=52 every group is solved within the run, so the curve saturates at "
                "N = 1,024 early; it shows the law at the other end of the range.",
        "columns": ["minute", "log2_tries", "observed", "expected", "band_lo", "band_hi"],
        "rows": [[rnd(float(r["s_since_run_start"]) / 60, 2), rnd(r["log2_cum_tries"], 3),
                  int(float(r["cum_solved_observed"])), rnd(r["cum_solved_expected"], 2),
                  rnd(r["band_lo"], 2), rnd(r["band_hi"], 2)] for r in sg4]}

    # ---------------------------------------------------------------- fig 3: forest
    frows = []
    for r in rows:
        if r[23] is None:
            continue
        frows.append([r[0], r[1], r[3], r[4], r[5], r[8], r[21], r[22], r[23], r[24], r[25], "run"])
    for key, label in (("all.D52", "pooled D=52 (26 runs)"), ("all.D64", "pooled D=64 (8 runs)")):
        frows.append([label, None, "all", "all", int(key[-2:]), None, F(key + ".matches_observed"),
                      rnd(F(key + ".matches_expected"), 1), rnd(F(key + ".match_ratio"), 4),
                      rnd(F(key + ".match_ratio", "ci_lo"), 4), rnd(F(key + ".match_ratio", "ci_hi"), 4),
                      "pooled"])
    data["forest_ratio"] = {
        "note": "Observed/expected matches for every run with matches, plus the two pooled rows. Interval = "
                "exact (Garwood) Poisson 95% interval of the observed count over the expected count. "
                "Source: run_table, facts all.D52.*, all.D64.*. Runs with 0-2 matches (D=64 block 2) have "
                "very wide intervals.",
        "columns": ["name", "block", "card", "providers", "D", "log2_K", "matches", "expected", "ratio",
                    "ci_lo", "ci_hi", "kind"],
        "rows": frows}

    # ---------------------------------------------------------------- fig 4: rate vs K
    kr = []
    for card in ("5080", "3090", "5090"):
        for lk in (18, 20, 22, 24, 26):
            k = f"k.{card}.K{lk}.N1024.rate"
            if k in facts:
                kr.append([f"RTX {card}", "salad", lk, "block 3, 3 machines", rnd(F(k), 3),
                           rnd(F(k, "ci_lo"), 3), rnd(F(k, "ci_hi"), 3), 3,
                           rnd(F(f"k.{card}.K{lk}.N1024.usd_per_2p40_in_task"), 4),
                           rnd(F(f"k.{card}.K{lk}.N1024.matches_per_usd_in_task_D52"), 0)])
    for k, prov, lk, lab in (("k.5080.salad.K22.fleet44.rate", "salad", 22, "block 4 m64 rung, 44 searching"),
                             ("k.5080.salad.K26.fleet51.rate", "salad", 26, "block 5, 51 searching"),
                             ("k.5080.vast.K22.fleet20.rate", "vast", 22, "block 4 m64 rung, 20 searching"),
                             ("k.5080.vast.K26.fleet84.rate", "vast", 26, "block 5, 84 searching")):
        kr.append(["RTX 5080", prov, lk, lab, rnd(F(k), 3), rnd(F(k, "ci_lo"), 3), rnd(F(k, "ci_hi"), 3),
                   int(F(k, "n")), None, None])
    data["rate_vs_k"] = {
        "note": "Median sustained log2 tries/s per machine against log2 K = N x M, with 95% bootstrap "
                "interval over machines. Block 3 rows: 3 Salad machines each, N=1,024 (D=52). Large-fleet "
                "rows: block 4 (K=2^22, D=52) and block 5 (K=2^26, D=64) for RTX 5080. Last two columns "
                "(block 3 only): in-task $ per 2^40 tries (Salad price assumed) and expected matches per $ "
                "at D=52. Source: facts k.*",
        "columns": ["card", "provider", "log2_K", "setup", "log2_rate", "ci_lo", "ci_hi", "n_machines",
                    "usd_per_2p40_in_task", "matches_per_usd_D52"],
        "rows": kr}
    sp = []
    for lab, key in (("N=2^14, M=2^8", "split.N16384_M256"), ("N=2^10, M=2^12", "split.N1024_M4096"),
                     ("N=2^6, M=2^16", "split.N64_M65536")):
        sp.append([lab, rnd(F(key + ".rate"), 3), rnd(F(key + ".rate", "ci_lo"), 3),
                   rnd(F(key + ".rate", "ci_hi"), 3), rnd(F(key + ".over_ref"), 3)])
    data["split_k22"] = {
        "note": "RTX 5080, Salad, K = 2^22 fixed, three (N, M) splits, 3 machines each (block 3). Rate vs the "
                "N=2^10, M=2^12 run. Source: facts split.*",
        "columns": ["split", "log2_rate", "ci_lo", "ci_hi", "over_reference"], "rows": sp}

    # ---------------------------------------------------------------- fig 5: cost per card x provider
    cp = []
    for card in ("3090", "4090", "5080", "5090"):
        for prov in ("salad", "vast"):
            for d in ("D52", "D64", "mean"):
                k = f"hw.{card}.{prov}.{d}.usd_per_2p40_in_task"
                if k not in facts:
                    continue
                base = f"hw.{card}.{prov}.{d}"
                cp.append([f"RTX {card}", prov, d, rnd(F(base + ".rate"), 3),
                           rnd(F(f"hw.{card}.{prov}.{'D64' if d == 'mean' else d}.dph"), 3) if d != "mean" else None,
                           rnd(F(k), 4), rnd(F(k, "ci_lo"), 4), rnd(F(k, "ci_hi"), 4),
                           rnd(F(base + ".usd_per_2p40_all_rented_tail"), 4),
                           rnd(F(base + ".usd_per_2p40_all_rented_tail", "ci_lo"), 4),
                           rnd(F(base + ".usd_per_2p40_all_rented_tail", "ci_hi"), 4),
                           F(k, "kind")])
    for prov in ("salad", "vast"):
        base = f"b5.{prov}"
        cp.append(["RTX 5080", prov, "block 5 (D64, 51/84 machines)", rnd(F(base + ".rate"), 3),
                   rnd(F(base + ".dph"), 3), rnd(F(base + ".usd_per_2p40_in_task"), 4),
                   rnd(F(base + ".usd_per_2p40_in_task", "ci_lo"), 4),
                   rnd(F(base + ".usd_per_2p40_in_task", "ci_hi"), 4),
                   rnd(F(base + ".usd_per_2p40_all_rented_tail_k1"), 4),
                   rnd(F(base + ".usd_per_2p40_all_rented_tail_k1", "ci_lo"), 4),
                   rnd(F(base + ".usd_per_2p40_all_rented_tail_k1", "ci_hi"), 4),
                   F(base + ".usd_per_2p40_in_task", "kind")])
    data["cost_card_provider"] = {
        "note": "In-task $ per 2^40 tries (billed $/h over sustained tries/s, median over machines, 95% "
                "bootstrap over 3 machines per run) and all-rented + one tail. Rows: block-2 D=52 and D=64 "
                "runs, their mean (lo/hi there are the two runs' values, not a CI), and block 5 per provider. "
                "RTX 4090 Salad had no supply (both runs cancelled, $0). Salad $/h is an assumed list "
                "price (0.09/0.15/0.25); tails assumed (Salad 1,860 s, Vast 600 s). Source: facts hw.*, b5.*",
        "columns": ["card", "provider", "run", "log2_rate", "usd_per_h", "in_task", "in_task_lo",
                    "in_task_hi", "rented_plus_tail", "tail_lo", "tail_hi", "kind"],
        "rows": cp}

    # ---------------------------------------------------------------- fig 6: per-machine rates
    mach = read_csv(ana / "all/machines.csv")
    mrows = []
    for m in mach:
        if m["log2_tries_per_s_sustained"] == "":
            continue
        nm = name_of.get(m["run"])
        blk = None
        for b, es in plan["blocks"].items():
            if any(e["name"] == nm for e in es):
                blk = int(b)
        r = runs.get(m["run"])
        mrows.append([m["card"].replace("RTX ", ""), m["vendor"], blk,
                      rnd(r["log2_K"]["value"], 0) if r else None, r["D"]["value"] if r else None,
                      rnd(m["log2_tries_per_s_sustained"], 3), 1 if m["interruptible"] == "True" else 0])
    data["machine_rates"] = {
        "note": "One row per machine with a sustained rate (all 34 runs with machines): card, provider, "
                "block, log2 K, D, sustained log2 tries/s (median of the machine's own lines after the "
                "first two of each attempt), bid flag. Source: analysis/all/machines.csv. Machines inside one "
                "run share hosts and hours, so they are not independent draws.",
        "columns": ["card", "provider", "block", "log2_K", "D", "log2_rate", "bid"], "rows": mrows}

    # ---------------------------------------------------------------- fig 7-9: scaling
    srows, trows, lrows = [], [], []
    for n in (1, 4, 16, 62, 94, 115):
        p = f"scale.n{n}"
        srows.append([n, rnd(F(p + ".log2_aggregate"), 3), rnd(F(p + ".log2_per_machine"), 3),
                      rnd(F(p + ".efficiency"), 3), F(p + ".efficiency", "kind"), int(F(p + ".machines_alive", "n")),
                      rnd(2 ** (F(p + ".log2_aggregate") - F("scale.n1.log2_aggregate")), 2)])
        trows.append([n, rnd(F(p + ".tick_s_p50_scheduled"), 2), rnd(F(p + ".tick_s_p95_scheduled"), 2),
                      int(F(p + ".tick_s_p50_scheduled", "n"))])
        lrows.append([n, rnd(F(p + ".up_s_p50"), 2), rnd(F(p + ".up_s_p95"), 2), rnd(F(p + ".down_s_p50"), 2),
                      rnd(F(p + ".down_s_p95"), 2), rnd(F(p + ".pass_s_p50"), 3), int(F(p + ".up_s_p50", "n"))])
    data["scaling"] = {
        "note": "Aggregate tries/s against machines alive (median over steady minutes). Rungs: block 4 m1, m4, "
                "m16, m64, mmax (alive medians 1, 4, 16, 62, 94) and block 5 (115). log2_aggregate and "
                "log2_per_machine in 2^x tries/s; efficiency = aggregate / (n x one-machine reference) with "
                "kind (estimated where no one-machine reference of the same setup exists); last column = "
                "aggregate relative to the 1-machine aggregate (ideal = n). Log-log slope "
                f"{rnd(F('scale.loglog_slope'),3)} (95% {rnd(F('scale.loglog_slope','ci_lo'),3)} to "
                f"{rnd(F('scale.loglog_slope','ci_hi'),3)}, n=6, 1 = linear). Source: facts scale.*",
        "columns": ["machines_alive", "log2_aggregate", "log2_per_machine", "efficiency", "efficiency_kind",
                    "steady_minutes", "aggregate_over_single"],
        "rows": srows,
        "fit": {"loglog_slope": rnd(F("scale.loglog_slope"), 4),
                "ci_lo": rnd(F("scale.loglog_slope", "ci_lo"), 4), "ci_hi": rnd(F("scale.loglog_slope", "ci_hi"), 4)}}
    data["tick_vs_machines"] = {
        "note": "Laptop loop scheduled tick (median and 95th percentile of the loop's own [tick] lines, "
                "kind=scheduled) against machines alive. Fit: p50 = intercept + slope x machines (OLS, n=6 "
                "rungs). Projections at 135 and 300 machines are straight-line extrapolations, untested. "
                "Source: facts scale.*.tick_s_*, scale.tick_p50_*",
        "columns": ["machines_alive", "tick_p50_s", "tick_p95_s", "n_ticks"], "rows": trows,
        "fit": {"slope_s_per_machine": rnd(F("scale.tick_p50_slope"), 4),
                "slope_ci_lo": rnd(F("scale.tick_p50_slope", "ci_lo"), 4),
                "slope_ci_hi": rnd(F("scale.tick_p50_slope", "ci_hi"), 4),
                "intercept_s": rnd(F("scale.tick_p50_intercept"), 3), "r2": rnd(F("scale.tick_p50_r2"), 4),
                "p50_at_135_projection": rnd(F("scale.tick_p50_at135"), 1),
                "p50_at_300_projection": rnd(F("scale.tick_p50_at300"), 1)}}
    data["latency_vs_machines"] = {
        "note": "Live latency against machines alive: up = referee receives a line minus the worker's read "
                "of it (each message once); down = publish-to-worker time of the referee's public value; "
                "pass = the lab's median live pass duration. Seconds. Source: facts scale.*.up_s_*, "
                "down_s_*, pass_s_p50",
        "columns": ["machines_alive", "up_p50", "up_p95", "down_p50", "down_p95", "pass_p50", "n_up"],
        "rows": lrows}

    # ---------------------------------------------------------------- fig 10: cost by block
    blocks = [("smoke", "cost.smoke.ledger_delta"), ("block 3", "cost.block3.ledger_delta"),
              ("block 2", "cost.block2.ledger_delta"), ("block 4", "cost.block4.ledger_delta"),
              ("block 5", "cost.block5.ledger_delta")]
    # machine-level split by block and provider from machines.csv (rented + tail), for cross-check
    split = defaultdict(lambda: [0.0, 0.0])
    for m in mach:
        nm = name_of.get(m["run"])
        blk = "smoke" if nm == "b2-rtx5080-salad-d52" else None
        if blk is None:
            for b, es in plan["blocks"].items():
                if any(e["name"] == nm for e in es):
                    blk = f"block {b}"
        if m["rented_usd"] != "":
            split[(blk, m["vendor"])][0] += float(m["rented_usd"])
        if m["tail_usd"] != "":
            split[(blk, m["vendor"])][1] += float(m["tail_usd"])
    crow = []
    for lab, key in blocks:
        s_sal, s_vast = split[(lab, "salad")], split[(lab, "vast")]
        crow.append([lab, rnd(F(key), 3), rnd(F(key.replace("ledger_delta", "manifest_sum")), 3),
                     rnd(s_sal[0], 3), rnd(s_sal[1], 3), rnd(s_vast[0], 3), rnd(s_vast[1], 3)])
    data["cost_by_block"] = {
        "note": "Accounted spend by programme invocation (ledger deltas; order smoke, block 3, block 2, block 4, "
                "block 5), the same from run manifests, and rented time + assumed tail split by provider "
                "from analysis/all/machines.csv (machine-level, rented_usd and tail_usd; Salad at the assumed "
                "list price). Machine-level sums can differ from the manifest's accounted figure (the lab "
                "adds its own tail and uses billed prices); the ledger/manifest column is the one reported "
                "as the total. Total " f"{rnd(F('cost.total_ledger'),2)} of cap {F('cost.cap')}. "
                "Source: facts cost.*, analysis/all/machines.csv",
        "columns": ["block", "ledger_usd", "manifest_sum_usd", "salad_rented_usd", "salad_tail_usd",
                    "vast_rented_usd", "vast_tail_usd"],
        "rows": crow,
        "totals": {"ledger_total": rnd(F("cost.total_ledger"), 3), "cap": F("cost.cap"),
                   "share_of_cap": rnd(F("cost.share_of_cap"), 4),
                   "b5_salad": rnd(F("cost.block5.salad"), 3), "b5_vast": rnd(F("cost.block5.vast"), 3),
                   "b5_rented_no_tail": rnd(F("cost.block5.rented_no_tail"), 3),
                   "b5_tail": rnd(F("cost.block5.tail"), 3), "b5_budget": F("cost.block5_budget")}}

    # ---------------------------------------------------------------- block 5 providers
    prow = []
    for lab in ("salad", "vast", "all"):
        p = f"b5.{lab}"
        prow.append([lab, F(p + ".machines_rented"), F(p + ".machines_searching"), F(p + ".machines_bid"),
                     rnd(F(p + ".rate"), 3), rnd(F(p + ".rate", "ci_lo"), 3), rnd(F(p + ".rate", "ci_hi"), 3),
                     rnd(F(p + ".usd_per_2p40_in_task"), 4), rnd(F(p + ".usd_per_2p40_all_rented"), 4),
                     rnd(F(p + ".usd_per_2p40_all_rented_tail_k1"), 4),
                     rnd(F(p + ".usd_per_2p40_all_rented_tail_k1", "ci_lo"), 4),
                     rnd(F(p + ".usd_per_2p40_all_rented_tail_k1", "ci_hi"), 4),
                     rnd(F(p + ".launch_yield"), 3), rnd(F(p + ".life_min_median"), 1),
                     rnd(F(p + ".match_ratio"), 4)])
    data["b5_providers"] = {
        "note": "Block 5 (RTX 5080, D=64, K=2^26) per provider and pooled: machines rented / searching / bid, "
                "median sustained log2 rate, $ per 2^40 tries on four bases (in-task, all rented no tail, "
                "+ one tail with its 95% interval), launch yield (machines that returned a counted line / "
                "rented), median machine life in minutes, observed/expected matches. Salad price and all "
                "tails assumed. Source: facts b5.salad.*, b5.vast.*, b5.all.*",
        "columns": ["provider", "rented", "searching", "bid", "log2_rate", "rate_lo", "rate_hi", "in_task",
                    "all_rented", "all_rented_tail", "tail_lo", "tail_hi", "launch_yield", "life_min_median",
                    "match_ratio"], "rows": prow}

    # ---------------------------------------------------------------- projection curves
    def solved_frac(log2_tries, log2_M, N=1024, D=64):
        lam = 2.0 ** (log2_tries + log2_M - D)
        return -math.expm1(-lam)

    pc = []
    for lt in [x / 4 for x in range(4 * 44, 4 * 58 + 1)]:
        pc.append([lt] + [rnd(solved_frac(lt, lm) , 5) for lm in (12, 16)])
    data["projection_curves"] = {
        "note": "Expected fraction of the N = 1,024 equal groups solved at D=64 against log2 tries, for M = 2^12 "
                "(K = 2^22) and M = 2^16 (K = 2^26): 1 - exp(-t M / 2^D). Closed form (projection, equal "
                "group sizes). Markers: block 5 stopped at log2 tries = "
                f"{rnd(F('b5.log2_tries'),2)}; all-solved expectation (2^D/M) H_N at "
                f"{rnd(F('proj.M2p12.tries_all_solved'),2)} (M=2^12) and {rnd(F('proj.M2p16.tries_all_solved'),2)} "
                "(M=2^16). Source: facts proj.*, b5.log2_tries",
        "columns": ["log2_tries", "frac_solved_M2p12", "frac_solved_M2p16"], "rows": pc,
        "markers": {"b5_stop_log2_tries": rnd(F("b5.log2_tries"), 3),
                    "all_solved_M2p12": rnd(F("proj.M2p12.tries_all_solved"), 3),
                    "all_solved_M2p16": rnd(F("proj.M2p16.tries_all_solved"), 3),
                    "all_solved_M2p12_lo": rnd(F("proj.M2p12.tries_all_solved", "ci_lo"), 3),
                    "all_solved_M2p12_hi": rnd(F("proj.M2p12.tries_all_solved", "ci_hi"), 3),
                    "all_solved_M2p16_lo": rnd(F("proj.M2p16.tries_all_solved", "ci_lo"), 3),
                    "all_solved_M2p16_hi": rnd(F("proj.M2p16.tries_all_solved", "ci_hi"), 3)}}
    prj = []
    for lab, p in (("M = 2^12 (K = 2^22)", "proj.M2p12"), ("M = 2^16 (K = 2^26)", "proj.M2p16")):
        prj.append([lab, rnd(F(p + ".tries_all_solved"), 2), rnd(F(p + ".tries_90pct_solved"), 2),
                    rnd(F(p + ".tries_99pct_solved"), 2), rnd(F(p + ".card_hours"), 0),
                    rnd(F(p + ".card_hours", "ci_lo"), 0), rnd(F(p + ".card_hours", "ci_hi"), 0),
                    rnd(F(p + ".wall_hours_135"), 1), rnd(F(p + ".usd_in_task"), 0),
                    rnd(F(p + ".usd_in_task", "ci_lo"), 0), rnd(F(p + ".usd_in_task", "ci_hi"), 0),
                    rnd(F(p + ".usd_rented_tail"), 0), rnd(F(p + ".usd_rented_tail", "ci_lo"), 0),
                    rnd(F(p + ".usd_rented_tail", "ci_hi"), 0)])
    data["projection_table"] = {
        "note": "Projection to solve every group at D=64, N=1,024, per-card rate and prices from block 5 "
                "(135 searching cards). Intervals are the 2.5%/97.5% spread of the random completion time, "
                "price held at its point value. Projection; Salad price and tails assumed. Source: facts proj.*",
        "columns": ["setup", "log2_tries_all", "log2_tries_90pct", "log2_tries_99pct", "card_hours",
                    "card_hours_lo", "card_hours_hi", "wall_h_135", "usd_in_task", "usd_in_task_lo",
                    "usd_in_task_hi", "usd_rented_tail", "usd_rented_tail_lo", "usd_rented_tail_hi"],
        "rows": prj}

    out = json.dumps(data, separators=(",", ":"))
    a.out.write_text(out)
    print(f"wrote {a.out} ({len(out) / 1024:.0f} KB), keys: {', '.join(data)}")


if __name__ == "__main__":
    main()
