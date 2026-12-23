#!/usr/bin/env python3
"""Convert the D=64 programme's data into the campaign's SPEC formats.

Reads (read-only):
  research/21-d64-measurement/designs/kit/report-data.json   figure datasets
  research/21-d64-measurement/facts.json                     520 audited facts
  .worktrees/d64-run/programme.jsonl                         orchestrator ledger (times)
  .worktrees/d64-run/programme/analysis/all/matches_t.csv    machines reporting per minute

Also reads, read-only, the other parts' fact files (for the pooled law figure
D64-F5): data/en-facts.json, data/p2-facts.json and data/en.json. Run
build_en.py and build_p2.py first.

Writes (next to this script):
  d64.json          datasets, ids prefixed d64_
  d64-figures.json  the 9 figure specs that survive review/figures-plan.md
  d64-facts.json    facts in SPEC shape, ids prefixed d64.
  d64-runs.json     the 36 runs in SPEC's runs format

Values are copied, not recomputed, except: label columns, wide-to-long
reshapes, and the figure views of review/figures-plan.md section 5 (ratios to
a reference, a curve rescaled to the law's mean work, rows taken from facts),
each computed from the same source values and checked against the facts that
state them. Every number a figure draws as text is formatted from a fact here,
never typed. Run: python3 data/build_d64.py
"""
from __future__ import annotations

import csv
import json
import math
import time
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

EN_FACTS = HERE / "en-facts.json"   # editor B's builders own these three; read only
P2_FACTS = HERE / "p2-facts.json"
EN_DATA = HERE / "en.json"

MINUS = "\u2212"


def load_json(path, tries=5):
    """Read a JSON file another builder may be rewriting at this moment."""
    for i in range(tries):
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, FileNotFoundError):
            if i == tries - 1:
                raise
            time.sleep(2)


# ------------------------------------------------------------------ formatting
def num(v, d=0):
    """1,537 / 0.979: thousands separators, fixed decimals."""
    return f"{v:,.{d}f}"


def usd(v, d=0):
    return "$" + num(v, d)


def pct(v, d=0):
    """A fraction as a percentage: 0.307 -> '31%'."""
    return f"{v * 100:.{d}f}%"


def spct(v, d=0):
    """A signed fraction as a percentage with a true minus: -0.224 -> '−22%'."""
    s = f"{abs(v) * 100:.{d}f}%"
    return (MINUS if v < 0 else "+") + s


def rng(lo, hi, d=3):
    """An interval with an en dash: 0.971–1.073."""
    return f"{num(lo, d)}\u2013{num(hi, d)}"


def close(a, b, tol, what):
    if abs(a - b) > tol:
        raise SystemExit(f"build_d64: {what}: {a} differs from {b} by more than {tol}")


def ds(note, columns, rows, **extra):
    d = {"note": note, "columns": list(columns), "rows": [list(r) for r in rows]}
    d.update(extra)
    return d


def col(d, name):
    return d["columns"].index(name)


def build_datasets(rd, F, X, en_data):
    """rd: report-data.json; F: facts.json (keys without the d64. prefix);
    X: the en and p2 facts (full ids); en_data: data/en.json."""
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
    f["columns"] += ["row_label", "provider_name", "card_label", "card_group"]
    no_salad = {r[ic] for r in f["rows"]} - {r[ic] for r in f["rows"] if r[ip] == "salad"}
    for r in f["rows"]:
        run = r[ir]
        short = {"D52": "D=52 run", "D64": "D=64 run", "mean": "mean of the two runs"}.get(run)
        if short is None:
            short = "the D=64 main run"
        card = r[ic] + (" (Vast only)" if r[ic] in no_salad else "")
        group = card if r[ic] in no_salad else (
            f"{r[ic]}: Vast"
            f" {num(F[f'hw.{r[ic][4:]}.vast_over_salad.in_task']['value'], 1)} × Salad")
        r += [f"{PROVIDER[r[ip]]}, {short}", PROVIDER[r[ip]], card, group]
    # cards with both providers first, in card order; a one-provider card last (D64-F8)
    f["rows"].sort(key=lambda r: (r[ic] in no_salad, r[ic]))
    f["note"] += (" Columns row_label, provider_name, card_label and card_group added (labels"
                  " only; card_label marks a card no Salad run rented; card_group adds the card's"
                  " Vast / Salad ratio of the mean in-task cost, facts"
                  " hw.<card>.vast_over_salad.in_task). Rows ordered by card, a one-provider card"
                  " last.")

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
        if p == "all":   # D64-F14 compares the two providers; the fleet row is in D64-T10
            continue
        rows.append([p, "in-task", r[c["in_task"]], None, None])
        rows.append([p, "all rented", r[c["all_rented"]], None, None])
        rows.append([p, "all rented + one tail", r[c["all_rented_tail"]],
                     r[c["tail_lo"]], r[c["tail_hi"]]])
    out["d64_b5_provider_cost"] = ds(
        "Block 5 $ per 2^40 tries per provider on three bases, long form of d64_b5_providers"
        " (in_task, all_rented, all_rented_tail with its 95% interval tail_lo/tail_hi), Salad and"
        " Vast rows only (the whole fleet's row is in d64_b5_providers). Salad price and all"
        " tails assumed. Source: facts b5.salad.*, b5.vast.*",
        ["provider", "basis", "usd_per_2p40", "lo", "hi"], rows)

    # 6b. D64-F14: Vast's cost per 2^40 tries / Salad's in the main run, one row per basis
    rows = []
    for basis, key, sal_key, vas_key in (
            ("While searching", "intask", "usd_per_2p40_in_task", "usd_per_2p40_in_task"),
            ("Machine time", "rented", "usd_per_2p40_all_rented", "usd_per_2p40_all_rented"),
            ("Machine time + one assumed tail", "tail", "usd_per_2p40_all_rented_tail_k1",
             "usd_per_2p40_all_rented_tail_k1"),
            ("Machine time + one assumed tail, Salad's twice as long", "tail_salad2x",
             "usd_per_2p40_all_rented_tail_k2", "usd_per_2p40_all_rented_tail_k1")):
        r = F[f"b5.vast_over_salad.{key}"]
        va, sa = F[f"b5.vast.{vas_key}"]["value"], F[f"b5.salad.{sal_key}"]["value"]
        close(va / sa, r["value"], 2e-3 * r["value"], f"D64-F14 {basis} ratio")
        rows.append([basis, f"Vast {usd(va, 3)} ÷ Salad {usd(sa, 3)} = {num(r['value'], 2)}",
                     "Vast ÷ Salad", round(r["value"], 4),
                     None if r.get("ci_lo") is None else round(r["ci_lo"], 4),
                     None if r.get("ci_hi") is None else round(r["ci_hi"], 4),
                     round(va, 4), round(sa, 4)])
    out["d64_b5_vast_over_salad"] = ds(
        "The D=64 main run (block 5): Vast's $ per 2^40 tries / Salad's, on four bases: while"
        " searching (in-task), machine time (all rented), machine time + one assumed tail per"
        " machine, and the same with Salad's assumed tail twice as long (Salad k = 2, Vast"
        " k = 1). lo/hi = the 95% intervals of facts b5.vast_over_salad.intask and .tail (none"
        " computed for the other two). Salad price and all tails assumed. Source: facts"
        " b5.vast_over_salad.*, b5.salad.usd_per_2p40_*, b5.vast.usd_per_2p40_*.",
        ["basis", "label", "kind", "ratio", "lo", "hi", "vast_usd", "salad_usd"], rows)

    # 6c. D64-F10: speed per machine against the one-machine run, every fleet
    one = F["scale.n1.log2_per_machine"]["value"]
    rows = []
    for n in (1, 4, 16, 62, 94, 115):
        lp = F[f"scale.n{n}.log2_per_machine"]["value"]
        ratio = 1.0 if n == 1 else F[f"scale.per_machine_vs_one.n{n}"]["value"]
        close(2 ** (lp - one), ratio, 1e-9, f"D64-F10 per machine at {n}")
        rows.append([F[f"scale.n{n}.machines_alive"]["value"], round(ratio, 4), round(lp, 3),
                     SCALE_MAIN if n == 115 else SCALE_B4])
    out["d64_scaling_vs_one"] = ds(
        "Speed per machine (the fleet's median tries/s over steady minutes / machines alive)"
        " against the one-machine run's (block 4, Salad, D=52, K = 2^22): 2^(log2_per_machine -"
        " the one-machine run's). Fleets 1 to 94 are block 4 (D=52, K = 2^22; 62 and 94 Salad and"
        " Vast); 115 is the D=64 main run (block 5, K = 2^26). Source: facts"
        " scale.n*.log2_per_machine, scale.per_machine_vs_one.n*.",
        ["machines_alive", "per_machine_vs_one", "log2_per_machine", "fleet"], rows)

    # 7. the go/no-go view (D64-F16): projected cost of solving every group, 2^16 keys per group
    #    first, from the facts proj.M2p16.* / proj.M2p12.* (the table rounds them)
    rows = []
    for m, bases in (("M2p16", (("machine time + one assumed tail", "usd_rented_tail"),
                                ("machine time + two assumed tails", "usd_rented_tail_2x"),
                                (PROJ_FLOOR, "usd_in_task"))),
                     ("M2p12", ((PROJ_FLOOR, "usd_in_task"),))):
        setup = proj_group(F, m)
        for basis, key in bases:
            p = F[f"proj.{m}.{key}"]
            rows.append([setup, basis, f"{basis}: {usd(p['value'])}", "projected cost",
                         round(p["value"], 2), round(p["ci_lo"], 2), round(p["ci_hi"], 2)])
    out["d64_projection_cost"] = ds(
        "Projected cost of a complete D=64 solve (all N = 1,024 groups solved), at the main run's"
        " measured speed per card and prices: with 2^16 keys per group on machine time + one"
        " assumed tail per machine (all rented + one tail), on machine time + two assumed tails,"
        " and while searching only (in-task: a floor no run reaches, as every run also pays boot,"
        " idle time and dead launches); with 2^12 keys per group the while-searching floor only"
        " (its with-tail figure at the main run's ~90-minute machine lives overstates a 4-day"
        " run; see the projection text). lo/hi = the 2.5% and 97.5% points of the random"
        " completion time (price at its point value). Salad price and tails assumed. Source:"
        " facts proj.M2p16.usd_rented_tail, .usd_rented_tail_2x, .usd_in_task,"
        " proj.M2p12.usd_in_task, proj.*.wall_hours_135 / wall_hours_115 / wall_days_135.",
        ["setup", "basis", "label", "kind", "usd", "lo", "hi"], rows)

    # 8. D64-F1: the main run's running ratio, matches found / expected, from the first minute
    #    the law expected at least RATIO_T_MIN_EXPECTED matches
    f = out["d64_b5_matches_t"]
    c = {n: col(f, n) for n in f["columns"]}
    first = next(i for i, r in enumerate(f["rows"]) if r[c["expected"]] >= RATIO_T_MIN_EXPECTED)
    rows = []
    for r in f["rows"][first:]:
        e = r[c["expected"]]
        rows.append([r[c["minute"]], round(r[c["observed"]] / e, 4), 1.0,
                     round(r[c["band_lo"]] / e, 4), round(r[c["band_hi"]] / e, 4),
                     r[c["machines_reporting"]], r[c["observed"]], e])
    last = rows[-1]
    close(last[1], F["b5.match_ratio"]["value"], 5e-4, "D64-F1 final ratio")
    out["d64_b5_ratio_t"] = ds(
        "The D=64 main run (block 5): cumulative matches found / expected at each minute mark,"
        " from the first minute with at least 100 matches expected (minute 16) to the end; lo/hi"
        " = the 95% Poisson band of the expected count / the expected count; law = 1. Derived"
        " from d64_b5_matches_t (block5/matches_t.csv).",
        ["minute", "ratio", "law", "lo", "hi", "machines_reporting", "observed", "expected"], rows)

    # 9. D64-F6: speed at each table size / the same card's speed at 2^22 keys, block 3
    f = out["d64_rate_vs_k"]
    c = {n: col(f, n) for n in f["columns"]}
    rows = []
    for card in ("RTX 3090", "RTX 5080"):
        b3 = [r for r in f["rows"] if r[c["card"]] == card and r[c["setup"]].startswith("block 3")]
        ref = next(r for r in b3 if r[c["log2_K"]] == 22)
        for r in sorted(b3, key=lambda r: r[c["log2_K"]]):
            at_ref = r is ref
            rows.append([card, r[c["log2_K"]], r[c["log2_K"]],
                         round(2 ** (r[c["log2_rate"]] - ref[c["log2_rate"]]), 4),
                         None if at_ref else round(2 ** (r[c["ci_lo"]] - ref[c["ci_hi"]]), 4),
                         None if at_ref else round(2 ** (r[c["ci_hi"]] - ref[c["ci_lo"]]), 4),
                         r[c["log2_rate"]], r[c["n_machines"]]])
        if card == "RTX 3090":
            k = F["k.3090.ratio_2p26_over_2p22"]
            r26 = rows[-1]
            close(r26[3], k["value"], 5e-3, "D64-F6 RTX 3090 ratio at 2^26")
            close(r26[4], k["ci_lo"], 5e-3, "D64-F6 RTX 3090 low end at 2^26")
            close(r26[5], k["ci_hi"], 5e-3, "D64-F6 RTX 3090 high end at 2^26")
            m = F["k.3090.machines.ratio_2p26_over_le2p24"]
            rows.append([earlier_3090(F), 26, 26 + K_DODGE, round(m["value"], 4),
                         round(m["ci_lo"], 4), round(m["ci_hi"], 4), None, int(m["n"])])
        else:
            close(rows[-1][3], F["k.5080.ratio_2p26_over_2p22.block3"]["value"], 5e-3,
                  "D64-F6 RTX 5080 ratio at 2^26")
    out["d64_rate_ratio_k"] = ds(
        "Speed while searching at each table size K / the same card's speed at K = 2^22, block 3"
        " (Salad, three machines per size, D=52, N = 2^10). ratio = 2^(log2_rate - log2_rate at"
        " 2^22); lo/hi = 2^(ci_lo - ci_hi at 2^22) and 2^(ci_hi - ci_lo at 2^22), the ends of the"
        " two bootstrap intervals (the method of fact k.3090.ratio_2p26_over_2p22; crude, wider"
        " than a proper interval); none at 2^22, where the ratio is 1 by definition. The series"
        f" '{earlier_3090(F)}' is fact k.3090.machines.ratio_2p26_over_le2p24 (the three 2^26"
        " machines against 24 earlier RTX 3090 machines at 2^24 or less; n = machines), measured"
        " at K = 2^26 and drawn at x_drawn, a quarter step right of it, so that its whisker does"
        " not cover the three-machine one. Derived from d64_rate_vs_k.",
        ["series", "log2_K", "x_drawn", "ratio", "lo", "hi", "log2_rate", "n_machines"], rows)

    # 10. D64-F15: groups the law expects solved against tries, in units of the law's mean
    #     tries for every group (2^16 keys per group), and where the main run stopped
    hn = F["proj.H_N"]["value"]
    n_groups = int(F["b5.N"]["value"])
    rows = []
    for i in range(0, 101):
        x = i * PROJ_X_MAX / 100
        rows.append([round(x, 4), round(n_groups * (1 - math.exp(-x * hn)), 2), LAW_CURVE])
    x_b5 = 2 ** F["proj.block5_log2_tries_over_M16_all_solved"]["value"]
    close(n_groups * (1 - math.exp(-x_b5 * hn)), F["b5.solved_expected"]["value"], 1.0,
          "D64-F15 law at the main run's stop")
    for r in rd["projection_curves"]["rows"]:  # the same curve as the kit's, on a finer grid
        x = 2 ** (r[0] - F["proj.M2p16.tries_all_solved"]["value"])
        if x <= PROJ_X_MAX:
            close(1 - math.exp(-x * hn), r[2], 2e-3, "D64-F15 curve against projection_curves")
    rows.append([round(x_b5, 4), F["b5.solved_observed"]["value"], MAIN_RUN])
    out["d64_proj_norm"] = ds(
        "Groups solved at D=64 with 2^16 keys per group (N = 1,024 equal groups) against tries"
        " / the law's mean tries to solve every group (2^50.91 tries, fact"
        " proj.M2p16.tries_all_solved). The law: N (1 - e^(-x H_N)), H_N = fact proj.H_N (the"
        " closed form of d64_projection_curves, rescaled; checked against it). The main run:"
        " x = 2^(fact proj.block5_log2_tries_over_M16_all_solved), groups = fact"
        " b5.solved_observed. Projection (curve) and measured (point).",
        ["x", "groups", "series"], rows)

    # 11. D64-F5: matches found / expected, pooled by difficulty (facts of three parts)
    le50 = X["en.det.pooled.le50"]
    lo50, hi50 = le50.get("ci_lo"), le50.get("ci_hi")
    if lo50 is None or hi50 is None:  # the interval lives in the endings dataset
        b = en_data["en_detection_bins"]
        cb = {n: col(b, n) for n in b["columns"]}
        r = next(r for r in b["rows"] if r[cb["bin"]] in ("≤50", "<=50"))
        close(r[cb["ratio"]], le50["value"], 1e-4, "D64-F5 D=56 row against en.det.pooled.le50")
        lo50, hi50 = r[cb["lo"]], r[cb["hi"]]
    d52, b5 = F["all.D52.match_ratio"], F["b5.match_ratio"]
    p2v, p2n = X["p2.detect.pooled"]["value"], X["p2.detect.pooled_obs"]["value"]
    rows = [
        [law_row("d52", F, X), d52["value"], d52["ci_lo"], d52["ci_hi"],
         F["all.D52.matches_observed"]["value"], "d64.all.D52.match_ratio"],
        [law_row("b5", F, X), b5["value"], b5["ci_lo"], b5["ci_hi"],
         F["b5.matches_observed"]["value"], "d64.b5.match_ratio"],
        [law_row("le50", F, X), le50["value"], lo50, hi50, le50["n"], "en.det.pooled.le50"],
        [law_row("p2", F, X), p2v, X["p2.detect.pooled_lo"]["value"],
         X["p2.detect.pooled_hi"]["value"], p2n, "p2.detect.pooled"],
    ]
    out["d64_law_pooled"] = ds(
        "Matches found / matches the law expects (tries x K / 2^D), pooled, one row per"
        " difficulty and set of runs, with the exact (Garwood) Poisson 95% interval: the 26"
        " D=52 runs of the D=64 programme; the D=64 main run (block 5); the pre-registered D=56"
        " runs E1-E4 with 50 or fewer groups open (interval from en_detection_bins); the earlier"
        " D=56 runs' verified tasks (phase 2). Copied from the facts named in column fact.",
        ["set", "label", "kind", "ratio", "lo", "hi", "matches", "fact"],
        [[r[0][0], r[0][1], "pooled ratio", round(r[1], 4), round(r[2], 4), round(r[3], 4),
          int(r[4]), r[5]] for r in rows])
    return out


# display constants shared by datasets and figure specs
RATIO_T_MIN_EXPECTED = 100      # D64-F1 starts at the first minute with this many expected
PROJ_X_MAX = 1.25               # D64-F15 x range, in units of the law's mean work
K_DODGE = 0.25                  # D64-F6: the 24-machine comparison drawn this far right of 2^26
TICK_AT = 300                   # D64-F11: the fit's projection checked at this many machines
PROJ_FLOOR = "while searching only, a floor"
SCALE_B4 = "machine-count runs (D=52, K = 2^22)"
SCALE_MAIN = "the D=64 main run (K = 2^26)"


def n_earlier_3090(F):
    """RTX 3090 machines at K <= 2^24 behind fact k.3090.machines.ratio_2p26_over_le2p24."""
    n = sum(F[f"machine_rate.3090.{p}.K_le_2p24"]["n"] for p in ("salad", "vast"))
    close(n, F["k.3090.machines.ratio_2p26_over_le2p24"]["n"] - 3, 0, "D64-F6 earlier 3090s")
    return int(n)


def earlier_3090(F):
    return f"RTX 3090 against {num(n_earlier_3090(F))} earlier machines"
LAW_CURVE = "the law: groups solved, expected"
MAIN_RUN = "the D=64 main run"


def proj_group(F, m):
    """D64-F16 group header: keys per group and the wall time of a complete solve."""
    n135 = num(F["b5.all.machines_searching"]["value"])
    if m == "M2p16":
        return (f"2^16 keys per group: about {num(F['proj.M2p16.wall_hours_135']['value'], 1)} h"
                f" on {n135} machines, {num(F['proj.M2p16.wall_hours_115']['value'], 1)} h on"
                f" {num(F['scale.n115.machines_alive']['value'])}")
    return (f"2^12 keys per group: about {num(F['proj.M2p12.wall_days_135']['value'], 1)} days on"
            f" {n135} machines")


def law_row(which, F, X):
    """D64-F5: (group header = the set of runs, row label = its match count and ratio)."""
    def row(n, r):
        return f"{num(n)} matches: {num(r, 3)}"
    if which == "d52":
        return (f"D=52, {num(F['all.D52.runs']['value'])} runs pooled",
                row(F["all.D52.matches_observed"]["value"], F["all.D52.match_ratio"]["value"]))
    if which == "b5":
        return ("D=64 main run",
                row(F["b5.matches_observed"]["value"], F["b5.match_ratio"]["value"]))
    if which == "le50":
        f = X["en.det.pooled.le50"]
        return (f"D=56 pre-registered runs, {num(X['en.def.end_n']['value'])} or fewer groups open",
                row(f["n"], f["value"]))
    return ("D=56 earlier runs, verified tasks",
            row(X["p2.detect.pooled_obs"]["value"], X["p2.detect.pooled"]["value"]))


def fig(id_, type_, dataset, title, headline, caption, source, x, y, roles, **kw):
    d = {"id": id_, "type": type_, "dataset": dataset, "title": title, "headline": headline,
         "caption": caption, "source": source, "x": x, "y": y, "roles": roles,
         "filter": kw.pop("filter", None), "reference": kw.pop("reference", None)}
    d.update(kw)
    return d


def build_figures(F, X, ds_out):
    """The 9 D=64 figures of review/figures-plan.md section 5 (5.9 to 5.17), in report order.
    F: facts.json (keys without the d64. prefix); X: the en and p2 facts; ds_out: d64 datasets.
    Cut in round 2 (their numbers are in tables): D64-F2 -> D64-T7, D64-F3 -> D64-T5,
    D64-F4 -> D64-T5, D64-F7 -> D64-T12, D64-F9 -> D64-T9, D64-F12 -> D64-T15,
    D64-F13 -> D64-T18."""
    A = "d64-run/programme/analysis/"
    v = lambda k: F[k]["value"]          # noqa: E731
    lo = lambda k: F[k]["ci_lo"]         # noqa: E731
    hi = lambda k: F[k]["ci_hi"]         # noqa: E731
    PROV = {"Salad": 1, "Vast": 2}       # colour roles (figures-plan section 3)
    ACCENT, SECOND, LAW = 4, 6, 7
    E3090 = earlier_3090(F)
    n_groups = v("b5.N")
    out = []

    # ---- 5.9 D64-F5: the law, pooled by difficulty (C2) -------------------------------------
    law = ds_out["d64_law_pooled"]["rows"]
    d52_set = law[0][0]
    b5_set, b5_row = law[1][0], law[1][1]
    out.append(fig(
        "D64-F5", "interval_dots", "d64_law_pooled",
        "Matches found against expected, pooled by difficulty",
        f"Matches found met the law at D=64 as at D=52: {num(v('b5.match_ratio'), 3)} and"
        f" {num(v('all.D52.match_ratio'), 3)}",
        "Exact (Garwood) Poisson 95% ranges, each row pooled over its runs as in its own part.",
        f"Data: this programme's {num(v('all.D52.runs'))} D=52 runs and its D=64 main run; the"
        " pre-registered D=56 runs (phase 3); the earlier D=56 runs' verified tasks (phase 2)",
        {"col": "ratio", "label": "Matches found ÷ matches expected", "scale": "linear",
         "min": 0.94, "max": 1.08, "note": "1 = exactly as the law predicts"},
        {"label": "Pooled runs"},
        {"label": "label", "value": "ratio", "lo": "lo", "hi": "hi", "group": "set",
         "series": "kind"},
        colors={"pooled ratio": ACCENT},
        reference=[{"kind": "value", "value": 1, "label": "the law"}],
        reads="Each row is matches found ÷ matches the law expects, with an exact 95% range,"
              " for one pooled set of runs.",
        why="Conclusion 2: the law holds at the difficulty to be bought, so the D=64 cost"
            " projection can use it as it stands.",
        highlight={"groups": [d52_set, b5_set], "label": "D=52 and D=64, as in the title",
                   "others": "D=56"},
        callouts=[{"label": b5_row, "group": b5_set,
                   "text": f"±{pct(v('b5.match_ratio_half_width'))} (95%): smaller than the"
                           " price uncertainty,"
                           f" {spct(v('proj.M2p16.usd_in_task_price_ci_rel_lo'))} to"
                           f" {spct(v('proj.M2p16.usd_in_task_price_ci_rel_hi'))}"}],
        table_columns=["matches", "fact"],
        column_labels={"set": "pooled runs", "label": "matches found: ratio",
                       "ratio": "found ÷ expected", "kind": "kind",
                       "lo": "95% low", "hi": "95% high", "matches": "matches found",
                       "fact": "fact id"}))

    # ---- 5.10 D64-F1: the main run's ratio through time (C2) ---------------------------------
    first = ds_out["d64_b5_ratio_t"]["rows"][0][0]
    out.append(fig(
        "D64-F1", "timeseries_band", "d64_b5_ratio_t",
        "The D=64 main run: matches found against expected",
        f"At D=64 matches stayed inside the law's 95% range from minute {num(first)} to"
        f" {num(v('b5.matches_t.minutes'))}: {num(v('b5.match_ratio'), 3)}",
        f"From minute {num(first)}, the first with {num(RATIO_T_MIN_EXPECTED)} or more matches"
        " expected; the range is the expected count's 2.5% and 97.5% Poisson points ÷ the"
        " expected count.",
        "Data: the D=64 main run's cumulative matches, minute by minute (`matches_t.csv`)",
        {"col": "minute", "label": "Minutes since the run started", "scale": "linear",
         "min": 0, "max": v("b5.matches_t.minutes")},
        {"label": "Matches found ÷ expected", "scale": "linear", "min": 0.8, "max": 1.2},
        {"observed": "ratio", "expected": "law", "lo": "lo", "hi": "hi",
         "aux": "machines_reporting"},
        aux_axis={"label": "Machines reporting", "scale": "linear"}, link="d64-b5",
        observed_label="Matches found ÷ expected", expected_label="The law",
        band_label="The law's 95% range",
        zones=[{"axis": "x", "from": 0, "to": first,
                "label": f"before minute {num(first)}: under {num(RATIO_T_MIN_EXPECTED)}"
                         " matches expected"}],
        reads="The line is the running total of matches found ÷ matches the law expects, minute"
              " by minute, inside the law's 95% range for that total.",
        why="Conclusion 2: the law held at every point of the run, not only at its end, so"
            f" stopping when the range narrowed to ±{pct(v('b5.match_ratio_half_width'))} lost"
            " nothing.",
        callouts=[{"x": v("b5.matches_t.minutes"),
                   "text": f"{num(v('b5.matches_observed'))} matches,"
                           f" {num(v('b5.match_ratio'), 3)}"
                           f" ({rng(lo('b5.match_ratio'), hi('b5.match_ratio'))}): range"
                           f" ±{pct(v('b5.match_ratio_half_width'))}, run stopped",
                   "side": "w"}],
        table_columns=["observed", "expected"],
        column_labels={"ratio": "found ÷ expected", "law": "the law", "lo": "95% low",
                       "hi": "95% high", "observed": "matches found",
                       "expected": "matches expected"}))

    # ---- 5.11 D64-F8: cost while searching, by card and provider (C4, C6) --------------------
    both = ("3090", "5080", "5090")
    sal = [v(f"hw.{c}.salad.mean.usd_per_2p40_in_task") for c in both]
    vas = [v(f"hw.{c}.vast.mean.usd_per_2p40_in_task") for c in both]
    rat = [v(f"hw.{c}.vast_over_salad.in_task") for c in both]
    out.append(fig(
        "D64-F8", "interval_dots", "d64_cost_card_provider",
        "Cost per try while searching, by card and provider",
        f"While searching, Salad cost {usd(min(sal), 3)}–{num(max(sal), 3)} per 2^40 tries; on"
        f" the same cards Vast {usd(min(vas), 3)}–{num(max(vas), 3)}",
        "Billed $/h ÷ sustained tries/s, median over three machines, averaged over a D=52 and a"
        " D=64 run (the whisker spans the two runs); Salad's $/h is its list price, assumed; the"
        " RTX 4090 ran on Vast only.",
        "Data: the hardware block, one D=52 and one D=64 run per card and provider"
        " (`block2/setups.csv`)",
        {"col": "in_task", "label": "Cost per 2^40 tries while searching", "unit": "$",
         "scale": "linear", "min": 0},
        {"label": "Card and provider"},
        {"label": "provider_name", "value": "in_task", "lo": "in_task_lo", "hi": "in_task_hi",
         "group": "card_group", "series": "provider_name"},
        filter=[{"col": "run", "eq": "mean"}],
        colors=PROV,
        reads="Each pair of rows is one card's cost per 2^40 tries while searching on Salad and"
              " on Vast: the dot is the mean of a D=52 and a D=64 run of three machines, the"
              " whisker spans the two runs.",
        why=f"Conclusion 4: on every card Vast cost {num(min(rat), 1)} to {num(max(rat), 1)}"
            " times Salad while searching, beyond the"
            f" {num(v('noise.cost_two_run_95pct_factor'), 2)} × by which two runs of one setup"
            " differ at 95%, so fill Salad first.",
        table_columns=["in_task_lo", "in_task_hi"],
        column_labels={"provider_name": "provider", "in_task": "$ per 2^40 tries, mean",
                       "in_task_lo": "lower run", "in_task_hi": "higher run",
                       "card_group": "card"}))

    # ---- 5.12 D64-F14: the main run, Vast against Salad on each basis (C4, C5) ---------------
    vos_i, vos_t = F["b5.vast_over_salad.intask"], F["b5.vast_over_salad.tail"]
    out.append(fig(
        "D64-F14", "interval_dots", "d64_b5_vast_over_salad",
        "The D=64 main run: Vast's cost per try against Salad's, by basis",
        f"Vast cost {num(vos_i['value'], 2)} times Salad while searching,"
        f" {num(vos_t['value'], 2)} times once launches and tails are paid",
        "While searching = billed $/h ÷ sustained tries/s, median over machines; machine time ="
        " billed $/h × every rental, dead launches included, ÷ tries searched; the tail is"
        f" {num(v('assume.salad_tail_s'))} s per Salad and {num(v('assume.vast_tail_s'))} s per"
        " Vast machine, assumed, and Salad's price is its list price.",
        "Data: the D=64 main run, per machine and rental (`block5/setups.csv`)",
        {"col": "ratio", "label": "Vast's cost per 2^40 tries ÷ Salad's", "scale": "linear",
         "min": 0.8, "max": 2.2, "note": "1 = the same price"},
        {"label": "Cost basis"},
        {"label": "label", "value": "ratio", "lo": "lo", "hi": "hi", "group": "basis",
         "series": "kind"},
        colors={"Vast ÷ Salad": ACCENT},
        reference=[{"kind": "value", "value": 1, "label": "same price"}],
        reads="Each row is Vast's cost per 2^40 tries ÷ Salad's in the D=64 main run, counted one"
              " way, with its 95% range where one was computed.",
        why="Conclusions 4 and 5: Vast costs more while searching beyond doubt, but once tails"
            " are paid its premium rests on Salad's unread billing tail, so fill Salad first,"
            " rent Vast to shorten a run, and revisit when the bills are read.",
        callouts=[
            {"group": "Machine time", "label": ds_out["d64_b5_vast_over_salad"]["rows"][1][1],
             "text": f"only {pct(v('b5.salad.launch_yield'))} of Salad rentals ever searched;"
                     f" Vast {pct(v('b5.vast.launch_yield'))}"}],
        table_columns=["vast_usd", "salad_usd"],
        column_labels={"basis": "basis", "label": "Vast ÷ Salad", "kind": "kind",
                       "ratio": "Vast ÷ Salad", "lo": "95% low", "hi": "95% high",
                       "vast_usd": "Vast $ per 2^40 tries", "salad_usd": "Salad $ per 2^40 tries"}))

    # ---- 5.13 D64-F6: speed against table size (C6, C1) --------------------------------------
    k39, k39m = F["k.3090.ratio_2p26_over_2p22"], F["k.3090.machines.ratio_2p26_over_le2p24"]
    k58 = F["k.5080.ratio_2p26_over_2p22.block3_crude"]
    out.append(fig(
        "D64-F6", "lines", "d64_rate_ratio_k",
        "Speed against table size, relative to 2^22 keys",
        f"At 2^26 keys the RTX 5080 kept {num(k58['value'], 2)} of its speed, the RTX 3090"
        f" {num(k39m['value'], 2)}",
        "Ratio of three-machine medians (Salad, D=52); a whisker runs from the low end of one"
        " 95% bootstrap interval to the high end of the other, so it is wider than a proper"
        f" interval; the RTX 3090's comparison with {num(n_earlier_3090(F))} earlier machines is"
        " measured at 2^26 and drawn just right of it.",
        "Data: the key-table block, three Salad machines per card and size"
        " (`block3/setups.csv`)",
        {"col": "x_drawn", "label": "Keys in the table (K)", "scale": "pow2", "min": 17.5,
         "max": 26 + 2 * K_DODGE},
        {"label": "Speed ÷ speed at 2^22 keys", "scale": "linear", "min": 0.6, "max": 1.4},
        {"x": "x_drawn", "y": "ratio", "series": "series", "lo": "lo", "hi": "hi"},
        reference=[{"kind": "y", "value": 1, "label": "no change"},
                   {"kind": "y", "value": v("k.rule.threshold"),
                    "label": f"rule: a size is usable at {num(v('k.rule.threshold'), 1)} × or"
                             " more"}],
        unconnected=[E3090],
        colors={"RTX 5080": ACCENT, "RTX 3090": SECOND, E3090: SECOND},
        reads="Each line is one card's speed while searching at each table size ÷ its own speed"
              " at 2^22 keys, measured on three machines per size.",
        why="Conclusions 6 and 1: 2^26 keys (2^16 per group) costs the RTX 5080 almost nothing,"
            " which makes the cheap D=64 plan possible; the RTX 3090 slows there, so a Salad"
            " slot does more with an RTX 5080.",
        callouts=[
            {"series": "RTX 5080", "x": 26, "dx": -6, "dy": -100, "width": 115,
             "text": f"{num(k58['value'], 2)} ({rng(k58['ci_lo'], k58['ci_hi'], 2)}): above the"
                     f" {num(v('k.rule.threshold'), 1)} rule"},
            {"series": "RTX 3090", "x": 26, "side": "sw", "width": 170,
             "text": f"{num(k39['value'], 2)} ({rng(k39['ci_lo'], k39['ci_hi'], 2)}), three"
                     " machines: includes no change"},
            {"series": E3090, "side": "s", "width": 150,
             "text": f"{num(k39m['value'], 2)} ({rng(k39m['ci_lo'], k39m['ci_hi'], 2)}) against"
                     f" {num(n_earlier_3090(F))} earlier machines"}],
        table_columns=["log2_K", "log2_rate", "n_machines"],
        column_labels={"x_drawn": "drawn at (log2)", "log2_K": "log2 K (measured)",
                       "ratio": "speed ÷ speed at 2^22",
                       "lo": "low end", "hi": "high end", "log2_rate": "log2 tries/s",
                       "n_machines": "machines"}))

    # ---- 5.14 D64-F10: speed per machine against the one-machine run (C7) --------------------
    sd = v("machine_rate.sd_pooled")
    sl = F["scale.loglog_slope"]
    n115 = v("scale.n115.machines_alive")
    pm115 = v("scale.per_machine_vs_one.n115")
    out.append(fig(
        "D64-F10", "lines", "d64_scaling_vs_one",
        "Speed per machine against fleet size",
        f"Per machine, fleets of 16 to 94 ran at"
        f" {num(v('scale.per_machine_vs_one.n16_to_n94'), 2)} of one machine's speed",
        "Speed per machine = the fleet's median tries per second over steady minutes ÷ machines"
        " alive, against the one-machine run (Salad, D=52, K = 2^22); the"
        f" {num(n115)}-machine fleet is the D=64 main run at K = 2^26, where the RTX 5080 kept"
        f" {num(v('k.5080.ratio_2p26_over_2p22.block3'), 2)} of its speed, and"
        f" {num(v('b5.vast.machines_searching'))} of its {num(v('b5.all.machines_searching'))}"
        " searching machines were Vast's, at"
        f" {num(v('b5.vast_over_salad.rate'), 2)} of Salad's speed, while the one-machine run"
        " was on Salad; over all six fleets"
        f" total speed against machines has log-log slope {num(sl['value'], 3)}"
        f" ({rng(sl['ci_lo'], sl['ci_hi'], 3)}; 1 = linear).",
        "Data: the machine-count block's five fleets and the D=64 main run (`scaling.csv`)",
        {"col": "machines_alive", "label": "Machines alive", "scale": "log2",
         "ticks": [1, 2, 4, 8, 16, 32, 64, 128], "min": 1, "max": 128},
        {"label": "Speed per machine ÷ one machine's speed", "scale": "linear", "min": 0.8,
         "max": 1.15},
        {"x": "machines_alive", "y": "per_machine_vs_one", "series": "fleet"},
        reference=[{"kind": "y", "value": 1, "label": "no loss (linear)"}],
        zones=[{"axis": "y", "from": round(2 ** -sd, 4), "to": round(2 ** sd, 4),
                "label": "one machine's own spread (±1 sd)"}],
        unconnected=[SCALE_B4, SCALE_MAIN],
        colors={SCALE_MAIN: ACCENT, SCALE_B4: SECOND},
        reads="Each point is a fleet's speed per machine ÷ the one-machine run's speed, so 1"
              " means no loss from adding machines.",
        why=f"Conclusion 7: fleets scale close to linearly to {num(n115)} machines, so the"
            f" {num(v('b5.all.machines_searching'))} machines of a complete D=64 solve need no"
            " change; before any larger fleet, run one short rung at its size.",
        callouts=[
            {"x": n115, "y": round(pm115, 4),
             "text": f"the main run, {num(n115)} machines: {num(pm115, 2)} (K = 2^26;"
                     f" {num(v('b5.vast.machines_searching'))} of"
                     f" {num(v('b5.all.machines_searching'))} machines on Vast, which ran at"
                     f" {num(v('b5.vast_over_salad.rate'), 2)} of Salad's speed)"}],
        column_labels={"machines_alive": "machines alive",
                       "per_machine_vs_one": "per machine ÷ one machine",
                       "log2_per_machine": "log2 tries/s per machine", "fleet": "fleet"}))

    # ---- 5.15 D64-F11: the control loop's tick (C7) ------------------------------------------
    sl, ic, r2 = v("scale.tick_p50_slope"), v("scale.tick_p50_intercept"), v("scale.tick_p50_r2")
    t115, at135, at300 = (v("scale.n115.tick_s_p50_scheduled"), v("scale.tick_p50_at135"),
                          v("scale.tick_p50_at300"))
    n115, n135 = v("scale.n115.machines_alive"), v("b5.all.machines_searching")
    close(ic + sl * n135, at135, 1e-6, "D64-F11 projection at 135 machines")
    close(ic + sl * TICK_AT, at300, 1e-6, "D64-F11 projection at 300 machines")
    out.append(fig(
        "D64-F11", "lines", "d64_tick_vs_machines",
        "Control-loop tick against machines",
        f"The control loop's tick grows {num(sl, 2)} s per machine: {num(t115)} s at"
        f" {num(n115)} machines",
        "Scheduled ticks only, from the loop's own log; least-squares line through the six"
        " medians.",
        "Data: the laptop loop's own log of scheduled ticks (`fleet_loop.log`)",
        {"col": "machines_alive", "label": "Machines alive", "scale": "linear", "min": 0,
         "max": 140},
        {"label": "Loop tick, median", "unit": "s", "scale": "linear", "min": 0, "max": 100},
        {"x": "machines_alive", "y": ["tick_p50_s"]},
        series_labels={"tick_p50_s": "median tick"},
        unconnected=["tick_p50_s"],
        colors={"median tick": ACCENT},
        reference=[{"kind": "slope", "slope": round(sl, 4), "through": [0, round(ic, 3)],
                    "label": f"fit: {num(ic, 1)} s + {num(sl, 2)} s per machine"
                             f" (R² {num(r2, 3)})"}],
        zones=[{"axis": "x", "from": n115, "to": None,
                "label": "beyond the largest fleet measured"}],
        reads="Each point is the median time one pass of the laptop's control loop took at a"
              " given fleet size, with the fitted straight line.",
        why=f"Conclusion 7: the tick limited no run up to {num(n115)} machines and projects to"
            f" {num(at135)} s at {num(n135)}, so a complete D=64 solve on {num(n135)} machines"
            " needs no change to the loop; no limit has been measured beyond that.",
        callouts=[
            {"x": n115, "y": t115, "text": f"{num(t115)} s at {num(n115)} machines (measured)"},
            {"x": n135, "y": round(at135, 2), "side": "s",
             "text": f"{num(at135)} s at {num(n135)} machines: projected, untested"}],
        table_columns=["tick_p95_s", "n_ticks"],
        column_labels={"machines_alive": "machines alive", "tick_p50_s": "median tick, s",
                       "tick_p95_s": "95th percentile, s", "n_ticks": "ticks"}))

    # ---- 5.16 D64-F15: groups solved against tries, D=64 (C1; absorbs D64-F2) ----------------
    f90, f99 = v("proj.M2p16.cost_frac_90pct_vs_all"), v("proj.M2p16.cost_frac_99pct_vs_all")
    u90, u99, uall = v("proj.M2p16.usd_90pct"), v("proj.M2p16.usd_99pct"), \
        v("proj.M2p16.usd_rented_tail")
    se = F["b5.solved_expected"]
    out.append(fig(
        "D64-F15", "lines", "d64_proj_norm",
        "Groups solved against tries at D=64: where the main run stopped, and a complete solve",
        f"Solving 90% of the groups takes {pct(f90)} of a complete solve's tries; 99% takes"
        f" {pct(f99)}",
        f"The law's closed form for {num(n_groups)} equal groups,"
        " $N\\,(1 - e^{-T M / 2^D})$, with 2^16 keys per group; with 2^12 the curve is the same"
        " in these units and each unit is"
        f" {num(v('proj.ratio_M16_over_M12_cost'))} times as many tries; dollars are machine"
        " time + one assumed tail at the main run's price; the main run stopped once"
        f" {num(v('b5.matches_observed'))} matches had measured the law to"
        f" ±{pct(v('b5.match_ratio_half_width'))}.",
        "Data: the law's closed form, and the D=64 main run's solved groups when it stopped",
        {"col": "x", "label": "Tries ÷ the law's mean tries to solve every group",
         "scale": "linear", "min": 0, "max": PROJ_X_MAX,
         "note": f"1 = 2^{num(v('proj.M2p16.tries_all_solved'), 2)} tries with 2^16 keys per"
                 " group"},
        {"label": f"Groups solved, of {num(n_groups)}", "scale": "linear", "min": 0,
         "max": n_groups},
        {"x": "x", "y": "groups", "series": "series"},
        reference=[{"kind": "x", "value": 1,
                    "label": f"every group: the law's mean work, {usd(uall)}"}],
        unconnected=[MAIN_RUN], direct_labels=False,
        colors={LAW_CURVE: LAW, MAIN_RUN: ACCENT},
        reads="The curve is the number of groups the law expects solved against tries spent, in"
              " units of the tries expected for every group; the dot is where the main run"
              " stopped.",
        why=f"Conclusion 1: the D=64 main run stopped by design at {num(v('b5.solved_observed'))}"
            f" of {num(n_groups)} groups; in a complete D=64 solve (all {num(n_groups)} groups)"
            f" the last groups cost most, {usd(u99)} for 99% and {usd(u90)} for 90% against"
            f" {usd(uall)} for all, so the share of groups is the owner's main price lever.",
        callouts=[
            {"x": round(f90, 4), "y": round(0.90 * n_groups, 2),
             "text": f"90% of groups: {pct(f90)} of the tries, {usd(u90)}"},
            {"x": round(f99, 4), "y": round(0.99 * n_groups, 2), "side": "se",
             "text": f"99%: {pct(f99)}, {usd(u99)}"},
            {"series": MAIN_RUN,
             "text": f"the main run stopped here by design: {num(v('b5.solved_observed'))}"
                     f" solved, {num(se['value'], 1)} expected"
                     f" ({num(v('b5.solved_z'), 1)} standard deviations above)"}],
        column_labels={"x": "tries ÷ the law's mean work", "groups": "groups solved"}))

    # ---- 5.17 D64-F16: the go/no-go chart (C1) -----------------------------------------------
    g16, g12 = proj_group(F, "M2p16"), proj_group(F, "M2p12")
    p_tail16 = F["proj.M2p16.usd_rented_tail"]
    p2x16 = F["proj.M2p16.usd_rented_tail_2x"]
    left = v("cost.cap_left")
    # the stop on the lab's meter must let the unlucky end on that meter finish
    close(min(v("proj.stop_on_lab_meter"), p_tail16["ci_hi"]), p_tail16["ci_hi"], 0,
          "D64-F16: the unlucky end fits under the stop on the lab's meter")
    out.append(fig(
        "D64-F16", "interval_dots", "d64_projection_cost",
        f"Projected cost of a complete D=64 solve (all {num(n_groups)} groups)",
        f"A complete D=64 solve (all {num(n_groups)} groups) costs {usd(p_tail16['value'])}"
        f" with 2^16-key groups, {usd(p_tail16['ci_hi'])} if unlucky",
        f"The D=64 main run stopped by design at {num(v('b5.matches_observed'))} matches"
        f" (±{pct(v('b5.match_ratio_half_width'))}), with {num(v('b5.solved_observed'))} of"
        f" {num(n_groups)} groups solved; this projects a run that goes on until all are solved,"
        " from the main run's speed per card and its cost per 2^40 tries on each"
        f" basis, with {num(v('b5.all.machines_searching'))} machines searching; Salad's price"
        " and the tails are assumed, the whiskers leave out the price's own interval, and the"
        " 2^12 floor is at the main run's search price.",
        "Data: projected from the D=64 main run's measured speed and prices",
        {"col": "usd", "label": "Projected cost of a complete solve", "unit": "$",
         "scale": "log10", "min": 100, "max": 5000, "ticks": [100, 200, 500, 1000, 2000, 5000],
         "note": f"price uncertainty {spct(v('proj.M2p16.usd_in_task_price_ci_rel_lo'))} to"
                 f" {spct(v('proj.M2p16.usd_in_task_price_ci_rel_hi'))} on top"},
        {"label": "Keys per group and cost basis"},
        {"label": "label", "value": "usd", "lo": "lo", "hi": "hi", "group": "setup",
         "series": "kind"},
        colors={"projected cost": ACCENT},
        reference=[{"kind": "value", "value": left,
                    "label": f"{usd(left, 2)} left of this programme's cap"},
                   {"kind": "value", "value": v("cost.cap"),
                    "label": f"a fresh {usd(v('cost.cap'))} cap"}],
        highlight={"groups": [g16], "label": "2^16 keys per group", "others": "2^12"},
        reads=f"Each dot is the projected cost of solving all {num(n_groups)} groups on one cost"
              " basis at the main run's prices; the whiskers are the luck of the completion"
              " time, 2.5% to 97.5%.",
        why=f"Conclusion 1: a complete D=64 solve (all {num(n_groups)} groups) with 2^16 keys"
            f" per group fits a fresh {usd(v('cost.cap'))} cap at its unlucky end on the assumed"
            f" tail ({usd(p_tail16['ci_hi'])}; {usd(p2x16['ci_hi'])} at twice the tail), so stop"
            f" it at {usd(v('proj.stop_on_lab_meter'))} on the lab's meter, which assumes one"
            f" tail; the {usd(left, 2)} left of this cap is too little, and with 2^12 even the"
            f" search-only floor is {usd(v('proj.M2p12.usd_in_task'))}.",
        callouts=[
            {"label": f"machine time + one assumed tail: {usd(p_tail16['value'])}", "group": g16,
             "at": "hi", "ring": False,
             "text": f"{usd(p_tail16['ci_hi'])} if unlucky (97.5%)"}],
        table_columns=["basis"],
        column_labels={"label": "cost basis", "usd": "projected $", "lo": "2.5% (lucky)",
                       "hi": "97.5% (unlucky)", "setup": "keys per group", "kind": "kind"}))
    return out


def build_facts(facts, ds_out, extra):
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
    # facts added for the round-2 figures and text (computed from the same sources)
    r = ds_out["d64_b5_ratio_t"]["rows"][0]
    out["d64.b5.ratio_t.first_minute"] = {
        "value": r[0], "unit": "min", "basis": "derived",
        "source": "derived in data/build_d64.py from d64_b5_matches_t (block5/matches_t.csv)",
        "note": "first minute mark at which the law expected at least"
                f" {RATIO_T_MIN_EXPECTED} matches; figure D64-F1 starts there"}
    out["d64.b5.ratio_t.min_expected"] = {
        "value": RATIO_T_MIN_EXPECTED, "unit": "matches", "basis": "assumed",
        "source": "display rule of figure D64-F1 (review/figures-plan.md 5.10)",
        "note": "a running ratio over fewer expected matches is too noisy to draw"}
    out.update(extra)
    return out


def round2c_facts(F, X):
    """The facts review/FIX-RULINGS.md (round 2c) fixes the ids of, each computed from the same
    sources as the projection and scaling facts it sits beside, and checked against them."""
    out = {}
    cap, spent = F["cost.cap"]["value"], F["cost.total_ledger"]["value"]
    out["d64.cost.cap_left"] = {       # added in round 2
        "value": round(cap - spent, 2), "unit": "$", "basis": "assumed",
        "source": "derived in data/build_d64.py: facts.json cost.cap - cost.total_ledger",
        "note": "what the D=64 programme's $500 cap had left after its own spend; assumed, as the"
                " ledger total rests on Salad's list price and the assumed tails"}
    src = "derived in data/build_d64.py (review/FIX-RULINGS.md, round 2c) from facts.json "
    t = F["proj.M2p16.tries_all_solved"]          # 2^x tries, ci = completion-time spread
    units = {k: 2 ** (t[k] - 40) for k in ("value", "ci_lo", "ci_hi")}   # tasks of 2^40 tries
    # the existing projection is unit price x the same tries: check that before using it
    one = F["proj.M2p16.usd_rented_tail"]
    u1 = F["proj.unit_usd_rented_tail"]["value"]
    for k in ("value", "ci_lo", "ci_hi"):
        close(u1 * units[k], one[k], 1e-6 * one["value"], f"proj.M2p16.usd_rented_tail {k}")
    u2 = F["b5.all.usd_per_2p40_all_rented_tail_k2"]["value"]
    out["d64.proj.M2p16.usd_rented_tail_2x"] = {
        "value": u2 * units["value"], "unit": "$", "basis": "projected",
        "ci_lo": u2 * units["ci_lo"], "ci_hi": u2 * units["ci_hi"],
        "source": src + "b5.all.usd_per_2p40_all_rented_tail_k2 x 2^(proj.M2p16.tries_all_solved"
                        " - 40)",
        "note": "every group solved at M = 2^16, machine time + two assumed tails per machine"
                " (twice the assumed Salad and Vast tails) at the main run's prices; interval ="
                " completion-time spread only, as for usd_rented_tail; Salad price and tails"
                " assumed"}
    for f in (90, 99):
        tf = F[f"proj.M2p16.tries_{f}pct_solved"]["value"]
        usd = u1 * 2 ** (tf - 40)
        close(usd, F[f"proj.M2p16.cost_frac_{f}pct_vs_all"]["value"] * one["value"],
              1e-6 * one["value"], f"usd_{f}pct against cost_frac x usd_rented_tail")
        out[f"d64.proj.M2p16.usd_{f}pct"] = {
            "value": usd, "unit": "$", "basis": "projected",
            "source": src + f"proj.unit_usd_rented_tail x 2^(proj.M2p16.tries_{f}pct_solved - 40)",
            "note": f"expected cost to solve {f}% of the 1,024 groups at M = 2^16, machine time +"
                    " one assumed tail, at the main run's price; the law's expectation, no"
                    " completion-time interval; Salad price and tails assumed"}
    ch = F["proj.M2p16.card_hours"]
    n115 = F["scale.n115.machines_alive"]["value"]
    close(ch["value"] / F["b5.all.machines_searching"]["value"],
          F["proj.M2p16.wall_hours_135"]["value"], 1e-6, "wall_hours_135 = card_hours / 135")
    out["d64.proj.M2p16.wall_hours_115"] = {
        "value": ch["value"] / n115, "unit": "h", "basis": "projected",
        "ci_lo": ch["ci_lo"] / n115, "ci_hi": ch["ci_hi"] / n115,
        "source": src + "proj.M2p16.card_hours / scale.n115.machines_alive",
        "note": "wall time to solve every group at M = 2^16 with 115 machines searching all the"
                " time (the main run's steady fleet), linear fleet; interval = completion-time"
                " spread"}
    for end, q in (("lo", "hi"), ("hi", "lo")):   # more replicas = the shorter wall time
        reps = X[f"p2.d64.quota_left_{q}"]["value"]
        out[f"d64.proj.M2p16.wall_hours_salad_{end}"] = {
            "value": ch["value"] / reps, "unit": "h", "basis": "projected",
            "source": src + f"proj.M2p16.card_hours / p2.d64.quota_left_{q} ({reps:.0f} Salad"
                            " replicas)",
            "note": f"wall time to solve every group at M = 2^16 on Salad alone with {reps:.0f}"
                    " replicas searching all the time, at the main run's per-card rate (both"
                    " providers); expectation only"}
    one_m = F["scale.n1.log2_per_machine"]["value"]
    for n in (4, 16, 62, 94, 115):
        lp = F[f"scale.n{n}.log2_per_machine"]["value"]
        out[f"d64.scale.per_machine_vs_one.n{n}"] = {
            "value": 2 ** (lp - one_m), "unit": "x", "basis": "derived",
            "n": F[f"scale.n{n}.log2_per_machine"].get("n"),
            "source": src + f"2^(scale.n{n}.log2_per_machine - scale.n1.log2_per_machine)",
            "note": f"speed per machine with about {n} machines searching against the one-machine"
                    " run (block 4, Salad, D=52, K = 2^22)"
                    + ("; the 115-machine fleet is the D=64 main run (K = 2^26, Salad and Vast),"
                       " so this also carries the 5080's 0.98 x at K = 2^26"
                       if n == 115 else "; same D and K, Salad and Vast against Salad alone"
                       if n in (62, 94) else "; same setup, Salad")}
    # Vast / Salad in the main run on the two bases the facts do not give as a ratio (D64-F14)
    for key, num_k, den_k, what in (
            ("rented", "b5.vast.usd_per_2p40_all_rented", "b5.salad.usd_per_2p40_all_rented",
             "machine time (all rented), both without tails"),
            ("tail_salad2x", "b5.vast.usd_per_2p40_all_rented_tail_k1",
             "b5.salad.usd_per_2p40_all_rented_tail_k2",
             "machine time + one assumed tail on Vast against two on Salad (Salad's assumed"
             " tail twice as long)")):
        out[f"d64.b5.vast_over_salad.{key}"] = {
            "value": F[num_k]["value"] / F[den_k]["value"], "unit": "x", "basis": "assumed",
            "source": src + f"{num_k} / {den_k}",
            "note": f"the D=64 main run, Vast's $ per 2^40 tries / Salad's on {what}; no interval"
                    " computed; Salad price and tails assumed"}
    # final round (critic-fable-final N2): the stop on the lab's meter that keeps the invoice
    # under the cap if Salad bills twice the assumed tail. The lab's accounting prices one
    # tail per machine (k1); at twice the Salad tail every metered dollar is billed k2 / k1.
    k1 = F["b5.all.usd_per_2p40_all_rented_tail_k1"]["value"]
    k2 = F["b5.all.usd_per_2p40_all_rented_tail_k2"]["value"]
    out["d64.proj.stop_on_lab_meter"] = {
        "value": cap * k1 / k2, "unit": "$", "basis": "derived",
        "source": src + "cost.cap x b5.all.usd_per_2p40_all_rented_tail_k1 /"
                        " b5.all.usd_per_2p40_all_rented_tail_k2",
        "note": "hard stop on the lab's accounting (which assumes one Salad tail per machine)"
                " that keeps the invoice under the $500 cap if Salad bills twice the assumed"
                " tail; assumes the main run's provider mix and machine lives, Salad's list"
                " price and Vast's 600 s tail; set it from the measured tail once Salad's bill"
                " is read"}
    # final round (critic-fable-final N1): the 16- to 94-machine fleets against one machine
    mid = [F[f"scale.per_machine_vs_one.n{n}"]["value"] if f"scale.per_machine_vs_one.n{n}" in F
           else out[f"d64.scale.per_machine_vs_one.n{n}"]["value"] for n in (16, 62, 94)]
    out["d64.scale.per_machine_vs_one.n16_to_n94"] = {
        "value": sum(mid) / len(mid), "unit": "x", "basis": "derived",
        "source": src + "mean of scale.per_machine_vs_one.n16, .n62, .n94",
        "note": f"the three fleets of 16 to 94 machines (D=52, K = 2^22), speed per machine /"
                f" the one-machine run's; each reads {min(mid):.3f} to {max(mid):.3f}"}
    out["d64.b5.vast.share_of_searching"] = {
        "value": F["b5.vast.machines_searching"]["value"]
        / F["b5.all.machines_searching"]["value"], "unit": "share", "basis": "measured",
        "source": src + "b5.vast.machines_searching / b5.all.machines_searching",
        "note": "share of the D=64 main run's searching machines that were Vast's"}
    # the RTX 3090's drop at 2^26 against the 24 earlier machines, as a share (rigor M5: the
    # "10-20%" in the text joined two point estimates; this is the one with a real interval)
    m = F["k.3090.machines.ratio_2p26_over_le2p24"]
    out["d64.k.3090.machines.drop_2p26_vs_le2p24"] = {
        "value": 1 - m["value"], "ci_lo": 1 - m["ci_hi"], "ci_hi": 1 - m["ci_lo"], "unit": "share",
        "basis": "derived", "n": m.get("n"),
        "source": src + "1 - k.3090.machines.ratio_2p26_over_le2p24 (interval reversed)",
        "note": "RTX 3090 speed lost at K = 2^26 against the 24 earlier 3090 machines (K 2^18 to"
                " 2^24); Welch, runs not independent"}
    # Vast / Salad per card, mean of the D=52 and D=64 hardware runs (D64-F8)
    for c in ("3090", "5080", "5090"):
        va = F[f"hw.{c}.vast.mean.usd_per_2p40_in_task"]["value"]
        sa = F[f"hw.{c}.salad.mean.usd_per_2p40_in_task"]["value"]
        out[f"d64.hw.{c}.vast_over_salad.in_task"] = {
            "value": va / sa, "unit": "x", "basis": "assumed",
            "source": src + f"hw.{c}.vast.mean.usd_per_2p40_in_task /"
                            f" hw.{c}.salad.mean.usd_per_2p40_in_task",
            "note": f"RTX {c}: Vast's $ per 2^40 tries while searching / Salad's, each the mean of"
                    " a D=52 and a D=64 run of three machines; Salad price assumed"}
    return out


def round2c_ds_facts(F, ds_out):
    """Facts read off a figure view, checked against the facts they extend."""
    rows = ds_out["d64_rate_ratio_k"]["rows"]
    r = next(r for r in rows if r[0] == "RTX 5080" and r[1] == 26)
    f = F["k.5080.ratio_2p26_over_2p22.block3"]
    close(r[3], f["value"], 5e-3, "5080 crude interval row against its fact")
    return {"d64.k.5080.ratio_2p26_over_2p22.block3_crude": {
        "value": f["value"], "unit": "x", "basis": "derived", "n": f.get("n"),
        "ci_lo": r[4], "ci_hi": r[5],
        "source": "derived in data/build_d64.py (review/FIX-RULINGS.md, round 2c) from"
                  " d64_rate_vs_k (block3/setups.csv)",
        "note": "RTX 5080 speed at K = 2^26 / at 2^22, block 3, three Salad machines each; the"
                " interval runs from the low end of one 95% bootstrap interval to the high end of"
                " the other (the crude method of k.3090.ratio_2p26_over_2p22), wider than a proper"
                " interval"}}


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
    other = {}
    for p in (EN_FACTS, P2_FACTS):   # read only: the D=56 rows of D64-F5
        other.update(load_json(p))
    en_data = load_json(EN_DATA)
    extra = round2c_facts(facts, other)          # new d64.* facts the figures also read
    ff = dict(facts, **{k[len("d64."):]: v for k, v in extra.items()})
    datasets = build_datasets(rd, ff, other, en_data)
    extra.update(round2c_ds_facts(ff, datasets))
    ff.update({k[len("d64."):]: v for k, v in extra.items()})
    dump(HERE / "d64.json", datasets)
    dump(HERE / "d64-figures.json", build_figures(ff, other, datasets))
    dump(HERE / "d64-facts.json", build_facts(facts, datasets, extra))
    dump(HERE / "d64-runs.json", build_runs(rd))


if __name__ == "__main__":
    main()
