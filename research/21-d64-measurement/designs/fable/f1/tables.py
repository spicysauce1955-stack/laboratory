"""Tables generated from data. Each returns the inner HTML of a <table> (thead + tbody)."""
from __future__ import annotations

import math
import re

import facts
from core import fx, fmt, ci, pow2, _n
from facts import F, FACTS, V, WT

R12_NAMES = {"run1": "Run 1", "run5": "Run 5", "R1": "R1", "run3": "Run 3", "P1-D56": "P1", "scale": "Scale",
             "D1": "D1", "D2": "D2", "D3": "D3", "D4": "D4", "D5": "D5"}
R12_FLEET = {
    "run1": "12 × RTX 4080 asked, Vast", "run5": "12 × RTX 5080, Vast", "R1": "14 × RTX 5080, Vast",
    "run3": "30 × RTX 5080 asked, Vast + Salad", "P1-D56": "26 × RTX 5080 asked, Vast + Salad",
    "scale": "32 × RTX 5080, Salad", "D1": "40 × RTX 5080, Salad + Vast (bids, unverified)",
    "D2": "48 × RTX 5080, Salad + Vast (bids, unverified)", "D3": "16 × RTX 5090, Vast bids only",
    "D4": "Optimise mode, ≤ 48 Salad, RTX 3090/5080/5090/4090",
    "D5": "As D4",
}
R12_KERNEL = {"run1": "mont32", "run5": "mont32", "R1": "mont32", "run3": "mont32", "P1-D56": "eo", "scale": "eo",
              "D1": "eo", "D2": "shoup", "D3": "shoup", "D4": "shoup; eo on 3090", "D5": "shoup + key-check schedules"}


def th(cells, cls=None):
    out = "<tr>"
    for c in cells:
        if isinstance(c, tuple):
            out += f'<th class="{c[1]}">{c[0]}</th>'
        else:
            out += f"<th>{c}</th>"
    return out + "</tr>"


def tr(cells):
    out = "<tr>"
    for c in cells:
        if isinstance(c, tuple):
            out += f'<td class="{c[1]}">{c[0]}</td>'
        else:
            out += f'<td class="n">{c}</td>'
    return out + "</tr>"


def L(s):
    return (s, "l")


def runs12(which):
    head = th([L("Run"), "D", L("Mode"), L("Fleet asked"), "Rented (dead)", L("Kernel"), "Goal clock, min",
               "Tries searched, 2<sup><i>x</i></sup>", "Tries / E[<i>W</i>]", "Mean rate, 2<sup><i>x</i></sup> tries/s", "Machine $", "Accounted $"])
    body = ""
    for run in which:
        p = f"r12.{run}."
        est = V(p + "tries_estimated_share") == 1
        tw = fx(p + "tries_over_EW", "2") if isinstance(V(p + "tries_over_EW"), float) else "—"
        if run == "run1":
            tw = fmt(V("r12.run1.tries_searched_mid") / V("r12.run1.expected_tries_EW"), "2")
        mark = "&#8239;†" if est else ""
        body += tr([L(R12_NAMES[run]), fx(p + "D", "i"), L(fx(p + "mode", "raw")), L(R12_FLEET[run]),
                    fx(p + "machines_rented", "i") + " (" + fx(p + "dead_launches", "i") + ")", L(R12_KERNEL[run]),
                    fx(p + "goal_clock_min", "1"), fx(p + "tries_searched_mid", "lt") + mark, tw + mark,
                    fx(p + "agg_rate_G_per_s_goal_clock", "lg") + mark, fx(p + "machine_usd", "2"),
                    fx(p + "accounted_usd", "2")])
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


def probes():
    cards = [("RTX 5080", "Salad"), ("RTX 3090", "Salad"), ("RTX 5090", "Salad"), ("RTX 4070 Ti", "Vast"),
             ("RTX 5090", "Vast"), ("RTX 3080", "Vast"), ("RTX 4090", "Vast"), ("RTX 3090", "Vast"),
             ("RTX 5060 Ti", "Vast"), ("RTX 4070 Ti Super", "Vast"), ("RTX 5070 Ti", "Vast")]
    head = th([L("Card"), L("Provider"), "$/h", "Rate, 2<sup><i>x</i></sup> tries/s", "$ per 2<sup>40</sup> tries", "Boot, s"])
    rows = []
    for i, (c, v) in enumerate(cards):
        dph, g = V(f"rp.hp.{i}.dph"), V(f"rp.hp.{i}.rate")
        cost = dph / 3600.0 / (g * 1e9) * 2.0**40
        F(f"my.hp.{i}.cost", cost, "USD per 2^40 tries", "derived",
          f"tables.py: rp.hp.{i}.dph / 3600 / (rp.hp.{i}.rate x 1e9) x 2^40 (probe rate, machine time only)")
        rows.append((cost, tr([L(c), L(v + (" (list price)" if v == "Salad" else "")), fx(f"rp.hp.{i}.dph", "3"),
                               fx(f"rp.hp.{i}.rate", "lg"), fx(f"my.hp.{i}.cost", "3"), fx(f"rp.hp.{i}.boot", "i")])))
    rows.sort(key=lambda x: x[0])
    return "<thead>" + head + "</thead><tbody>" + "".join(r for _, r in rows) + "</tbody>"


def kernel_table(rows):
    head = th([L("Change"), L("Card"), "Gain, %", "Lowest to highest probe, %"])
    body, last = "", None
    ids = {"eo against mont32": "pf.kernel.eo_vs_mont32.", "shoup against eo": "pf.kernel.shoup_vs_eo."}
    names = {"eo against mont32": "<code>eo</code> against <code>mont32</code>", "shoup against eo": "<code>shoup</code> against <code>eo</code>",
             "Key-check schedule, on shoup": "Key-check schedule against plain, on <code>shoup</code>"}
    lk = {"RTX 3090": "pf.kernel.shoup+pipe_csb_fence_vs_shoup+plain.RTX3090",
          "RTX 4090": "pf.kernel.shoup+pipe_fence_vs_shoup+plain.RTX4090",
          "RTX 5080": "pf.kernel.shoup+pipe_vs_shoup+plain.RTX5080"}
    for r in rows:
        fid = ids[r["group"]] + r["card"].replace(" ", "") if r["group"] in ids else lk[r["card"]]
        g = names[r["group"]] if r["group"] != last else ""
        last = r["group"]
        rng = ci(fid, "1") if FACTS[fid].get("lo") is not None and FACTS[fid]["lo"] != FACTS[fid]["hi"] else "one probe"
        body += tr([L(g), L(r["card"] + (f" ({r['note']})" if r["note"] else "")), fx(fid, "1"), rng])
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


def machine_time():
    head = th([L("Run"), "Machine-hours", "Searching before the goal", "Boot", "Idle or start-up", "Restart or unaccounted",
               "After the goal", "Tail $", "Tail share of accounted $"])
    body = ""
    for run in ("P1-D56", "D2", "D4", "D5"):
        p = f"r12.{run}."
        tot = V(p + "machine_h_total")
        cells = [L(R12_NAMES[run]), fx(p + "machine_h_total", "1")]
        for col in ("machine_h_searching_pre_goal", "machine_h_boot", "machine_h_idle_pre_goal",
                    "machine_h_restart_uncertain", "machine_h_post_goal"):
            fid = f"my.share.{run}.{col}"
            F(fid, V(p + col) / tot, "fraction of machine-hours", "derived", f"tables.py: r12.{run}.{col} / r12.{run}.machine_h_total")
            cells.append(fx(fid, "pct1"))
        fid = f"my.tailshare.{run}"
        F(fid, V(p + "tail_usd") / V(p + "accounted_usd"), "fraction", "assumed", f"tables.py: r12.{run}.tail_usd / r12.{run}.accounted_usd")
        cells += [fx(p + "tail_usd", "2"), fx(fid, "pct0")]
        body += tr(cells)
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


def attribution():
    comps = ["P1-D56->D2", "D2->D4", "D4->D5"]
    head = th([L("Factor (ratio, earlier run over later run)"), "P1 → D2", "D2 → D4", "D4 → D5"])
    rows = [("Run time on the goal clock, total", "run.TOTAL"), ("Tries needed (chance, plus any lost work)", "run.tries_needed"),
            ("Machines rented, time-averaged", "run.machines_rented"),
            ("Share of rented time spent searching", "run.share_of_rented_time_searching"),
            ("Per-card rate at fixed mix (kernel, hosts)", "run.per-card_rate_at_fixed_mix"),
            ("Card and provider mix of searching time", "run.card-vendor_mix_of_searching_time"),
            ("Machine $, total", "machine.TOTAL"), ("of which tries needed", "machine.tries_needed"),
            ("of which billed $/h", "machine.billed_$-h"), ("of which per-card rate", "machine.per-card_rate"),
            ("of which searched share of billed time", "machine.searched_share_of_billed_time")]
    body = ""
    for label, key in rows:
        cls = "l tot" if "total" in label else "l"
        body += tr([(label, cls)] + [fx(f"pf.attr.{c}.{key}", "2") for c in comps])
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


def card_value(cv):
    head = th([L("Card, provider"), L("Kernel"), L("Run"), "Machines with a rate / rented", "Rate, 2<sup><i>x</i></sup> tries/s (95%)",
               "$/h", "In-task", "All rented time", "+ assumed tail", "Median life, h"],)
    sub = ('<tr class="grp"><th colspan="6"></th><th colspan="3" class="span">$ per 2<sup>40</sup> tries</th><th></th></tr>')
    rows = []
    for r in cv:
        key = f"cv.{r['run']}.{r['provider']}.{r['card'].replace(' ', '')}"
        src = f"handoff-2026-12-22/facts/perf/data/card_value.csv row {r['run']}/{r['provider']}/{r['card']}"
        for col in ("machines_rented", "machines_with_rate", "rate_G_median_over_machines", "rate_G_median_lo95",
                    "rate_G_median_hi95", "dph_median", "usd_per_1e12_in_task", "usd_per_1e12_in_task_lo95",
                    "usd_per_1e12_in_task_hi95", "usd_per_1e12_machine_tail0", "usd_per_1e12_machine_tail1", "life_h_median"):
            F(f"{key}.{col}", float(r[col]), "", "assumed" if (("usd" in col or col.startswith("dph")) and (r["provider"] == "salad" or "tail1" in col)) else "derived", src + " column " + col)
        if r["run"] not in ("P1-D56", "D2", "D4", "D5"):
            continue
        kern = r["kernel"].replace("+plain", "").replace("+", " + ")
        rows.append((float(r["usd_per_1e12_in_task"]), tr([
            L(f"{r['card']}, {r['provider'].capitalize()}"), L(kern), L(R12_NAMES[r["run"]]),
            fx(key + ".machines_with_rate", "i") + " / " + fx(key + ".machines_rented", "i"),
            fx(key + ".rate_G_median_over_machines", "lg") + " (" + fx(key + ".rate_G_median_lo95", "lg") + " to " +
            fx(key + ".rate_G_median_hi95", "lg") + ")",
            fx(key + ".dph_median", "3"),
            fx(key + ".usd_per_1e12_in_task", "c") + " (" + fx(key + ".usd_per_1e12_in_task_lo95", "c") + " to " + fx(key + ".usd_per_1e12_in_task_hi95", "c") + ")",
            fx(key + ".usd_per_1e12_machine_tail0", "c"), fx(key + ".usd_per_1e12_machine_tail1", "c"),
            fx(key + ".life_h_median", "1")])))
    rows.sort(key=lambda x: x[0])
    return "<thead>" + sub + head + "</thead><tbody>" + "".join(r for _, r in rows) + "</tbody>"


def hw4():
    sub = '<tr class="grp"><th colspan="2"></th><th></th><th colspan="2" class="span">Rate, 2<sup>x</sup> tries/s</th><th colspan="2" class="span">In-task $ per 2<sup>40</sup> tries</th><th colspan="2" class="span">Rented + tail, $ per 2<sup>40</sup></th></tr>'
    head = th([L("Card"), L("Provider"), "$/h", "D = 52 run", "D = 64 run", "D = 52 run", "D = 64 run", "D = 52 run", "D = 64 run"])
    body = ""
    for card in ("3090", "4090", "5080", "5090"):
        for prov in ("salad", "vast"):
            b = f"d64.hw.{card}.{prov}"
            if b + ".D64.rate" not in FACTS:
                body += f'<tr><td class="l">RTX {card}</td><td class="l">{prov.capitalize()}</td><td class="l" colspan="7">No supply: both runs rented nothing in 10 min and were cancelled at $0</td></tr>'
                continue
            dph = fx(b + ".D64.dph", "3") + ("<sup>a</sup>" if prov == "salad" else "")
            if prov == "vast" and abs(V(b + ".D64.dph") - V(b + ".D52.dph")) > 0.0005:
                dph = fx(b + ".D52.dph", "3") + ", " + fx(b + ".D64.dph", "3")
            body += tr([L("RTX " + card), L(prov.capitalize()), dph,
                        fx(b + ".D52.rate", "2"), fx(b + ".D64.rate", "2"),
                        fx(b + ".D52.usd_per_2p40_in_task", "3"), fx(b + ".D64.usd_per_2p40_in_task", "3"),
                        fx(b + ".D52.usd_per_2p40_all_rented_tail", "3"), fx(b + ".D64.usd_per_2p40_all_rented_tail", "3")])
    return "<thead>" + sub + head + "</thead><tbody>" + body + "</tbody>"


def b5prov():
    head = th([L("Quantity"), "Salad", "Vast", "Both"])
    def row(label, key, f, with_ci=True, kinds=("", "", "")):
        cells = [L(label)]
        for p in ("salad", "vast", "all"):
            fid = f"d64.b5.{p}.{key}"
            s = fx(fid, f)
            if with_ci and FACTS[fid].get("lo") is not None and FACTS[fid]["lo"] != FACTS[fid]["hi"]:
                s += " (" + ci(fid, f) + ")"
            cells.append(s)
        return tr(cells)
    body = row("Machines rented", "machines_rented", "i", False)
    body += row("Machines that searched", "machines_searching", "i", False)
    body += row("of which Vast bid rentals", "machines_bid", "i", False)
    body += row("Median machine life, min", "life_min_median", "0", False)
    body += row("Median rate, log<sub>2</sub> tries/s", "rate", "2")
    body += row("Tries, log<sub>2</sub>", "log2_tries", "2", False)
    body += row("Matches observed", "matches_observed", "i", False)
    body += row("Matches observed / expected", "match_ratio", "3")
    body += row("In-task, $ per 2<sup>40</sup> tries", "usd_per_2p40_in_task", "3")
    body += row("All rented time, no tail", "usd_per_2p40_all_rented", "3")
    body += row("All rented time + one assumed tail", "usd_per_2p40_all_rented_tail_k1", "3")
    body += row("All rented time + two assumed tails", "usd_per_2p40_all_rented_tail_k2", "3")
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


def ksweep_table():
    head = th([L("Card"), L("<i>N</i> × <i>M</i>"), "<i>K</i>, 2<sup><i>x</i></sup>", "Rate, log<sub>2</sub> tries/s (95%, 3 machines)",
               "In-task $ per 2<sup>40</sup>", "Matches observed", "Observed / expected (95%)"])
    body = ""
    spec = [("5080", 18, 1024), ("5080", 20, 1024), ("5080", 22, 1024), ("5080", 24, 1024), ("5080", 26, 1024),
            ("5080", 22, 64), ("5080", 22, 16384),
            ("3090", 18, 1024), ("3090", 20, 1024), ("3090", 22, 1024), ("3090", 24, 1024), ("3090", 26, 1024),
            ("5090", 22, 1024), ("5090", 24, 1024)]
    last = None
    for card, k, n in spec:
        b = f"d64.k.{card}.K{k}.N{n}"
        nm = f"2<sup>{int(math.log2(n))}</sup> × 2<sup>{k - int(math.log2(n))}</sup>"
        body += tr([L("RTX " + card if card != last else ""), L(nm), str(k), fx(b + ".rate", "2") + " (" + ci(b + ".rate", "2") + ")",
                    fx(b + ".usd_per_2p40_in_task", "3"), fx(b + ".match_ratio", "i", "n"),
                    fx(b + ".match_ratio", "3") + " (" + ci(b + ".match_ratio", "3") + ")"])
        last = card
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


def scaling_table(prog):
    runs = {1: "6dfe66", 4: "ac29f4", 16: "a71c6a", 62: "c0e1d6", 94: "61816f", 115: "6d3cc4"}
    asked = {1: 1, 4: 4, 16: 16, 62: 64, 94: 165, 115: 165}
    by = {p["s6"]: p for p in prog}
    sub = '<tr class="grp"><th colspan="4"></th><th colspan="3" class="span">Rate, log<sub>2</sub> tries/s</th><th colspan="2" class="span">Scheduled tick, s</th><th colspan="3" class="span">Median latency, s</th></tr>'
    head = th([L("Run"), "Asked", "Rented", "Alive (median)", "Aggregate", "Per machine", "Efficiency", "p50", "p95",
               "Up", "Down", "Live pass"])
    body = ""
    for n in (1, 4, 16, 62, 94, 115):
        b = f"d64.scale.n{n}"
        p = by[runs[n]]
        eff = fx(b + ".efficiency", "3") + ("&#8239;†" if FACTS[b + ".efficiency"]["kind"] == "estimated" else "")
        body += tr([L(("Block 5, " if n == 115 else "") + runs[n]), str(asked[n]), fx(f"r4.{runs[n]}.rented", "i"),
                    fx(b + ".machines_alive", "i"), fx(b + ".log2_aggregate", "2"), fx(b + ".log2_per_machine", "2"), eff,
                    fx(b + ".tick_s_p50_scheduled", "1"), fx(b + ".tick_s_p95_scheduled", "1"),
                    fx(b + ".up_s_p50", "1"), fx(b + ".down_s_p50", "1"), fx(b + ".pass_s_p50", "2")])
    return "<thead>" + sub + head + "</thead><tbody>" + body + "</tbody>"


def projection():
    head = th([L("D = 64, N = 2<sup>10</sup> equal groups"), "M = 2<sup>12</sup> (K = 2<sup>22</sup>)", "M = 2<sup>16</sup> (K = 2<sup>26</sup>)"])
    def row(label, key, f, with_ci=True):
        cells = [L(label)]
        for m in ("M2p12", "M2p16"):
            fid = f"d64.proj.{m}.{key}"
            s = fx(fid, f)
            if with_ci and FACTS[fid].get("lo") is not None:
                s += " (" + ci(fid, f) + ")"
            cells.append(s)
        return tr(cells)
    body = row("Tries to solve every group, log<sub>2</sub> (central 95% of the random completion)", "tries_all_solved", "2")
    body += row("Median, log<sub>2</sub> tries", "tries_median_all_solved", "2", False)
    body += row("Tries for 50% of groups, log<sub>2</sub>", "tries_50pct_solved", "2", False)
    body += row("Tries for 90% of groups, log<sub>2</sub>", "tries_90pct_solved", "2", False)
    body += row("Tries for 99% of groups, log<sub>2</sub>", "tries_99pct_solved", "2", False)
    body += row("Card-hours, RTX 5080", "card_hours", "i")
    body += row("Wall time at 135 cards, h", "wall_hours_135", "1")
    body += row("Cost, in-task basis, $", "usd_in_task", "i")
    body += row("Cost, all rented time + one tail, $", "usd_rented_tail", "i")
    body += row("Salad only, in-task basis, $", "usd_in_task_salad", "i")
    body += row("Salad only, all rented time + one tail, $", "usd_rented_tail_salad", "i")
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


def b5_checkpoints():
    head = th([L("Quantity"), "At 26 min", "At 52 min", "At 78 min", "At the end (104 min)"])
    def cells(kind):
        out = []
        for mm, q in ((26, "at25"), (52, "at50"), (78, "at75"), (104, "at100")):
            if kind == "mo":
                out.append(fx(f"d64.b5.matches_t.min{mm}.observed", "i"))
            elif kind == "me":
                out.append(fx(f"d64.b5.matches_t.min{mm}.expected", "1") + " (" + ci(f"d64.b5.matches_t.min{mm}.expected", "i") + ")")
            elif kind == "so":
                out.append(fx(f"d64.b5.solved_t.{q}.observed", "i"))
            elif kind == "se":
                out.append(fx(f"d64.b5.solved_t.{q}.expected", "1") + " (" + ci(f"d64.b5.solved_t.{q}.expected", "0") + ")")
            elif kind == "sz":
                out.append("+" + fx(f"d64.b5.solved_t.{q}.z", "2"))
        return out
    body = tr([L("Matches, observed")] + cells("mo"))
    body += tr([L("Matches, expected (95% band)")] + cells("me"))
    body += tr([L("Solved groups, observed")] + cells("so"))
    body += tr([L("Solved groups, expected (95% band)")] + cells("se"))
    body += tr([L("Solved groups, deviation in standard deviations")] + cells("sz"))
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


# ---------------------------------------------------------------- registers
def register12(rs):
    head = th([L("Label"), L("Run id"), L("First publish (UTC)"), "D", L("Mode"), L("Table"), L("Task size × count"), "Budget, $",
               "Verified tasks", "Solved groups"])
    tasks = {"run1": "2<sup>38</sup> × 400", "run5": "2<sup>39</sup> × 700", "R1": "2<sup>39</sup> × 50", "run3": "2<sup>39</sup> × 100",
             "P1-D56": "2<sup>40</sup> × 300", "scale": "2<sup>39</sup> × 100", "D1": "2<sup>39</sup> × 150", "D2": "2<sup>40</sup> × 400",
             "D3": "2<sup>40</sup> × 100", "D4": "2<sup>40</sup> × 280", "D5": "2<sup>40</sup> × 280"}
    budget = {"run1": 10, "run5": 35, "R1": 5, "run3": 8, "P1-D56": 25, "scale": 8, "D1": 10, "D2": 25, "D3": 5, "D4": 35, "D5": 30}
    body = ""
    for r in rs:
        run = r["run"]
        F(f"sp.budget.{run}", budget[run], "USD", "measured", "research/20-live-tasks/spend.md, the run's row, Budget column")
        body += tr([L(R12_NAMES[run]), (fx(f"r12.{run}.run_id", "raw"), "l id"), L(r["v0_utc"][5:16].replace("T", " ")),
                    fx(f"r12.{run}.D", "i"), L(r["mode"]), L("1,024 groups of 3,072–5,120 keys"), L(tasks[run]),
                    fx(f"sp.budget.{run}", "i"), fx(f"r12.{run}.tasks_verified", "i"), fx(f"r12.{run}.groups_solved", "i")])
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"



# Corrections to the keyword parse of spend.md, each read off the ledger row or the probe reports.
OVERRIDE = {
    "e0e72a": {"kind": "GPU probe"},
    "b52a9e": {"status": "cancelled (boot defect)", "usd": None},
    "26824c": {"kind": "Tiny live run, D=40"},
    "0d130f": {"status": "cancelled (no stock)"},
    "f62f14": {"status": "cancelled (never placed)"},
    "5aa726": {"status": "not stated"},
    "bbc7a0": {"prov": "Vast", "status": "completed"},
    "35cfa4": {"status": "cancelled (never placed)"},
    "f001c3": {"status": "cancelled (kernel hang)", "prov": "Vast"},
    "226fd6": {"status": "cancelled (kernel hang)", "prov": "Vast"},
    "089678": {"card": "5090", "prov": "Salad", "status": "cancelled (no stock)"},
    "3c81fe": {"card": "4070 Ti", "prov": "Salad", "status": "cancelled (no stock)"},
    "bedcec": {"status": "cancelled (no stock)"},
    "b987ba": {"card": "4070 Ti", "status": "cancelled (no stock)"},
    "18923e": {"card": "4070 Ti Super", "status": "cancelled (no stock)"},
    "ad1870": {"prov": "Vast", "kind": "Boot hand-off validation, D=40"},
    "685efd": {"prov": "RunPod", "kind": "Boot hand-off validation, D=40"},
    "8d6663": {"prov": "Vast"},
    "af7eff": {"kind": "Tiny live run, D=40"},
    "f2c144": {"status": "cancelled (no stock)"},
    "47caae": {"status": "cancelled (no stock)"},
    "93432e": {"status": "cancelled (no credits)"},
    "1fe798": {"prov": "Vast"}, "35e8f3": {"prov": "Vast"}, "39c2d2": {"prov": "Vast"},
    "7c8efe": {"prov": "Vast"}, "582651": {"prov": "Vast"}, "b7e872": {"prov": "Vast"},
}

def parse_spend():
    """Rows of spend.md that are not the eleven end-to-end runs: probes, tiny live runs, validation runs."""
    p = WT / "measure/research/20-live-tasks/spend.md"
    main = {"46f3a2", "eccb63", "4d5868", "265d20", "dcc264", "dacfb4", "f9f1d7", "f5e513", "3967d2", "20e3bf", "78a1a8"}
    out, seen = [], set()
    phase = 1
    for line in open(p):
        if line.startswith("## Phase 2"):
            phase = 2
        if not line.startswith("| 2026"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 5:
            continue
        when, what, rid, budget, spent = cells[0], cells[1], cells[2], cells[3], cells[4]
        ids = re.findall(r"\d{8}-\d{6}-[0-9a-f]{6}", rid)
        if not ids or any(i[-6:] in main for i in ids):
            continue
        whole = " ".join(cells)
        low = what.lower()
        if "hw-probe" in low:
            kind = "Hardware probe"
        elif "lookup round" in low:
            kind = "Key-check probe"
        elif "kernel" in low:
            kind = "Kernel probe"
        elif "vendor-vast" in low:
            kind = "Vast validation, D=40"
        elif "vendor-salad" in low or "b1 fix" in low:
            kind = "Salad validation, D=40"
        elif "run 0" in low or "rotate r0" in low or "tiny live" in low or "salad boot fix" in low:
            kind = "Tiny live run, D=40"
        elif "probe" in low:
            kind = "GPU probe"
        else:
            kind = "Other"
        card = re.search(r"RTX ?\d{4}|\b[345]0[6789]0 ?Ti ?S?(?:uper)?|\b4070S Ti|\b4070TiS|\b[345]0[6789]0\b", what)
        cardtxt = card.group(0) if card else ""
        cardtxt = cardtxt.replace("RTX", "").strip().replace("4070TiS", "4070 Ti Super").replace("4070S Ti", "4070 Ti Super")
        prov = [v for v in ("Vast", "RunPod", "Salad") if v.lower() in low]
        if re.search(r"CANCELLED|cancelled", what):
            status = "cancelled"
        elif "FAILED" in whole:
            status = "failed"
        else:
            status = "completed"
        sp = re.sub(r"[^0-9.]", "", spent.replace("~", "")) if re.search(r"\d", spent) else ""
        for i in ids:
            if i in seen:
                continue
            seen.add(i)
            usd = float(sp) if sp else None
            if len(ids) > 1 and usd:
                usd = None
            ov = OVERRIDE.get(i[-6:], {})
            kind, cardtxt_i, prov_i, status_i = ov.get("kind", kind), ov.get("card", cardtxt), ov.get("prov", "/".join(prov)), ov.get("status", status)
            if "usd" in ov:
                usd = ov["usd"]
            out.append({"phase": phase, "when": when[5:], "kind": kind, "card": cardtxt_i, "prov": prov_i, "id": i,
                        "status": status_i, "usd": usd, "raw": spent})
        continue
    return out


def register_small(rows):
    head = th([L("Phase"), L("Launched (UTC)"), L("Kind"), L("Card"), L("Provider"), L("Run id"), L("Outcome"), "Spent, $"])
    body = ""
    for r in rows:
        if r["usd"] is not None:
            fid = "sp." + r["id"]
            F(fid, r["usd"], "USD", "assumed", "research/20-live-tasks/spend.md row with run id " + r["id"] + " (lab accounting)")
            usd = fx(fid, "3")
        else:
            usd = "—" if not re.search(r"\d", r["raw"]) else "in a shared row"
        when = r["when"][3:5] + " Dec " + r["when"][6:]
        body += tr([L(str(r["phase"])), L(when), L(r["kind"].replace("D=40", "D&nbsp;=&nbsp;40")), L(("RTX " + r["card"]) if r["card"] else ""), L(r["prov"]), (r["id"], "l id"), L(r["status"]),
                    (usd, "n")])
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


def register3(it2):
    head = th([L("Run"), L("Run id"), L("Launched (UTC), 22 Dec"), L("Fleet"), "key_seed", "K, keys", "Budget, $", "Accounted $",
               "Run clock, min"])
    body = ""
    for k in ("E1", "E2", "E3", "E4"):
        r = it2[k]
        body += tr([L(k), (r["id"], "l id"), L(r["launched"]), L(r["fleet"]), fx(f"it2.{k}.seed", "i"), fx(f"it2.{k}.K", "i"),
                    fx(f"it2.{k}.budget", "i"), fx(f"it2.{k}.usd", "2"), fx(f"it2.{k}.minutes", "1")])
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"


def register4(prog):
    head = th([L("Block"), L("Run id"), L("Launched"), "D", "<i>N</i>", "<i>M</i>", L("Card"), L("Providers"), "Key seed", "Task, 2<sup><i>x</i></sup> tries", "Stop: matches or s",
               "Machines asked / rented / searched", "Tries, 2<sup><i>x</i></sup>", "Matches obs.", "Matches exp.", "Obs./exp. (95%)", "Rescaling P", "Budget, $", "Accounted $"])
    body = ""
    order = {"3": 1, "2": 2, "4": 3, "5": 4}
    def key(p):
        return (0 if p["s6"] == "4879c1" else order[p["block"]], p["at"])
    for p in sorted(prog, key=key):
        s6 = p["s6"]
        M = f"{p['Mlo']:,}" if p["Mlo"] == p["Mhi"] else f"{p['Mlo']:,}–{p['Mhi']:,}"
        blk = p["block"] + (" (smoke)" if s6 == "4879c1" else "")
        base = [L(blk), (p["run"], "l id"), L(p["at"]), fx(f"r4.{s6}.D", "i"), fx(f"r4.{s6}.N", "i"), M,
                L(p["card"]), L(p["providers"].replace(",", " + ").replace("salad", "Salad").replace("vast", "Vast")),
                fx(f"r4.{s6}.key_seed", "raw"), f"{p['work_log2']:.0f}",
                (fx(f"r4.{s6}.target", "i") + " or " if p["target"] < 10**8 else "") + fx(f"r4.{s6}.max_s", "i")]
        if p.get("ratio") is None:
            body += ("<tr>" + "".join(f'<td class="{c[1]}">{c[0]}</td>' if isinstance(c, tuple) else f'<td class="n">{c}</td>' for c in base)
                     + f'<td class="n">{fx(f"r4.{s6}.asked", "i")} / 0 / 0</td>'
                     + '<td class="l" colspan="5">Cancelled: rented nothing after 10 min</td>'
                     + f'<td class="n">{fx(f"r4.{s6}.budget", "1")}</td><td class="n">0.00</td></tr>')
            continue
        few = p["obs"] < 30
        ratio = "—" if few else fx(f"r4.{s6}.ratio", "3") + " (" + ci(f"r4.{s6}.ratio", "3") + ")"
        rp = "—" if p["resc_p"] is None else fx(f"r4.{s6}.resc_p", "2")
        body += tr(base + [fx(f"r4.{s6}.asked", "i") + " / " + fx(f"r4.{s6}.rented", "i") + " / " + fx(f"r4.{s6}.searching", "i"), fx(f"r4.{s6}.log2T", "2"),
                           fx(f"r4.{s6}.obs", "i"), fx(f"r4.{s6}.exp", "1"), ratio, rp, fx(f"r4.{s6}.budget", "1"),
                           fx(f"r4.{s6}.usd", "2")])
    return "<thead>" + head + "</thead><tbody>" + body + "</tbody>"
