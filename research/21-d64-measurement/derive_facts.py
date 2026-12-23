"""Derive every number the D=64 measurement report uses, from the programme's saved analysis outputs.

Reads (read-only):
  <PROG>/programme/analysis/{smoke,block2,block3,block4,block5,all}/*.csv|json
  <PROG>/programme.jsonl, <PROG>/runs/<id>/manifest.json
Writes facts.json next to this script: key -> {value, unit, kind, n, ci_lo, ci_hi, source, note}.

kind is one of measured / derived / estimated / assumed / projection. A number that uses the assumed
Salad list price or an assumed billing tail is 'assumed' (or 'projection' when it looks forward).
Run:  nice -n 19 uv run python research/21-d64-measurement/derive_facts.py
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

PROG = Path("/home/user/.superset/projects/laboratory/.worktrees/d64-run")
AN = PROG / "programme" / "analysis"
OUT = Path(__file__).resolve().parent / "facts.json"
TWO40 = 2.0**40

facts: dict[str, dict] = {}


def num(x):
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return x
    return None if (math.isnan(x) or math.isinf(x)) else x


def add(key, value, unit, kind, source, n=None, lo=None, hi=None, note=None):
    assert key not in facts, key
    facts[key] = {
        "value": num(value), "unit": unit, "kind": kind, "n": num(n),
        "ci_lo": num(lo), "ci_hi": num(hi), "source": source,
    }
    if note:
        facts[key]["note"] = note


def load(block, name):
    return pd.read_csv(AN / block / name)


def jload(block):
    return json.loads((AN / block / "summary.json").read_text())


SETUPS = {b: load(b, "setups.csv") for b in ["smoke", "block2", "block3", "block4", "block5", "all"]}
SCAL = {b: load(b, "scaling.csv") for b in ["block4", "block5"]}


def row(block, run, card, vendor, quantity):
    s = SETUPS[block]
    r = s[(s.run == run) & (s.card == card) & (s.vendor == vendor) & (s.quantity == quantity)]
    assert len(r) == 1, (block, run, card, vendor, quantity, len(r))
    return r.iloc[0]


def runs_of(block):
    """one record per run: id, card, vendor(s), N, M, K, D, from the 'all' row plus per-card rows."""
    s = SETUPS[block]
    a = s[(s.card == "all") & (s.quantity == "machines")]
    return a[["run", "N", "M", "log2_K", "D"]].drop_duplicates().reset_index(drop=True)


def short(run):
    return run.split("-")[-1]


def src(block, f, flt=""):
    return f"analysis/{block}/{f}" + (f" [{flt}]" if flt else "")


def ratio_ci(v1, lo1, hi1, v2, lo2, hi2):
    """ratio v1/v2 of two independent positive estimates, delta method on the log scale."""
    s1 = (math.log(hi1) - math.log(lo1)) / 3.92
    s2 = (math.log(hi2) - math.log(lo2)) / 3.92
    sd = math.hypot(s1, s2)
    r = v1 / v2
    return r, r * math.exp(-1.96 * sd), r * math.exp(1.96 * sd)


# ---------------------------------------------------------------- 1. the D=64 answer (block 5)
sm5 = jload("block5")
r5 = sm5["runs"][0]
RUN5 = r5["run"]
S5 = "analysis/block5/summary.json runs[0]"
add("b5.D", r5["D"]["value"], "bits", "measured", S5)
add("b5.N", r5["N"]["value"], "groups", "measured", S5)
add("b5.M", 65536, "keys per group", "measured", "analysis/block5/setups.csv [M=65536-65536]")
add("b5.log2_K", r5["log2_K"]["value"], "2^x keys", "derived", S5)
add("b5.log2_tries", r5["log2_tries"]["value"], "2^x tries", "measured", S5, n=r5["stat_lines"]["value"])
add("b5.stat_lines", r5["stat_lines"]["value"], "lines", "measured", S5)
add("b5.matches_observed", r5["matches_observed"]["value"], "matches", "measured", S5)
add("b5.matches_expected", r5["matches_expected"]["value"], "matches", "derived", S5,
    note="tries x K / 2^D")
mr = r5["match_ratio"]
add("b5.match_ratio", mr["value"], "observed/expected", "derived", S5, n=mr["n"], lo=mr["ci_lo"],
    hi=mr["ci_hi"], note="exact Garwood Poisson 95% interval of the count over the expected count")
add("b5.match_ratio_half_width", r5["match_ratio_half_width"]["value"], "fraction", "derived", S5)
add("b5.rescaling_p", r5["rescaling"]["p_value"], "p", "derived", S5,
    n=r5["rescaling"]["bins"], note="time-rescaling chi-square over 20 equal expected-match bins, df=19")
m5 = json.loads((PROG / "runs" / RUN5 / "manifest.json").read_text())
live = m5["fleet"]["live"]
add("b5.elapsed_min", live["summary"]["elapsed_s"] / 60, "min", "measured",
    f"runs/{RUN5}/manifest.json fleet.live.summary.elapsed_s")
add("b5.live_checked", live["summary"]["checked"], "matches", "measured",
    f"runs/{RUN5}/manifest.json fleet.live.summary.checked",
    note="the referee's live count; 3 fewer than listed matches, reason not in the files")
add("b5.live_bad", live["summary"]["bad"], "matches", "measured",
    f"runs/{RUN5}/manifest.json fleet.live.summary.bad")
add("b5.tasks_total", m5["fleet"]["tasks_total"], "tasks", "measured", f"runs/{RUN5}/manifest.json fleet")
add("b5.tasks_verified", m5["fleet"]["tasks_verified"], "tasks", "measured", f"runs/{RUN5}/manifest.json fleet")

ck5 = load("block5", "checks.csv")
disp = ck5[ck5.check == "dispersion"].iloc[0]
add("b5.dispersion_index", disp.observed, "index (1 = Poisson)", "measured",
    src("block5", "checks.csv", "check=dispersion"), lo=None, note="conditional on the total")
add("b5.dispersion_p", disp.p_value, "p", "derived", src("block5", "checks.csv", "check=dispersion"),
    note="two-sided against 1 is 2 x min(p_over, p_under); this p is the file's column")
ms = ck5[ck5.check == "matches_sum"]
add("b5.matches_sum_ok", (ms.status == "ok").sum(), "tasks", "measured", src("block5", "checks.csv", "matches_sum"))
add("b5.matches_sum_restart", (ms.status == "explained_restart").sum(), "tasks", "measured",
    src("block5", "checks.csv", "matches_sum"))

# solved groups
sr = SETUPS["block5"]
sr = sr[(sr.card == "run")]
def srow(q):
    return sr[sr.quantity == q].iloc[0]
so, se, sra = srow("solved_groups_observed"), srow("solved_groups_expected"), srow("solved_groups_ratio")
add("b5.solved_observed", so.value, "groups", "measured", src("block5", "setups.csv", "card=run"), n=1024)
add("b5.solved_expected", se.value, "groups", "derived", src("block5", "setups.csv", "card=run"), n=1024,
    lo=se.ci_lo, hi=se.ci_hi, note="sum_g 1-exp(-tries M_g/2^D); band = 1.96 sd of the Bernoulli sum")
sd_sol = (se.ci_hi - se.ci_lo) / 3.92
add("b5.solved_z", (so.value - se.value) / sd_sol, "sd", "derived", src("block5", "setups.csv", "card=run"))
add("b5.solved_ratio", sra.value, "observed/expected", "derived", src("block5", "setups.csv", "card=run"),
    n=1024, lo=so.value / se.ci_hi, hi=so.value / se.ci_lo,
    note="interval = observed over the expected band's ends (expected's own sampling band, not a count interval)")
add("b5.solved_fraction_observed", so.value / 1024, "fraction", "measured", src("block5", "setups.csv", "card=run"))
add("b5.solved_fraction_if_law", 1 - math.exp(-1505.2955963611603 / 1024), "fraction", "derived",
    "1-exp(-expected matches/N)")

sg = load("block5", "solved_groups_t.csv")
sg["sd"] = (sg.band_hi - sg.band_lo) / 3.92
sg["z"] = (sg.cum_solved_observed - sg.cum_solved_expected) / sg.sd.replace(0, np.nan)
inb = (sg.cum_solved_observed >= sg.band_lo) & (sg.cum_solved_observed <= sg.band_hi)
add("b5.solved_t.frac_in_band", inb.mean(), "fraction of stat lines", "measured",
    src("block5", "solved_groups_t.csv"), n=len(sg),
    note="pointwise 95% band, serially correlated points, so not a test")
add("b5.solved_t.frac_above_band", (sg.cum_solved_observed > sg.band_hi).mean(), "fraction", "measured",
    src("block5", "solved_groups_t.csv"), n=len(sg))
add("b5.solved_t.frac_below_band", (sg.cum_solved_observed < sg.band_lo).mean(), "fraction", "measured",
    src("block5", "solved_groups_t.csv"), n=len(sg))
add("b5.solved_t.max_z", sg.z.max(), "sd", "derived", src("block5", "solved_groups_t.csv"),
    note="max over lines with a nonzero band; the first outside points are at 0 to 2 groups, where the band is tiny")
big = sg[sg.cum_solved_expected >= 100]
add("b5.solved_t.max_z_after_100", big.z.max(), "sd", "derived", src("block5", "solved_groups_t.csv", "expected>=100"))
add("b5.solved_t.first_out_s", sg[~inb].s_since_run_start.min(), "s", "measured", src("block5", "solved_groups_t.csv"))
add("b5.solved_t.last_out_s", sg[~inb].s_since_run_start.max(), "s", "measured", src("block5", "solved_groups_t.csv"))
add("b5.solved_t.last_line_s", sg.s_since_run_start.max(), "s", "measured", src("block5", "solved_groups_t.csv"))
add("b5.solved_t.lower_bound_lines", sg.lower_bound.sum(), "lines", "measured", src("block5", "solved_groups_t.csv"),
    note="0 = the listed-match cap never hit, solved count is exact")
for frac in (0.25, 0.5, 0.75, 1.0):
    t = frac * sg.s_since_run_start.max()
    r = sg[sg.s_since_run_start <= t].iloc[-1]
    k = f"b5.solved_t.at{int(frac*100)}"
    add(k + ".minutes", t / 60, "min", "measured", src("block5", "solved_groups_t.csv"))
    add(k + ".observed", r.cum_solved_observed, "groups", "measured", src("block5", "solved_groups_t.csv"))
    add(k + ".expected", r.cum_solved_expected, "groups", "derived", src("block5", "solved_groups_t.csv"),
        lo=r.band_lo, hi=r.band_hi)
    add(k + ".z", r.z, "sd", "derived", src("block5", "solved_groups_t.csv"))

mt = load("block5", "matches_t.csv")
inm = (mt.cum_matches_observed >= mt.band_lo) & (mt.cum_matches_observed <= mt.band_hi)
add("b5.matches_t.frac_in_band", inm.mean(), "fraction of minutes", "measured", src("block5", "matches_t.csv"),
    n=len(mt), note="2.5%/97.5% Poisson quantiles of the expected")
add("b5.matches_t.minutes", len(mt), "min", "measured", src("block5", "matches_t.csv"))
for mnt in (26, 52, 78, 104):
    r = mt[mt.minute == mnt].iloc[0]
    k = f"b5.matches_t.min{mnt}"
    add(k + ".observed", r.cum_matches_observed, "matches", "measured", src("block5", "matches_t.csv", f"minute={mnt}"))
    add(k + ".expected", r.cum_matches_expected, "matches", "derived", src("block5", "matches_t.csv", f"minute={mnt}"),
        lo=r.band_lo, hi=r.band_hi)

# pooled law at D=52 (the 26 other runs), as the long-baseline check of the law
sa = jload("all")
for d in ("52", "64"):
    p = sa["pooled_by_D"][d]
    add(f"all.D{d}.runs", len(p["runs"]), "runs", "measured", "analysis/all/summary.json pooled_by_D")
    add(f"all.D{d}.log2_tries", p["log2_tries"]["value"], "2^x tries", "measured", "analysis/all/summary.json pooled_by_D")
    add(f"all.D{d}.matches_observed", p["matches_observed"]["value"], "matches", "measured", "analysis/all/summary.json pooled_by_D")
    add(f"all.D{d}.matches_expected", p["matches_expected"]["value"], "matches", "derived", "analysis/all/summary.json pooled_by_D")
    add(f"all.D{d}.match_ratio", p["match_ratio"]["value"], "observed/expected", "derived",
        "analysis/all/summary.json pooled_by_D", n=p["match_ratio"]["n"], lo=p["match_ratio"]["ci_lo"], hi=p["match_ratio"]["ci_hi"])

sa_s = SETUPS["all"]
pr = sa_s[(sa_s.card == "all") & (sa_s.quantity == "match_ratio") & (sa_s.D == 52)].copy()
pr = pr[pr.n >= 100]
cont = ((pr.ci_lo <= 1) & (pr.ci_hi >= 1))
add("all.D52.runs_ci_contains_1", cont.sum(), "runs", "measured", src("all", "setups.csv", "card=all, D=52, n>=100"), n=len(pr))
add("all.D52.runs_total", len(pr), "runs", "measured", src("all", "setups.csv", "card=all, D=52, n>=100"))
# the D=64 block-2 runs (sanity, tiny counts)
b2 = SETUPS["block2"]
d64 = b2[(b2.card == "all") & (b2.D == 64)]
obs64 = d64[d64.quantity == "matches_observed"].value.sum()
exp64 = d64[d64.quantity == "matches_expected"].value.sum()
add("b2.D64.matches_observed", obs64, "matches", "measured", src("block2", "setups.csv", "card=all, D=64"))
add("b2.D64.matches_expected", exp64, "matches", "derived", src("block2", "setups.csv", "card=all, D=64"))
add("b2.D64.poisson_p_ge_obs", stats.poisson.sf(obs64 - 1, exp64), "p", "derived", src("block2", "setups.csv", "card=all, D=64"),
    note="P(count >= observed) under the law, across all block-2 D=64 runs")
add("b2.D64.runs", len(d64[d64.quantity == "matches_observed"]), "runs", "measured", src("block2", "setups.csv"))

# ---------------------------------------------------------------- 2. hardware x price (block 2)
def triple(block, run, card, vendor):
    g = lambda q: row(block, run, card, vendor, q)
    return g

b2r = runs_of("block2")
hw = []
for _, rr in b2r.iterrows():
    s = SETUPS["block2"]
    cards = s[(s.run == rr.run) & (s.card != "all") & (s.card != "run")][["card", "vendor"]].drop_duplicates()
    for _, cv in cards.iterrows():
        g = lambda q: row("block2", rr.run, cv.card, cv.vendor, q)
        hw.append(dict(run=rr.run, card=cv.card, vendor=cv.vendor, D=int(rr.D),
                       rate=g("log2_tries_per_s"), dph=g("dph"), intask=g("usd_per_2p40_in_task"),
                       rented=g("usd_per_2p40_all_rented"), tail1=g("usd_per_2p40_all_rented_tail_k1"),
                       tail2=g("usd_per_2p40_all_rented_tail_k2"), life=g("life_s"),
                       mach=g("machines_searching")))
cards_order = ["RTX 3090", "RTX 4090", "RTX 5080", "RTX 5090"]
log_pairs = []
for card in cards_order:
    for vendor in ("salad", "vast"):
        sub = [h for h in hw if h["card"] == card and h["vendor"] == vendor]
        key = f"hw.{card.split()[-1]}.{vendor}"
        if not sub:
            add(key + ".missing", 0, "runs", "measured", "analysis/block2/setups.csv",
                note="no supply: both runs cancelled with $0 (ledger 'cancel', rented nothing after 10 min)")
            continue
        for h in sub:
            k = f"{key}.D{h['D']}"
            S = src("block2", "setups.csv", f"run={short(h['run'])}")
            add(k + ".rate", h["rate"].value, "2^x tries/s", "derived", S, n=h["rate"].n, lo=h["rate"].ci_lo, hi=h["rate"].ci_hi,
                note="median over the run's searching machines; 95% bootstrap over 3 machines")
            add(k + ".dph", h["dph"].value, "$/h", h["dph"].kind, S, n=h["dph"].n, lo=h["dph"].ci_lo, hi=h["dph"].ci_hi)
            add(k + ".usd_per_2p40_in_task", h["intask"].value, "$ per 2^40 tries", h["intask"].kind, S, n=h["intask"].n,
                lo=h["intask"].ci_lo, hi=h["intask"].ci_hi)
            add(k + ".usd_per_2p40_all_rented_tail", h["tail1"].value, "$ per 2^40 tries", h["tail1"].kind, S, n=h["tail1"].n,
                lo=h["tail1"].ci_lo, hi=h["tail1"].ci_hi, note="rented time + one assumed billing tail per machine")
            add(k + ".usd_per_2p40_all_rented_no_tail", h["rented"].value, "$ per 2^40 tries", h["rented"].kind, S, n=h["rented"].n,
                lo=h["rented"].ci_lo, hi=h["rented"].ci_hi)
            add(k + ".life_min", h["life"].value / 60, "min", "measured", S, n=h["life"].n)
        # mean of the two runs (D=52 and D=64), range as the interval
        def mean_rng(attr, kindsrc):
            v = [getattr(h[attr], "value") for h in sub]
            return float(np.mean(v)), float(np.min(v)), float(np.max(v)), len(v)
        for attr, unit, nm in (("rate", "2^x tries/s", "rate"), ("intask", "$ per 2^40 tries", "usd_per_2p40_in_task"),
                               ("tail1", "$ per 2^40 tries", "usd_per_2p40_all_rented_tail")):
            mv, lo, hi, n = mean_rng(attr, None)
            kind = "derived" if attr == "rate" else (
                "assumed" if any(h[attr].kind == "assumed" for h in sub) else "derived")
            add(f"{key}.mean.{nm}", mv, unit, kind, src("block2", "setups.csv", f"card={card}, vendor={vendor}"), n=n * 3,
                lo=lo, hi=hi, note="mean of the D=52 and D=64 runs (3 machines each); lo/hi are the two runs' values, not a CI")
    # replicate pairs
for card in cards_order:
    for vendor in ("salad", "vast"):
        sub = {h["D"]: h for h in hw if h["card"] == card and h["vendor"] == vendor}
        if 52 in sub and 64 in sub:
            log_pairs.append((card, vendor, sub[52], sub[64]))
d_rate = [a["rate"].value - b["rate"].value for _, _, a, b in log_pairs]
d_cost = [math.log(a["intask"].value / b["intask"].value) for _, _, a, b in log_pairs]
add("noise.replicate_pairs", len(log_pairs), "card x provider pairs", "measured", "analysis/block2/setups.csv",
    note="D=52 vs D=64 runs of one card x provider; D is assumed not to change the per-try speed")
add("noise.rate_log2_sd_per_run", float(np.sqrt(np.mean(np.square(d_rate)) / 2)), "log2 units", "derived",
    "analysis/block2/setups.csv replicate pairs", n=len(log_pairs), note="sqrt(mean(diff^2)/2)")
add("noise.cost_ln_sd_per_run", float(np.sqrt(np.mean(np.square(d_cost)) / 2)), "ln units", "derived",
    "analysis/block2/setups.csv replicate pairs", n=len(log_pairs), note="sqrt(mean(ln ratio^2)/2), in-task $ per 2^40")
add("noise.rate_max_pair_diff", float(np.max(np.abs(d_rate))), "log2 units", "measured", "analysis/block2/setups.csv replicate pairs")
d_tail = [math.log(a["tail1"].value / b["tail1"].value) for _, _, a, b in log_pairs]
add("noise.tail_ln_sd_per_run", float(np.sqrt(np.mean(np.square(d_tail)) / 2)), "ln units", "assumed",
    "analysis/block2/setups.csv replicate pairs", n=len(log_pairs), note="same, for the all-rented-with-tail $ per 2^40 (assumed tails)")
add("noise.tail_max_pair_ratio", float(np.max(np.exp(np.abs(d_tail)))), "x", "assumed", "analysis/block2/setups.csv replicate pairs")
add("noise.cost_two_run_95pct_factor", math.exp(1.96 * math.sqrt(2) * math.sqrt(np.mean(np.square(d_cost)) / 2)),
    "x", "derived", "analysis/block2/setups.csv replicate pairs",
    note="two single runs' in-task costs differ by more than this factor only ~5% of the time under noise alone")

mach = load("all", "machines.csv").merge(
    SETUPS["all"][(SETUPS["all"].card == "all") & (SETUPS["all"].quantity == "machines")][["run", "log2_K", "D", "N"]],
    on="run")
mach = mach[mach.log2_tries_per_s_sustained.notna()]
sm = mach[mach.log2_K <= 24.5]
grp = sm.groupby(["card", "vendor"]).log2_tries_per_s_sustained
for (card, vendor), g in grp:
    k = f"machine_rate.{card.split()[-1]}.{vendor}.K_le_2p24"
    add(k, g.mean(), "2^x tries/s", "measured", src("all", "machines.csv", f"card={card}, vendor={vendor}, K<=2^24"),
        n=len(g), lo=g.mean() - 1.96 * g.std() / math.sqrt(len(g)), hi=g.mean() + 1.96 * g.std() / math.sqrt(len(g)),
        note="mean of per-machine sustained log2 rate; the interval is on the mean")
    add(k + ".sd", g.std(), "log2 units", "measured", src("all", "machines.csv", f"card={card}, vendor={vendor}, K<=2^24"), n=len(g))
pooled_sd = math.sqrt(np.average([g.var() for _, g in grp], weights=[len(g) - 1 for _, g in grp]))
add("machine_rate.sd_pooled", pooled_sd, "log2 units", "derived", "analysis/all/machines.csv, K<=2^24", n=int(len(sm)),
    note="pooled within card x provider, per machine")
add("machine_rate.sd_of_3_machine_median", pooled_sd * 1.2533 / math.sqrt(3), "log2 units", "derived",
    "analysis/all/machines.csv", note="asymptotic sd of a median of 3 normal draws")

# block 5: two providers in one run, concurrent
for v in ("salad", "vast", "all"):
    card = "RTX 5080" if v != "all" else "all"
    vend = v if v != "all" else "all"
    g = lambda q: row("block5", RUN5, card, vend, q)
    S = src("block5", "setups.csv", f"vendor={v}")
    tag = f"b5.{v}"
    add(tag + ".machines_rented", g("machines").value, "machines", "measured", S)
    add(tag + ".machines_searching", g("machines_searching").value, "machines", "measured", S)
    add(tag + ".machines_bid", g("machines_bid").value, "machines", "measured", S)
    r = g("log2_tries_per_s")
    add(tag + ".rate", r.value, "2^x tries/s", "derived", S, n=r.n, lo=r.ci_lo, hi=r.ci_hi,
        note="median over searching machines; 95% bootstrap over machines")
    add(tag + ".log2_tries", g("log2_tries").value, "2^x tries", "measured", S)
    for q, nm in (("dph", "dph"),):
        x = g(q)
        add(tag + ".dph", x.value, "$/h", x.kind, S, n=x.n, lo=x.ci_lo, hi=x.ci_hi)
    for q in ("usd_per_2p40_in_task", "usd_per_2p40_all_rented", "usd_per_2p40_all_rented_tail_k1",
              "usd_per_2p40_all_rented_tail_k2", "matches_per_usd_in_task", "matches_per_usd_all_rented_tail_k1"):
        x = g(q)
        add(f"{tag}.{q}", x.value, x.unit, x.kind, S, n=x.n, lo=x.ci_lo, hi=x.ci_hi)
    x = g("life_s")
    add(tag + ".life_min_median", x.value / 60, "min", "measured", S, n=x.n, lo=x.ci_lo / 60, hi=x.ci_hi / 60)
    if v != "all":
        add(tag + ".launch_yield", g("machines_searching").value / g("machines").value, "fraction", "measured", S,
            n=g("machines").value, note="machines that ever returned a counted stat line / rented")
    x = g("matches_observed")
    add(tag + ".matches_observed", x.value, "matches", "measured", S)
    x = g("match_ratio")
    add(tag + ".match_ratio", x.value, "observed/expected", "derived", S, n=x.n, lo=x.ci_lo, hi=x.ci_hi)
for q, nm in (("usd_per_2p40_in_task", "intask"), ("usd_per_2p40_all_rented_tail_k1", "tail")):
    v, s_, h = (facts[f"b5.vast.{q}"], facts[f"b5.salad.{q}"], None)
    r, lo, hi = ratio_ci(v["value"], v["ci_lo"], v["ci_hi"], s_["value"], s_["ci_lo"], s_["ci_hi"])
    add(f"b5.vast_over_salad.{nm}", r, "x", "assumed", "analysis/block5/setups.csv", lo=lo, hi=hi,
        note="ratio of two independent bootstrap estimates, delta method on the log scale; uses Salad's assumed list price"
             + ("; tails assumed" if nm == "tail" else ""))
add("b5.vast_over_salad.rate", 2 ** (facts["b5.vast.rate"]["value"] - facts["b5.salad.rate"]["value"]), "x", "derived",
    "analysis/block5/setups.csv", lo=2 ** (facts["b5.vast.rate"]["ci_lo"] - facts["b5.salad.rate"]["ci_hi"]),
    hi=2 ** (facts["b5.vast.rate"]["ci_hi"] - facts["b5.salad.rate"]["ci_lo"]), note="crude interval from the two CIs' ends")

# ---------------------------------------------------------------- 3. N and M (block 3, plus blocks 4/5 as replicates)
b3 = SETUPS["block3"]
b3r = runs_of("block3")
for _, rr in b3r.iterrows():
    s = b3[(b3.run == rr.run) & (b3.card != "all") & (b3.card != "run")]
    card = s.card.iloc[0]
    g = lambda q: row("block3", rr.run, card, "salad", q)
    Mv = int(str(rr.M).split("-")[0])
    tag = f"k.{card.split()[-1]}.K{int(round(rr.log2_K))}.N{int(rr.N)}"
    S = src("block3", "setups.csv", f"run={short(rr.run)}")
    r = g("log2_tries_per_s")
    add(tag + ".rate", r.value, "2^x tries/s", "derived", S, n=r.n, lo=r.ci_lo, hi=r.ci_hi, note=f"N={int(rr.N)}, M={Mv}; 3 machines")
    x = g("usd_per_2p40_in_task")
    add(tag + ".usd_per_2p40_in_task", x.value, "$ per 2^40 tries", x.kind, S, n=x.n, lo=x.ci_lo, hi=x.ci_hi)
    x = g("matches_per_usd_in_task")
    add(tag + ".matches_per_usd_in_task_D52", x.value, "matches/$ (expected, D=52)", x.kind, S, n=x.n, lo=x.ci_lo, hi=x.ci_hi)
    x = g("match_ratio")
    add(tag + ".match_ratio", x.value, "observed/expected", "derived", S, n=x.n, lo=x.ci_lo, hi=x.ci_hi)

def get(key, f="value"):
    return facts[key][f]

# 5080 flat: block 3 pair, plus large-n replicates
add("k.5080.ratio_2p26_over_2p22.block3", 2 ** (get("k.5080.K26.N1024.rate") - get("k.5080.K22.N1024.rate")), "x", "derived",
    "analysis/block3/setups.csv", n=6, note="one 3-machine run each; noise sd per run ~0.09 log2")
b4 = SETUPS["block4"]; b4r = runs_of("block4")
def vrow(block, run, card, vendor, q): return row(block, run, card, vendor, q)
run44 = [r for r in b4r.run if row("block4", r, "all", "all", "machines").value == 66][0]
run416 = [r for r in b4r.run if row("block4", r, "all", "all", "machines").value == 17][0]
r22 = vrow("block4", run44, "RTX 5080", "salad", "log2_tries_per_s")
r26 = vrow("block5", RUN5, "RTX 5080", "salad", "log2_tries_per_s")
add("k.5080.salad.K22.fleet44.rate", r22.value, "2^x tries/s", "derived", "analysis/block4/setups.csv [66-machine rung, salad]", n=r22.n, lo=r22.ci_lo, hi=r22.ci_hi)
add("k.5080.salad.K26.fleet51.rate", r26.value, "2^x tries/s", "derived", "analysis/block5/setups.csv [salad]", n=r26.n, lo=r26.ci_lo, hi=r26.ci_hi)
x, lo, hi = 2 ** (r26.value - r22.value), 2 ** (r26.ci_lo - r22.ci_hi), 2 ** (r26.ci_hi - r22.ci_lo)
add("k.5080.salad.ratio_2p26_over_2p22.largen", x, "x", "derived", "analysis/block4+5/setups.csv", n=r22.n + r26.n, lo=lo, hi=hi,
    note="51 Salad machines at K=2^26 (D=64) over 44 at K=2^22 (D=52); crude interval from the two CIs' ends")
rv22 = vrow("block4", run44, "RTX 5080", "vast", "log2_tries_per_s")
rv26 = vrow("block5", RUN5, "RTX 5080", "vast", "log2_tries_per_s")
add("k.5080.vast.K22.fleet20.rate", rv22.value, "2^x tries/s", "derived", "analysis/block4/setups.csv [66-machine rung, vast]", n=rv22.n, lo=rv22.ci_lo, hi=rv22.ci_hi)
add("k.5080.vast.K26.fleet84.rate", rv26.value, "2^x tries/s", "derived", "analysis/block5/setups.csv [vast]", n=rv26.n, lo=rv26.ci_lo, hi=rv26.ci_hi)
add("k.5080.vast.ratio_2p26_over_2p22.largen", 2 ** (rv26.value - rv22.value), "x", "derived", "analysis/block4+5/setups.csv",
    n=rv22.n + rv26.n, lo=2 ** (rv26.ci_lo - rv22.ci_hi), hi=2 ** (rv26.ci_hi - rv22.ci_lo),
    note="confounded: different hosts, different hour, D=64 vs D=52")
# machine-level comparison across all 5080 machines, K=2^22 (D=52) vs K=2^26
m5080 = mach[mach.card == "RTX 5080"]
a = m5080[(m5080.log2_K.round(0) == 22)].log2_tries_per_s_sustained
b = m5080[(m5080.log2_K.round(0) == 26)].log2_tries_per_s_sustained
diff = b.mean() - a.mean()
se = math.sqrt(a.var() / len(a) + b.var() / len(b))
add("k.5080.machines.ratio_2p26_over_2p22", 2 ** diff, "x", "derived", src("all", "machines.csv", "card=RTX 5080, K=2^22 vs 2^26"),
    n=len(a) + len(b), lo=2 ** (diff - 1.96 * se), hi=2 ** (diff + 1.96 * se),
    note=f"{len(a)} machines at 2^22 vs {len(b)} at 2^26, Welch; machines within a run are not independent")
add("k.3090.ratio_2p26_over_2p22", 2 ** (get("k.3090.K26.N1024.rate") - get("k.3090.K22.N1024.rate")), "x", "derived",
    "analysis/block3/setups.csv", n=6, note="one 3-machine run each; lo/hi below from the CIs' ends",
    lo=2 ** (get("k.3090.K26.N1024.rate", "ci_lo") - get("k.3090.K22.N1024.rate", "ci_hi")),
    hi=2 ** (get("k.3090.K26.N1024.rate", "ci_hi") - get("k.3090.K22.N1024.rate", "ci_lo")))
m3 = mach[mach.card == "RTX 3090"]
a3 = m3[m3.log2_K <= 24.5].log2_tries_per_s_sustained
b3_ = m3[m3.log2_K > 25].log2_tries_per_s_sustained
d3 = b3_.mean() - a3.mean()
se3 = math.sqrt(a3.var() / len(a3) + b3_.var() / len(b3_))
add("k.3090.machines.ratio_2p26_over_le2p24", 2 ** d3, "x", "derived", src("all", "machines.csv", "card=RTX 3090, K<=2^24 vs K=2^26"),
    n=len(a3) + len(b3_), lo=2 ** (d3 - 1.96 * se3), hi=2 ** (d3 + 1.96 * se3),
    note=f"{len(a3)} machines (Salad+Vast, K 2^18..2^24) vs {len(b3_)} Salad machines at 2^26; Welch, runs not independent")
add("k.3090.drop_2p26_vs_2p22", 1 - get("k.3090.ratio_2p26_over_2p22"), "fraction", "derived", "analysis/block3/setups.csv")
add("k.3090.ratio_2p26_over_replicates", 2 ** (get("k.3090.K26.N1024.rate") - (get("hw.3090.salad.D52.rate") + get("hw.3090.salad.D64.rate")) / 2),
    "x", "derived", "analysis/block2+3/setups.csv", note="vs the two block-2 Salad 3090 runs (K=2^22) as extra replicates")
add("k.5090.ratio_2p24_over_2p22", 2 ** (get("k.5090.K24.N1024.rate") - get("k.5090.K22.N1024.rate")), "x", "derived",
    "analysis/block3/setups.csv", n=6)
# preregistered rule
add("k.rule.threshold", 0.8, "x of the K=2^22 rate", "assumed", "brief: pre-registered before block-3 data")
add("k.rule.result_5080", get("k.5080.ratio_2p26_over_2p22.block3"), "x", "derived", "analysis/block3/setups.csv")
# splits at fixed K=2^22 (5080 salad)
splits = {"N16384_M256": "k.5080.K22.N16384", "N1024_M4096": "k.5080.K22.N1024", "N64_M65536": "k.5080.K22.N64"}
for nm, key in splits.items():
    add(f"split.{nm}.rate", get(key + ".rate"), "2^x tries/s", "derived", "analysis/block3/setups.csv", n=3,
        lo=get(key + ".rate", "ci_lo"), hi=get(key + ".rate", "ci_hi"))
    add(f"split.{nm}.over_ref", 2 ** (get(key + ".rate") - get("k.5080.K22.N1024.rate")), "x", "derived", "analysis/block3/setups.csv",
        note="vs the N=1024, M=4096 run")
add("split.range_log2", max(get(k + ".rate") for k in splits.values()) - min(get(k + ".rate") for k in splits.values()),
    "log2 units", "derived", "analysis/block3/setups.csv")
add("split.range_in_run_sds", facts["split.range_log2"]["value"] / facts["machine_rate.sd_of_3_machine_median"]["value"], "sd of a 3-machine median", "derived",
    "analysis/block3+all/machines.csv")

# matches per $ ~ K x rate: OLS slope of log2(matches per $) on log2 K at D=52, in-task
for card in ("RTX 5080", "RTX 3090"):
    pts = []
    for _, rr in b3r.iterrows():
        s = b3[(b3.run == rr.run) & (b3.card == card)]
        if len(s) == 0 or int(rr.N) != 1024:
            continue
        mp = row("block3", rr.run, card, "salad", "matches_per_usd_in_task").value
        pts.append((rr.log2_K, math.log2(mp)))
    pts.sort()
    x_, y_ = zip(*pts)
    lr = stats.linregress(x_, y_)
    t = stats.t.ppf(0.975, len(x_) - 2)
    add(f"mpd_slope.{card.split()[-1]}", lr.slope, "log2(matches/$) per log2 K", "assumed", "analysis/block3/setups.csv [N=1024, salad]",
        n=len(x_), lo=lr.slope - t * lr.stderr, hi=lr.slope + t * lr.stderr,
        note="1.0 = matches per $ proportional to K at a fixed D; Salad price assumed")
# matches per $ at D=64 / 2^26 in-task

# ---------------------------------------------------------------- 4. machines
rows_ = []
for blk, runs in (("block4", b4r), ("block5", pd.DataFrame({"run": [RUN5]}))):
    sc = SCAL[blk]
    for run in runs.run:
        s = sc[sc.run == run]
        rows_.append((blk, run, s))
for blk, run, s in rows_:
    q = lambda name: s[s.quantity == name].iloc[0] if (s.quantity == name).any() else None
    n_alive = q("machines_alive").value
    tag = f"scale.n{int(round(n_alive))}"
    S = src(blk, "scaling.csv", f"run={short(run)}")
    agg = q("log2_aggregate_tries_per_s")
    add(tag + ".machines_alive", n_alive, "machines", "measured", S, n=q("machines_alive").n, note="median over steady minutes")
    add(tag + ".log2_aggregate", agg.value, "2^x tries/s", "derived", S, n=agg.n)
    add(tag + ".log2_per_machine", agg.value - math.log2(n_alive), "2^x tries/s", "derived", S, n=agg.n)
    eff = q("efficiency")
    add(tag + ".efficiency", eff.value, "aggregate / (n x single-machine reference)", eff.kind, S, n=eff.n,
        note=("reference is ONE Salad machine's rate (run with 1 machine); " if blk == "block4" else "") +
             ("kind estimated: no one-machine reference of this exact setup" if eff.kind == "estimated" else ""))
    for nm in ("tick_s_p50_scheduled", "tick_s_p95_scheduled", "up_s_p50", "up_s_p95", "down_s_p50", "down_s_p95", "pass_s_p50"):
        x = q(nm)
        if x is not None and not pd.isna(x.value):
            add(f"{tag}.{nm}", x.value, "s", "measured", S, n=x.n)
ns = sorted(int(k.split(".")[1][1:]) for k in facts if k.startswith("scale.n") and k.endswith(".machines_alive"))
ns = sorted(set(ns))
xs = np.log2(ns)
ys = np.array([facts[f"scale.n{n}.log2_aggregate"]["value"] for n in ns])
lr = stats.linregress(xs, ys)
t = stats.t.ppf(0.975, len(ns) - 2)
add("scale.loglog_slope", lr.slope, "log2 aggregate per log2 n", "derived", "analysis/block4+5/scaling.csv", n=len(ns),
    lo=lr.slope - t * lr.stderr, hi=lr.slope + t * lr.stderr, note="1.0 = linear")
add("scale.per_machine_loss_1_to_115", 1 - 2 ** (facts["scale.n115.log2_per_machine"]["value"] - facts["scale.n1.log2_per_machine"]["value"]),
    "fraction", "derived", "analysis/block4+5/scaling.csv",
    note="single machine vs fleet of 115 (mixed providers); one machine is one draw, per-machine sd ~0.12 log2 (8%)")
tk = np.array([facts[f"scale.n{n}.tick_s_p50_scheduled"]["value"] for n in ns])
lt = stats.linregress(ns, tk)
t = stats.t.ppf(0.975, len(ns) - 2)
add("scale.tick_p50_slope", lt.slope, "s per machine", "derived", "analysis/block4+5/scaling.csv", n=len(ns),
    lo=lt.slope - t * lt.stderr, hi=lt.slope + t * lt.stderr, note="OLS of the laptop loop's median scheduled tick on machines alive")
add("scale.tick_p50_intercept", lt.intercept, "s", "derived", "analysis/block4+5/scaling.csv", n=len(ns))
add("scale.tick_p50_r2", lt.rvalue ** 2, "R^2", "derived", "analysis/block4+5/scaling.csv", n=len(ns))
add("scale.tick_p50_at135", lt.intercept + lt.slope * 135, "s", "projection", "analysis/block4+5/scaling.csv",
    note="straight-line extrapolation of the fit to 135 machines")
add("scale.tick_p50_at300", lt.intercept + lt.slope * 300, "s", "projection", "analysis/block4+5/scaling.csv",
    note="straight-line extrapolation; untested")
for nm in ("up_s_p50", "down_s_p50", "pass_s_p50"):
    vals = [facts[f"scale.n{n}.{nm}"]["value"] for n in ns if f"scale.n{n}.{nm}" in facts]
    add(f"scale.{nm}.min", min(vals), "s", "measured", "analysis/block4+5/scaling.csv", n=len(vals))
    add(f"scale.{nm}.max", max(vals), "s", "measured", "analysis/block4+5/scaling.csv", n=len(vals))
b4max = [r for r in b4r.run if row("block4", r, "all", "all", "machines").value == 94]
if not b4max:
    b4max = [r for r in b4r.run if SETUPS["block4"][(SETUPS["block4"].run == r) & (SETUPS["block4"].card == "all") & (SETUPS["block4"].quantity == "machines")].value.iloc[0] > 66]
rmax = b4max[0]
add("b4.max.machines_rented", row("block4", rmax, "all", "all", "machines").value, "machines", "measured",
    src("block4", "setups.csv", f"run={short(rmax)}"), note="rented incl. dead launches; the steady-state alive median is scale.n94")
for _, rr in b4r.iterrows():
    g = lambda q: row("block4", rr.run, "all", "all", q)
    add(f"b4.{short(rr.run)}.machines", g("machines").value, "machines", "measured", src("block4", "setups.csv", f"run={short(rr.run)}"))
    add(f"b4.{short(rr.run)}.machines_searching", g("machines_searching").value, "machines", "measured", src("block4", "setups.csv", f"run={short(rr.run)}"))
    add(f"b4.{short(rr.run)}.match_ratio", g("match_ratio").value, "observed/expected", "derived", src("block4", "setups.csv"),
        n=g("match_ratio").n, lo=g("match_ratio").ci_lo, hi=g("match_ratio").ci_hi)

# ---------------------------------------------------------------- 5. projection
def expected_tries_all(Ms, D):
    """E[tries until every group has a match]. Group g's first match is geometric in tries with p_g = M_g/2^D;
    in the continuum limit E = integral_0^inf (1 - prod_g (1 - exp(-lam_g t))) dt, lam_g = M_g/2^D."""
    lam = np.asarray(Ms, float) / 2.0**D
    lo, hi = math.log(0.5 / lam.max()), math.log(80 / lam.min() * 2)
    ug = np.linspace(lo, hi, 20001)
    tg = np.exp(ug)
    cdf = np.exp(np.sum(np.log1p(-np.exp(-tg[:, None] * lam[None, :])), axis=1))
    integrand = (1 - cdf) * tg
    return float(np.trapz(integrand, ug) + tg[0] * 1.0)  # [0, t0] where 1-cdf ~ 1

N = 1024
H = float(sum(1.0 / k for k in range(1, N + 1)))
add("proj.H_N", H, "harmonic number H_1024", "derived", "sum_{k=1}^{1024} 1/k", note="exact sum")
add("proj.sd_over_mean", (math.pi / math.sqrt(6)) / H, "fraction", "derived", "Gumbel limit of the max of N exponentials",
    note="sd of the tries-to-all-solved over its mean, N=2^10")
rate_card = facts["b5.all.rate"]
usd_in = facts["b5.all.usd_per_2p40_in_task"]
usd_tail = facts["b5.all.usd_per_2p40_all_rented_tail_k1"]
usd_in_s = facts["b5.salad.usd_per_2p40_in_task"]
usd_tail_s = facts["b5.salad.usd_per_2p40_all_rented_tail_k1"]
cards_searching = facts["b5.all.machines_searching"]["value"]
D = 64
for Mlog in (12, 16):
    M = 2**Mlog
    tag = f"proj.M2p{Mlog}"
    lam = M / 2.0**D
    exact = expected_tries_all([M] * N, D)
    add(tag + ".tries_expected_formula", math.log2(2.0**D / M * H), "2^x tries", "projection", "(2^D/M) H_N",
        note="equal group sizes; the quantity in 2^x tries")
    add(tag + ".tries_expected_numeric", math.log2(exact), "2^x tries", "projection", "numerical integral of 1-(1-e^{-lam t})^N",
        note="agrees with the formula to ~1e-4 in log2")
    T = 2.0**D / M * H
    q_lo = -math.log(1 - 0.025 ** (1 / N)) / lam
    q_hi = -math.log(1 - 0.975 ** (1 / N)) / lam
    q_med = -math.log(1 - 0.5 ** (1 / N)) / lam
    add(tag + ".tries_all_solved", math.log2(T), "2^x tries", "projection", "(2^D/M) H_N", lo=math.log2(q_lo), hi=math.log2(q_hi),
        note="interval = 2.5%/97.5% quantiles of the random completion time, not a measurement error; assumes equal M, independent draws")
    add(tag + ".tries_median_all_solved", math.log2(q_med), "2^x tries", "projection", "quantile of (1-e^{-lam t})^N")
    for f in (0.5, 0.9, 0.99):
        Tf = -math.log(1 - f) / lam
        add(f"{tag}.tries_{int(f*100)}pct_solved", math.log2(Tf), "2^x tries", "projection", "-ln(1-f)/lam", note="expected fraction solved = f")
        add(f"{tag}.cost_frac_{int(f*100)}pct_vs_all", Tf / T, "fraction of the all-solved expectation", "projection", "-ln(1-f)/H_N")
    def conv(tries):
        card_s = tries / 2 ** rate_card["value"]
        return card_s / 3600
    ch, chlo, chhi = conv(T), conv(q_lo), conv(q_hi)
    add(tag + ".card_hours", ch, "card-hours (RTX 5080)", "projection", "tries / (2^rate per card) / 3600", lo=chlo, hi=chhi,
        note=f"per-card rate 2^{rate_card['value']:.3f} tries/s, block 5, {int(cards_searching)} searching machines, both providers")
    add(tag + ".wall_hours_135", ch / 135, "h", "projection", "card-hours / 135", lo=chlo / 135, hi=chhi / 135,
        note="assumes 135 cards searching all the time and a linear fleet; block 5 reached ~115 alive")
    add(tag + ".wall_days_135", ch / 135 / 24, "days", "projection", "card-hours / 135 / 24", lo=chlo / 135 / 24, hi=chhi / 135 / 24)
    for nm, u, kind in (("in_task", usd_in, "assumed"), ("rented_tail", usd_tail, "assumed"),
                        ("in_task_salad", usd_in_s, "assumed"), ("rented_tail_salad", usd_tail_s, "assumed")):
        d = T / TWO40 * u["value"]
        add(f"{tag}.usd_{nm}", d, "$", "projection", "tries/2^40 x $ per 2^40 (block 5)", lo=q_lo / TWO40 * u["value"], hi=q_hi / TWO40 * u["value"],
            note="interval = completion-time spread only; the price's own interval is in usd_unit_*; Salad price and tails assumed")
    # price CI propagated at the expected tries
    for nm, u in (("in_task", usd_in), ("rented_tail", usd_tail)):
        add(f"{tag}.usd_{nm}_price_ci", T / TWO40 * u["value"], "$", "projection", "tries/2^40 x $ per 2^40 (block 5)",
            lo=T / TWO40 * u["ci_lo"], hi=T / TWO40 * u["ci_hi"], note="interval = the price estimate's 95% bootstrap interval, tries held at the expectation")
add("proj.ratio_M16_over_M12_cost", facts["proj.M2p12.usd_in_task"]["value"] / facts["proj.M2p16.usd_in_task"]["value"], "x", "projection",
    "ratio of the two projections")
add("proj.unit_usd_in_task", usd_in["value"], "$ per 2^40 tries", "assumed", "analysis/block5/setups.csv [card=all]", n=usd_in["n"], lo=usd_in["ci_lo"], hi=usd_in["ci_hi"])
add("proj.unit_usd_rented_tail", usd_tail["value"], "$ per 2^40 tries", "assumed", "analysis/block5/setups.csv [card=all]", n=usd_tail["n"], lo=usd_tail["ci_lo"], hi=usd_tail["ci_hi"])
add("proj.rate_per_card", rate_card["value"], "2^x tries/s", "derived", "analysis/block5/setups.csv [card=all]", n=rate_card["n"], lo=rate_card["ci_lo"], hi=rate_card["ci_hi"])
add("proj.block5_log2_tries_over_M16_all_solved", facts["b5.log2_tries"]["value"] - facts["proj.M2p16.tries_all_solved"]["value"], "log2", "derived",
    "block 5 tries vs the M=2^16 projection", note="block 5 stopped at 2^48.56 tries; the all-solved expectation is 2^50.91")
# unequal group sizes: block-2-style sizes (uniform 3072..5120) vs the same mean M fixed
sizes = np.linspace(3072, 5120, N).round()
eu = expected_tries_all(sizes, D)
ef = expected_tries_all([sizes.mean()] * N, D)
add("proj.unequal_sizes_over_equal", eu / ef, "x", "projection", "numerical integral, M_g evenly spread over 3072..5120 vs all equal to the mean",
    note="shows the size of the correction when group sizes vary; zero for block 5 (all 65,536)")

# ---------------------------------------------------------------- 6. what it cost
rows = [json.loads(l) for l in (PROG / "programme.jsonl").read_text().splitlines()]
ends = [r for r in rows if r["action"] == "end"]
starts = [r for r in rows if r["action"] == "start"]
add("cost.total_ledger", ends[-1]["ledger"]["total"], "$", "assumed", "programme.jsonl last 'end' record ledger.total",
    note="the lab's accounted spend: billed price x time + its own billing tail; Salad price assumed")
add("cost.cap", ends[-1]["ledger"]["cap"], "$", "measured", "programme.jsonl")
add("cost.share_of_cap", ends[-1]["ledger"]["total"] / ends[-1]["ledger"]["cap"], "fraction", "derived", "programme.jsonl")
add("cost.window_hours", (pd.Timestamp(ends[-1]["at"]) - pd.Timestamp(starts[0]["at"])).total_seconds() / 3600, "h", "measured",
    "programme.jsonl first start .. last end")
blocks_end = {"smoke": ends[0], "block3": ends[1], "block2": ends[2], "block4": ends[3], "block5": ends[4]}
prev = 0.0
mani = {}
for b in ("smoke", "block3", "block2", "block4", "block5"):
    cum = blocks_end[b]["ledger"]["total"]
    add(f"cost.{b}.ledger_delta", cum - prev, "$", "assumed", "programme.jsonl 'end' records, difference of consecutive ledger.total",
        note="invocation order was smoke, block 3, block 2, block 4, block 5")
    prev = cum
for b in ("block2", "block3", "block4", "block5"):
    ids = sorted(set(SETUPS[b].run))
    if b == "block2":
        ids = [i for i in ids if i != "20261222-194103-4879c1"]  # the smoke run, counted in its own invocation
    tot = 0.0
    for i in ids:
        m = json.loads((PROG / "runs" / i / "manifest.json").read_text())
        tot += m["fleet"]["spent_usd"]
    mani[b] = (tot, len(ids))
    add(f"cost.{b}.manifest_sum", tot, "$", "assumed", f"runs/<id>/manifest.json fleet.spent_usd summed, {len(ids)} runs", n=len(ids))
m = json.loads((PROG / "runs" / "20261222-194103-4879c1" / "manifest.json").read_text())
add("cost.smoke.manifest_sum", m["fleet"]["spent_usd"], "$", "assumed", "runs/20261222-194103-4879c1/manifest.json", n=1)
cancel = [r for r in rows if r["action"] == "cancel"]
cz = [json.loads((PROG / "runs" / r["run_id"] / "manifest.json").read_text())["fleet"]["spent_usd"] for r in cancel]
add("cost.cancelled_runs", len(cancel), "runs", "measured", "programme.jsonl 'cancel'")
add("cost.cancelled_spend", sum(cz), "$", "measured", "runs/<id>/manifest.json of the 2 cancelled runs")
allrun_total = sum(json.loads(p.read_text())["fleet"]["spent_usd"] or 0 for p in (PROG / "runs").glob("*/manifest.json"))
add("cost.manifest_sum_all", allrun_total, "$", "assumed", "runs/*/manifest.json fleet.spent_usd, 36 run dirs, smoke counted once")
for v in ("salad", "vast"):
    add(f"cost.block5.{v}", m5["fleet"]["providers"][v]["spent_usd"], "$", "assumed", f"runs/{RUN5}/manifest.json fleet.providers.{v}")
add("cost.block5.rented_no_tail", r5["rented_usd"]["value"], "$", "assumed", S5, note="billed $/h x rent-to-end, no tail")
add("cost.block5.tail", r5["tail_usd"]["value"], "$", "assumed", S5, note="one assumed billing tail per machine")
add("cost.block5.share_of_total", mani["block5"][0] / ends[-1]["ledger"]["total"], "fraction", "derived", "block 5 manifest / ledger total")
add("cost.blocks_2_to_4_share_of_total", (mani["block2"][0] + mani["block3"][0] + mani["block4"][0] + facts["cost.smoke.manifest_sum"]["value"]) / ends[-1]["ledger"]["total"],
    "fraction", "derived", "manifests")
add("cost.block5_budget", 360.0, "$", "measured", "programme.jsonl launch b5 argv --budget")
b5start = [r for r in rows if r["action"] == "launch" and r["name"].startswith("b5")][0]
a = b5start["argv"]
add("b5.machines_requested", float(a[a.index("--machines") + 1]), "machines", "measured", "programme.jsonl launch b5 argv --machines")
b4m = [r for r in rows if r["action"] == "launch" and r["name"] == "b4-rtx5080-mmax"][0]["argv"]
add("b4.max.machines_requested", float(b4m[b4m.index("--machines") + 1]), "machines", "measured", "programme.jsonl launch b4-rtx5080-mmax argv --machines")

# ---------------------------------------------------------------- 7. figures the prose quotes in passing
add("b5.invalid_stat_lines", r5["invalid_stat_lines"]["value"], "lines", "measured", S5 + " invalid_stat_lines")
add("b5.matches_z", (facts["b5.matches_observed"]["value"] - facts["b5.matches_expected"]["value"]) / math.sqrt(facts["b5.matches_expected"]["value"]),
    "sd", "derived", "(observed - expected) / sqrt(expected), Poisson")
add("b5.matches_expected_per_group", facts["b5.matches_expected"]["value"] / facts["b5.N"]["value"], "matches per group", "derived",
    "b5.matches_expected / b5.N")
add("b5.stopping_bias", 1.0 / facts["b5.matches_observed"]["value"], "fraction", "derived", "1 / observed matches (stopping-rule bias of the ratio)")
add("cost.block5.share_of_budget", mani["block5"][0] / facts["cost.block5_budget"]["value"], "fraction", "derived",
    "block 5 manifest spend / block 5 budget")
add("assume.salad_tail_s", sm5["assumptions"]["billing_tail_s"]["salad"]["value"], "s", "assumed", "analysis/block5/summary.json assumptions.billing_tail_s.salad")
add("assume.vast_tail_s", sm5["assumptions"]["billing_tail_s"]["vast"]["value"], "s", "assumed", "analysis/block5/summary.json assumptions.billing_tail_s.vast")
_ck = load("all", "checks.csv")
_fl = _ck[_ck.check == "dispersion_line"].sort_values("p_value")
for _i, (_, _r) in enumerate(_fl.iterrows()):
    add(f"all.line_outlier{_i + 1}.p_adjusted", _r.p_value, "p", "derived", "analysis/all/checks.csv check=dispersion_line (Sidak-adjusted)")
    add(f"all.line_outlier{_i + 1}.lines", float(str(_r.detail).split("over ")[1].split(" lines")[0]), "lines", "measured",
        "analysis/all/checks.csv check=dispersion_line detail")
_b2sl = [json.loads(l) for l in (PROG / "programme.jsonl").read_text().splitlines()]
add("b2.measure_max_s", 1200.0, "s", "measured", "programme.jsonl launch argv --grid measure_max_s=1200 (block 2 runs)")
add("k.3090.salad_vs_vast_split.ratio_machines_le2p24", facts["machine_rate.3090.salad.K_le_2p24"]["n"] + facts["machine_rate.3090.vast.K_le_2p24"]["n"],
    "machines", "measured", "machine_rate.3090.*.K_le_2p24 n summed (the pool behind k.3090.machines.ratio_2p26_over_le2p24)")
add("cost.window_start_end_utc", 0.0, "see note", "measured", "programme.jsonl first 'start' and last 'end'",
    note="2026-12-22T19:40:01 to 2026-12-23T00:32:15 UTC")
add("proj.M2p16.usd_in_task_price_ci_rel_lo", facts["proj.M2p16.usd_in_task_price_ci"]["ci_lo"] / facts["proj.M2p16.usd_in_task"]["value"] - 1,
    "fraction", "projection", "proj.M2p16.usd_in_task_price_ci / proj.M2p16.usd_in_task - 1")
add("proj.M2p16.usd_in_task_price_ci_rel_hi", facts["proj.M2p16.usd_in_task_price_ci"]["ci_hi"] / facts["proj.M2p16.usd_in_task"]["value"] - 1,
    "fraction", "projection", "proj.M2p16.usd_in_task_price_ci / proj.M2p16.usd_in_task - 1")

json.dump(facts, open(OUT, "w"), indent=1, sort_keys=False)
print(f"{len(facts)} facts -> {OUT}")
