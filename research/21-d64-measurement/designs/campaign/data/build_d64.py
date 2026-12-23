#!/usr/bin/env python3
"""Convert the D=64 programme's data into the campaign's SPEC formats.

Reads (read-only):
  research/21-d64-measurement/designs/kit/report-data.json   figure datasets
  research/21-d64-measurement/facts.json                     520 audited facts
  .worktrees/d64-run/programme.jsonl                         orchestrator ledger (times)
  .worktrees/d64-run/programme/analysis/all/matches_t.csv    machines reporting per minute

Writes (next to this script):
  d64.json          datasets, ids prefixed d64_
  d64-figures.json  the 16 figure specs of content-full.md section 11
  d64-facts.json    facts in SPEC shape, ids prefixed d64.
  d64-runs.json     the 36 runs in SPEC's runs format

Only form changes: no value is recomputed except where a column is a
re-labelling (combined label strings) or a wide-to-long reshape of an
existing dataset. Run: python3 data/build_d64.py
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
D64 = HERE.parent.parent.parent  # research/21-d64-measurement
KIT = D64 / "designs" / "kit"
WT = Path("/home/user/.superset/projects/laboratory/.worktrees")
RUN_WT = WT / "d64-run"

REPORT_DATA = KIT / "report-data.json"
FACTS = D64 / "facts.json"
PROGRAMME = RUN_WT / "programme.jsonl"
MATCHES_T = RUN_WT / "programme" / "analysis" / "all" / "matches_t.csv"

SRC_RD = "research/21-d64-measurement/designs/kit/report-data.json"
PROVIDER = {"salad": "Salad", "vast": "Vast", "salad+vast": "Salad+Vast", "all": "all"}
KIND = {"projection": "projected"}


def ds(note, columns, rows, **extra):
    d = {"note": note, "columns": list(columns), "rows": [list(r) for r in rows]}
    d.update(extra)
    return d


def col(d, name):
    return d["columns"].index(name)


def build_datasets(rd):
    out = {}
    # 1. copied datasets (prefix d64_), extra keys kept under "meta"
    for key, d in rd.items():
        extra = {k: v for k, v in d.items() if k not in ("note", "columns", "rows")}
        note = d["note"] + f" Converted from {SRC_RD} key {key}."
        out["d64_" + key] = ds(note, d["columns"], d["rows"], **({"meta": extra} if extra else {}))

    # 2. forest_ratio: add a display group column (block n / pooled)
    f = out["d64_forest_ratio"]
    ib, ik = col(f, "block"), col(f, "kind")
    f["columns"].append("group")
    for r in f["rows"]:
        r.append("pooled" if r[ik] == "pooled" else f"block {r[ib]}")
    f["note"] += " Column group added: 'block n' or 'pooled' (display grouping only)."

    # 3. rate_vs_k: series label (card for block 3; card + provider for the large fleets)
    f = out["d64_rate_vs_k"]
    ic, ip, isu = col(f, "card"), col(f, "provider"), col(f, "setup")
    f["columns"].append("series")
    for r in f["rows"]:
        if r[isu].startswith("block 3"):
            r.append(f"{r[ic]}, block 3")
        else:
            r.append(f"{r[ic]} {PROVIDER[r[ip]]}, large fleets")
    f["note"] += (" Column series added: card for the block-3 rows, card and provider for the"
                  " large-fleet rows (block 4 at 2^22, block 5 at 2^26; different D and hours).")

    # 4. cost_card_provider: row label and provider name
    f = out["d64_cost_card_provider"]
    ic, ip, ir = col(f, "card"), col(f, "provider"), col(f, "run")
    f["columns"] += ["row_label", "provider_name"]
    for r in f["rows"]:
        run = r[ir]
        short = {"D52": "D=52 run", "D64": "D=64 run", "mean": "mean of the two runs"}.get(run)
        if short is None:
            short = "block 5"
        r += [f"{PROVIDER[r[ip]]}, {short}", PROVIDER[r[ip]]]
    f["note"] += " Columns row_label and provider_name added (labels only)."

    # 5. machine_rates: card x provider label
    f = out["d64_machine_rates"]
    ic, ip = col(f, "card"), col(f, "provider")
    f["columns"] += ["card_provider", "provider_name"]
    for r in f["rows"]:
        r += [f"RTX {r[ic]} {PROVIDER[r[ip]]}", PROVIDER[r[ip]]]
    f["note"] += " Columns card_provider and provider_name added (labels only)."

    # 6. b5_providers in long form: one row per provider x cost basis
    f = out["d64_b5_providers"]
    c = {n: col(f, n) for n in f["columns"]}
    rows = []
    for r in f["rows"]:
        p = PROVIDER[r[c["provider"]]]
        rows.append([p, "in-task", r[c["in_task"]], None, None])
        rows.append([p, "all rented", r[c["all_rented"]], None, None])
        rows.append([p, "all rented + one tail", r[c["all_rented_tail"]],
                     r[c["tail_lo"]], r[c["tail_hi"]]])
    out["d64_b5_provider_cost"] = ds(
        "Block 5 $ per 2^40 tries per provider on three bases, long form of d64_b5_providers"
        " (in_task, all_rented, all_rented_tail with its 95% interval tail_lo/tail_hi). Salad"
        " price and all tails assumed. Source: facts b5.salad.*, b5.vast.*, b5.all.*",
        ["provider", "basis", "usd_per_2p40", "lo", "hi"], rows)

    # 7. projection_table in long form for the cost figure
    f = out["d64_projection_table"]
    c = {n: col(f, n) for n in f["columns"]}
    rows = []
    for r in f["rows"]:
        rows.append([r[c["setup"]], "in-task", r[c["usd_in_task"]],
                     r[c["usd_in_task_lo"]], r[c["usd_in_task_hi"]]])
        rows.append([r[c["setup"]], "all rented + one tail", r[c["usd_rented_tail"]],
                     r[c["usd_rented_tail_lo"]], r[c["usd_rented_tail_hi"]]])
    out["d64_projection_cost"] = ds(
        "Projected cost to solve every group at D=64, N = 1,024, long form of"
        " d64_projection_table: in-task and all rented + one tail, with the 2.5%/97.5% spread of"
        " the random completion time (price at its point value). Projection; Salad price and"
        " tails assumed. Source: facts proj.*",
        ["setup", "basis", "usd", "lo", "hi"], rows)
    return out


def fig(id_, type_, dataset, title, headline, caption, source, x, y, roles, **kw):
    d = {"id": id_, "type": type_, "dataset": dataset, "title": title, "headline": headline,
         "caption": caption, "source": source, "x": x, "y": y, "roles": roles,
         "filter": kw.pop("filter", None), "reference": kw.pop("reference", None),
         "annotations": kw.pop("annotations", [])}
    d.update(kw)
    return d


def build_figures():
    A = "d64-run/programme/analysis/"
    prov = {"salad": "Salad", "vast": "Vast", "salad+vast": "Salad+Vast", "all": "all"}
    F = []
    F.append(fig(
        "D64-F1", "timeseries_band", "d64_b5_matches_t",
        "Cumulative matches against time, block 5 (D=64)",
        "Block 5 found 1,537 matches against 1,505 expected, inside the 95% band at every minute.",
        "Observed cumulative matches (step line), expected matches (tries × K / 2^D) and the"
        " 95% Poisson band (2.5% and 97.5% quantiles of the expected count) at each of the 104"
        " minute marks since the run started (laptop receive times). The lower panel shows the machines"
        " with a stat line in each minute.",
        f"Data: `{A}block5/matches_t.csv`",
        {"col": "minute", "label": "Minutes since run start", "scale": "linear"},
        {"label": "Cumulative matches", "scale": "linear"},
        {"observed": "observed", "expected": "expected", "lo": "band_lo", "hi": "band_hi",
         "aux": "machines_reporting"},
        aux_axis={"label": "Machines reporting"}, link="d64-b5", band_label="95% band",
        observed_style="step"))
    F.append(fig(
        "D64-F2", "timeseries_band", "d64_b5_solved_t",
        "Solved groups against time, block 5 (D=64)",
        "809 of 1,024 groups were solved against 789 expected; the observed curve ran above"
        " expectation and left its pointwise band, upwards, at 5.6% of the stat lines.",
        "Groups with at least one listed match (observed), the expected count"
        " $\\sum_g \\bigl(1 - e^{-T M_g / 2^D}\\bigr)$ and its pointwise 95% band (expected ± 1.96 sd),"
        " the 20,106 stat lines"
        " step-held onto 300 evenly spaced times. Pointwise band, serially correlated points:"
        " a description, not a test.",
        f"Data: `{A}block5/solved_groups_t.csv`",
        {"col": "minute", "label": "Minutes since run start", "scale": "linear"},
        {"label": "Groups solved (of 1,024)", "scale": "linear"},
        {"observed": "observed", "expected": "expected", "lo": "band_lo", "hi": "band_hi"},
        link="d64-b5", band_label="95% pointwise band"))
    F.append(fig(
        "D64-F3", "timeseries_band", "d64_b4max_matches_t",
        "Cumulative matches against time, block 4 largest rung (D=52)",
        "At D=52 with 101 searching machines the matches curve follows the law over 29 minutes.",
        "Block 4 largest rung (b4-rtx5080-mmax, D=52, K = 2^22, 113 rented, 101 searching):"
        " observed cumulative matches, expected and the 95% Poisson band at each minute mark."
        " The lower panel shows the machines with a stat line in each minute (the ramp).",
        f"Data: `{A}block4/matches_t.csv`",
        {"col": "minute", "label": "Minutes since run start", "scale": "linear"},
        {"label": "Cumulative matches", "scale": "linear"},
        {"observed": "observed", "expected": "expected", "lo": "band_lo", "hi": "band_hi",
         "aux": "machines_reporting"},
        aux_axis={"label": "Machines reporting"}, link="d64-b4max", band_label="95% band"))
    F.append(fig(
        "D64-F4", "timeseries_band", "d64_b4max_solved_t",
        "Solved groups against time, block 4 largest rung (D=52)",
        "At D=52 the largest fleet solved every group early, inside the band.",
        "Block 4 largest rung: groups solved, expected and the pointwise 95% band, 4,001 stat"
        " lines step-held onto up to 300 times. At D=52 every group is solved within the run, so"
        " the curve saturates at N = 1,024 early; it shows the law at the other end of the range.",
        f"Data: `{A}block4/solved_groups_t.csv`",
        {"col": "minute", "label": "Minutes since run start", "scale": "linear"},
        {"label": "Groups solved (of 1,024)", "scale": "linear"},
        {"observed": "observed", "expected": "expected", "lo": "band_lo", "hi": "band_hi"},
        link="d64-b4max", band_label="95% pointwise band"))
    F.append(fig(
        "D64-F5", "interval_dots", "d64_forest_ratio",
        "Observed/expected matches for every run, with the pooled D=52 and D=64 ratios",
        "Every run's observed/expected matches has an interval that contains 1; pooled D=52 is"
        " within 0.6% and D=64 within 7%.",
        "Observed/expected matches with the exact (Garwood) Poisson 95% interval, one row per run"
        " with matches, grouped by block, and the two pooled rows. The axis is cut short: the"
        " D=64 runs of block 2 had 0 to 2 matches and intervals up to 18.665, drawn to the edge"
        " (their values are in the data table). Vertical line: ratio 1.",
        "Data: `analysis/all/summary.json` via the run table",
        {"label": "Observed / expected matches", "scale": "linear", "min": 0.7, "max": 1.4},
        {"label": "Run"},
        {"label": "name", "value": "ratio", "lo": "ci_lo", "hi": "ci_hi", "group": "group"},
        reference={"kind": "value", "value": 1}))
    F.append(fig(
        "D64-F6", "lines", "d64_rate_vs_k",
        "Sustained rate per machine against table size K",
        "Rate is flat in K for the RTX 5080 and 5090 and drops for the RTX 3090 at 2^26.",
        "Median sustained tries/s per machine with the 95% bootstrap interval over machines."
        " Block 3: three Salad machines per point, N = 1,024, D=52. Large fleets (RTX 5080):"
        " block 4 at K = 2^22 (D=52) and block 5 at K = 2^26 (D=64), confounded by hosts, hour"
        " and D.",
        "Data: facts `k.*` (`analysis/block3`, `block4`, `block5` `setups.csv`)",
        {"col": "log2_K", "label": "Table size K (keys)", "scale": "pow2"},
        {"label": "Tries/s per machine", "scale": "pow2"},
        {"x": "log2_K", "y": "log2_rate", "series": "series", "lo": "ci_lo", "hi": "ci_hi"},
        unconnected=["RTX 5080 Salad, large fleets", "RTX 5080 Vast, large fleets"]))
    F.append(fig(
        "D64-F7", "interval_dots", "d64_split_k22",
        "Rate of three splits of K = 2^22 into N groups of M keys, RTX 5080",
        "At fixed K = 2^22, the split of K into N and M changes the 5080 rate by at most 14%.",
        "Median sustained tries/s per machine with the 95% bootstrap interval, three Salad"
        " machines per split (block 3, D=52).",
        "Data: facts `split.*` (`analysis/block3/setups.csv`)",
        {"label": "Tries/s per machine", "scale": "pow2"},
        {"label": "Split"},
        {"label": "split", "value": "log2_rate", "lo": "ci_lo", "hi": "ci_hi"}))
    F.append(fig(
        "D64-F8", "interval_dots", "d64_cost_card_provider",
        "In-task cost per 2^40 tries by card and provider",
        "Per 2^40 tries in-task, Salad cost between half and two thirds of Vast for every card"
        " both carry.",
        "In-task $ per 2^40 tries (billed $/h over sustained tries/s, median over machines) for"
        " each block-2 run with its 95% bootstrap over three machines, the mean of the D=52 and"
        " D=64 runs with the two runs' values as its range (not an interval), and block 5 per"
        " provider for the RTX 5080. RTX 4090 on Salad had no supply. Salad $/h is an assumed"
        " list price.",
        "Data: facts `hw.*`, `b5.*` (`analysis/block2`, `block5` `setups.csv`)",
        {"label": "In-task $ per 2^40 tries", "scale": "linear", "min": 0},
        {"label": "Card, provider and run"},
        {"label": "row_label", "value": "in_task", "lo": "in_task_lo", "hi": "in_task_hi",
         "group": "card", "series": "provider_name"}))
    F.append(fig(
        "D64-F9", "strip", "d64_machine_rates",
        "Sustained rate of every machine, by card and provider",
        "Machines of one card and provider spread by about 9% (one sd); the RTX 5080, the one card"
        " with many machines on both providers, ran at nearly the same rate on each.",
        "One dot per machine with a sustained rate (403 machines in 34 runs): the median of the"
        " machine's own stat lines after the first two of each attempt. Machines inside one run"
        " share hosts and hours, so they are not independent draws.",
        f"Data: `{A}all/machines.csv`",
        {"label": "Card and provider"},
        {"label": "Tries/s per machine", "scale": "pow2"},
        {"category": "card_provider", "value": "log2_rate", "series": "provider_name"}))
    F.append(fig(
        "D64-F10", "lines", "d64_scaling",
        "Aggregate rate against machines alive",
        "Aggregate tries/s grows almost linearly with machine count (log-log slope 0.98).",
        "Aggregate tries/s (median over steady minutes) against machines alive, block 4's five"
        " rungs and block 5, labelled with the efficiency against one machine. Line: perfect"
        " scaling through the one-machine point. Log-log slope 0.979 (95% 0.948 to 1.01, n = 6,"
        " 1 = linear).",
        "Data: facts `scale.*` (`analysis/block4`, `block5` `scaling.csv`)",
        {"col": "machines_alive", "label": "Machines alive", "scale": "log2", "ticks": "plain"},
        {"label": "Aggregate tries/s", "scale": "pow2"},
        {"x": "machines_alive", "y": "log2_aggregate", "point_label": "efficiency"},
        reference={"kind": "slope", "slope": 1, "through": [1, 29.453],
                   "label": "perfect scaling"}))
    F.append(fig(
        "D64-F11", "lines", "d64_tick_vs_machines",
        "Laptop loop scheduled tick against machines alive",
        "The laptop loop's tick grows 0.57 s per machine and reaches 73 s at 115 machines.",
        "Median and 95th percentile of the loop's scheduled ticks at each rung; line: the"
        " straight-line fit of the median, 7.2 s + 0.567 s per machine (OLS, n = 6 rungs),"
        " extended to the straight-line projection at 135 machines (untested).",
        "Data: facts `scale.*.tick_s_*` (`fleet_loop.log` `[tick]` lines)",
        {"col": "machines_alive", "label": "Machines alive", "scale": "linear", "max": 140},
        {"label": "Scheduled tick (s)", "scale": "linear", "min": 0},
        {"x": "machines_alive", "y": ["tick_p50_s", "tick_p95_s"]},
        series_labels={"tick_p50_s": "median", "tick_p95_s": "95th percentile"},
        reference={"kind": "slope", "slope": 0.5673, "through": [0, 7.179], "label": "fit"},
        annotations=[{"x": 135, "y": 83.8, "text": "projection at 135: 84 s", "anchor": "end",
                      "dy": -10}]))
    F.append(fig(
        "D64-F12", "lines", "d64_latency_vs_machines",
        "Live latency against machines alive",
        "Down latency stays near 2 to 3 s while up latency grows from 1.9 to 5.0 s over 115"
        " machines.",
        "Up = the referee's call time minus the worker's read of the line (each message once);"
        " down = publish-to-worker time of the referee's public value; pass = the lab's median"
        " live pass. Seconds, at each rung.",
        "Data: facts `scale.*.up_s_*`, `down_s_*`, `pass_s_p50`",
        {"col": "machines_alive", "label": "Machines alive", "scale": "linear"},
        {"label": "Latency (s)", "scale": "linear", "min": 0},
        {"x": "machines_alive", "y": ["up_p50", "up_p95", "down_p50", "down_p95", "pass_p50"]},
        series_labels={"up_p50": "up, median", "up_p95": "up, 95th percentile",
                       "down_p50": "down, median", "down_p95": "down, 95th percentile",
                       "pass_p50": "lab pass, median"}))
    F.append(fig(
        "D64-F13", "bars", "d64_cost_by_block",
        "Spend by invocation, split by provider into rented time and assumed tail",
        "Block 5 is 57% of the $100.58 spent; blocks 2 to 4 are 43%.",
        "Ledger spend by programme invocation in run order (smoke, block 3, block 2, block 4,"
        " block 5), split at the machine level into rented time and assumed billing tail per"
        " provider (Salad at its assumed list price). The machine-level split reproduces each"
        " block's ledger figure to the cent.",
        f"Data: `{A}all/machines.csv`; ledger `d64-run/programme.jsonl`",
        {"col": "block", "label": "Invocation"},
        {"label": "Spend", "unit": "$", "scale": "linear", "min": 0},
        {"label": "block",
         "stack": ["salad_rented_usd", "salad_tail_usd", "vast_rented_usd", "vast_tail_usd"]},
        series_labels={"salad_rented_usd": "Salad rented", "salad_tail_usd": "Salad tail",
                       "vast_rented_usd": "Vast rented", "vast_tail_usd": "Vast tail"}))
    F.append(fig(
        "D64-F14", "bars", "d64_b5_provider_cost",
        "Block 5 cost per 2^40 tries by provider and cost basis",
        "On the same card in the same hours Vast cost 1.9 times Salad in-task and 1.3 times with"
        " dead launches and tails.",
        "Block 5 (RTX 5080, D=64, K = 2^26) $ per 2^40 tries on three bases: in-task, all rented"
        " time (dead launches included) and all rented plus one assumed tail per machine (with"
        " its 95% interval). Launch yield: 61% of Salad rentals and 92% of Vast rentals"
        " returned a counted line. Salad price and all tails assumed.",
        f"Data: `{A}block5/setups.csv`",
        {"col": "basis", "label": "Cost basis"},
        {"label": "$ per 2^40 tries", "scale": "linear", "min": 0},
        {"label": "basis", "value": "usd_per_2p40", "series": "provider", "lo": "lo",
         "hi": "hi"}))
    F.append(fig(
        "D64-F15", "lines", "d64_projection_curves",
        "Expected fraction of the 1,024 groups solved against tries, D=64",
        "Solving the groups at M = 2^16 needs 16 times fewer tries than at M = 2^12; 90% costs"
        " 31% of all.",
        "Expected fraction of N = 1,024 equal groups solved, $1 - e^{-T M / 2^D}$, for M = 2^12"
        " (K = 2^22) and M = 2^16 (K = 2^26); closed form, projection. Vertical lines: where"
        " block 5 stopped (2^48.56 tries) and the all-solved expectations $(2^D / M)\\,H_N$ at"
        " 2^50.91 (M = 2^16) and 2^54.91 (M = 2^12).",
        "Data: facts `proj.*`, `b5.log2_tries`",
        {"col": "log2_tries", "label": "Tries", "scale": "pow2"},
        {"label": "Fraction of groups solved", "scale": "linear", "min": 0, "max": 1},
        {"x": "log2_tries", "y": ["frac_solved_M2p12", "frac_solved_M2p16"]},
        series_labels={"frac_solved_M2p12": "M = 2^12", "frac_solved_M2p16": "M = 2^16"},
        reference=[{"kind": "x", "value": 48.556, "label": "block 5 stop"},
                   {"kind": "x", "value": 50.909, "label": "all, M = 2^16"},
                   {"kind": "x", "value": 54.909, "label": "all, M = 2^12"}]))
    F.append(fig(
        "D64-F16", "interval_dots", "d64_projection_cost",
        "Projected cost to solve every group at D=64, N = 1,024",
        "All groups at M = 2^16 cost $192 to $295; at M = 2^12 $3,069 to $4,718.",
        "Projected cost in-task and with all rented time plus one tail, at block 5's per-card"
        " rate and prices (135 searching cards); bars show the 2.5% to 97.5% spread of the"
        " random completion time with the price at its point value. Logarithmic axis."
        " Projection; Salad price and tails assumed.",
        "Data: facts `proj.*`",
        {"label": "Cost", "scale": "log10", "unit": "$"},
        {"label": "Setup and basis"},
        {"label": "basis", "value": "usd", "lo": "lo", "hi": "hi", "group": "setup",
         "series": "basis"},
        reference={"kind": "value", "value": 500, "label": "$500 cap"}))
    for f in F:  # display names for raw provider values
        f["labels"] = {k: v for k, v in prov.items() if k != "all"}
    return F


def build_facts(facts):
    out = {}
    for key, f in facts.items():
        d = {"value": f["value"], "unit": f.get("unit"),
             "basis": KIND.get(f.get("kind"), f.get("kind")),
             "source": f"research/21-d64-measurement/facts.json: {key}"
                       + (f" (from {f['source']})" if f.get("source") else "")}
        for k in ("n", "ci_lo", "ci_hi", "note"):
            if f.get(k) is not None:
                d[k] = f[k]
        out["d64." + key] = d
    return out


def iso(at):
    return at.replace("+00:00", "Z") if at else None


def build_runs(rd):
    ev = [json.loads(line) for line in PROGRAMME.read_text().splitlines() if line.strip()]
    intent, done = {}, {}
    for e in ev:
        if e.get("action") == "launch_intent":
            intent.setdefault(e["name"], e["at"])   # first intent per name
        if e.get("action") == "done":
            done[e["name"]] = e["at"]
    peak = defaultdict(int)
    with MATCHES_T.open() as fh:
        for r in csv.DictReader(fh):
            v = r.get("machines_reporting") or "0"
            peak[r["run"]] = max(peak[r["run"]], int(float(v)))
    rt = rd["run_table"]
    c = {n: i for i, n in enumerate(rt["columns"])}
    block_name = {2: "hardware", 3: "key table", 4: "machine count", 5: "main D=64 run"}
    rows = []
    for r in rt["rows"]:
        name, block = r[c["name"]], r[c["block"]]
        cap, target = r[c["cap_s"]], r[c["target"]]
        if target and target < 10**8:
            goal = f"stop at {target:,} matches or the {cap:,} s time cap"
        else:
            goal = f"time cap {cap:,} s (match target 10^9)"
        status = r[c["status"]]
        outcome = status if status.startswith("cancelled") else f"{status}, {r[c['stop_rule']]}"
        notes = f"block {block} ({block_name.get(block, '')})"
        if name == "b2-rtx5080-salad-d52":
            notes += "; also the smoke run"
        lk = r[c["log2_K"]]
        if lk is not None:
            notes += f"; K = 2^{round(lk)}"
        rows.append([
            r[c["run_id"]], name, 4, iso(intent.get(name)), iso(done.get(name)), r[c["D"]],
            "rotate", "RTX " + r[c["card"]][3:], r[c["providers"]],
            peak.get(r[c["run_id"]], 0) if r[c["rented"]] else 0,
            goal, outcome, r[c["wall_min"]], r[c["lab_spent_usd"]], notes])
    note = ("The 36 runs of the D=64 measurement programme (phase 4), plan order. start_utc ="
            " the orchestrator's launch_intent, end_utc = its done event (d64-run/programme.jsonl);"
            " wall_min = launch intent to done as in the run table; machines_peak = the most"
            " machines with a stat line in one minute (analysis/all/matches_t.csv,"
            " machines_reporting; 0 where nothing was rented); spend_usd = the lab's accounted"
            f" spend (lab_spent_usd). Other columns from {SRC_RD} run_table.")
    cols = ["run", "label", "phase", "start_utc", "end_utc", "D", "mode", "cards", "providers",
            "machines_peak", "goal", "outcome", "wall_min", "spend_usd", "notes"]
    return {"d64_runs": ds(note, cols, rows)}


def dump(path, obj):
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False) + "\n")
    print(f"wrote {path.relative_to(HERE.parent)} ({path.stat().st_size:,} bytes)")


def main():
    rd = json.loads(REPORT_DATA.read_text())
    facts = json.loads(FACTS.read_text())
    dump(HERE / "d64.json", build_datasets(rd))
    dump(HERE / "d64-figures.json", build_figures())
    dump(HERE / "d64-facts.json", build_facts(facts))
    dump(HERE / "d64-runs.json", build_runs(rd))


if __name__ == "__main__":
    main()
