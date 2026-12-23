"""Collect every number the report uses, with its source.

Reads only (never writes outside this folder):
  - the audited fact base of phases 1-2 (claims.csv per area, data/*.csv),
  - item 2's verdict tables (hand-entered below from analysis-summary.md, each with its source),
  - the D=64 programme's facts.json, summary.json, machines.csv, programme.jsonl,
  - the reports and ledgers (hand-entered facts, each with file and place).

Fact ids:  st.* stats claims, pf.* performance claims, bd.* build claims, d64.* programme facts,
r12.<run>.<column> rows of perf/data/run_summary.csv, r4.<run6>.<field> programme runs,
it2.* item 2, rp.* hand-entered from a report or ledger, my.* computed here (formula in `source`).
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path

WT = Path("/home/user/.superset/projects/laboratory/.worktrees")
FB = WT / "hit-stats/.superpowers/handoff-2026-12-22"
D64 = WT / "measure/research/21-d64-measurement"
RUN = WT / "d64-run"
R20 = "research/20-live-tasks"

FACTS: dict[str, dict] = {}


def num(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return x
    s = str(x).strip().replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def F(fid, value, unit, kind, source, lo=None, hi=None, n=None, note=None):
    if fid in FACTS:
        raise KeyError("duplicate fact " + fid)
    FACTS[fid] = {"value": value, "unit": unit, "kind": kind, "source": source}
    for k, v in (("lo", lo), ("hi", hi), ("n", n), ("note", note)):
        if v is not None:
            FACTS[fid][k] = v
    return FACTS[fid]


def V(fid):
    return FACTS[fid]["value"]


# ---------------------------------------------------------------- audited claims (phases 1-2)
def load_claims():
    for area, pre in (("stats", "st"), ("perf", "pf"), ("build", "bd")):
        p = FB / "facts" / area / "claims.csv"
        for r in csv.DictReader(open(p)):
            v = num(r["value"])
            F(f"{pre}.{r['id']}", v if v is not None else r["value"], r["unit"], r["kind"],
              f"handoff-2026-12-22/facts/{area}/claims.csv id={r['id']} (script {r['script']}; raw: {r['source']})",
              lo=num(r["low"]), hi=num(r["high"]), n=num(r["n"]), note=r["statement"])


def load_run_summary():
    p = FB / "facts/perf/data/run_summary.csv"
    rows = list(csv.DictReader(open(p)))
    for r in rows:
        for k, v in r.items():
            if k in ("run",):
                continue
            x = num(v)
            F(f"r12.{r['run']}.{k}", x if x is not None else v, "", "derived" if k not in
              ("machines_rented", "dead_launches", "tasks_verified", "tries_verified", "groups_solved",
               "goal_clock_s", "goal_clock_min", "loop_clock_s", "loop_clock_min") else "measured",
              f"handoff-2026-12-22/facts/perf/data/run_summary.csv row run={r['run']} column {k}")
    return rows


def load_card_value():
    p = FB / "facts/perf/data/card_value.csv"
    rows = list(csv.DictReader(open(p)))
    return rows


# ---------------------------------------------------------------- D=64 programme
def load_d64():
    f = json.load(open(D64 / "facts.json"))
    for k, v in f.items():
        F("d64." + k, v.get("value"), v.get("unit", ""), v.get("kind", ""),
          "research/21-d64-measurement/facts.json key " + k + " (" + str(v.get("source", "")) + ")",
          lo=v.get("ci_lo"), hi=v.get("ci_hi"), n=v.get("n"), note=v.get("note"))


def load_programme():
    """One record per launched run of the programme (36), joined to the analysis summary."""
    rows = [json.loads(l) for l in open(RUN / "programme.jsonl")]
    launches, cancels = [], {}
    for r in rows:
        if r["action"] == "launch":
            a = r["argv"]
            g = dict(x.split("=", 1) for x in a if "=" in x and not x.startswith("-"))
            opt = {a[i]: a[i + 1] for i in range(len(a) - 1) if a[i].startswith("--")}
            launches.append({"run": r["run_id"], "name": r["name"], "block": r["block"], "at": r["at"],
                             "grid": g, "opt": opt})
        if r["action"] == "cancel":
            cancels[r["run_id"]] = r["why"]
    summ = json.load(open(RUN / "programme/analysis/all/summary.json"))
    by = {r["run"]: r for r in summ["runs"]}
    mach: dict[str, list] = {}
    for r in csv.DictReader(open(RUN / "programme/analysis/all/machines.csv")):
        mach.setdefault(r["run"], []).append(r)
    out = []
    for L in launches:
        rid = L["run"]
        s6 = rid[-6:]
        g, opt = L["grid"], L["opt"]
        lo_m, hi_m = (int(x) for x in g["group_size"].split("-"))
        rec = {"run": rid, "s6": s6, "name": L["name"], "block": L["block"], "at": L["at"][11:16],
               "D": int(g["difficulty"]), "N": int(g["groups"]), "Mlo": lo_m, "Mhi": hi_m,
               "card": opt["--accelerators"].split(":")[0].replace("RTX", "RTX "),
               "providers": opt["--providers"], "asked": int(opt["--machines"]),
               "budget": float(opt["--budget"]), "key_seed": int(g["key_seed"]),
               "work_log2": math.log2(int(g["work"])), "target": int(g["measure_target_matches"]),
               "max_s": int(g["measure_max_s"]), "cancel": cancels.get(rid)}
        src = "d64-run/programme.jsonl launch of " + rid
        s = by.get(rid)
        if s:
            ms = mach.get(rid, [])
            rec.update(rented=int(s["machines"]["value"]),
                       searching=sum(1 for x in ms if int(x["stat_lines"] or 0) > 0),
                       log2K=s["log2_K"]["value"], log2T=s["log2_tries"]["value"],
                       obs=int(s["matches_observed"]["value"]), exp=s["matches_expected"]["value"],
                       ratio=s["match_ratio"]["value"], rlo=s["match_ratio"]["ci_lo"],
                       rhi=s["match_ratio"]["ci_hi"], usd=s["lab_spent_usd"]["value"],
                       resc_p=(s.get("rescaling") or {}).get("p_value"),
                       lines=int(s["stat_lines"]["value"]), end=s["end_reason"])
            src2 = "d64-run/programme/analysis/all/summary.json run " + rid
            for k, kind in (("rented", "measured"), ("searching", "measured"), ("log2K", "derived"),
                            ("log2T", "measured"), ("obs", "measured"), ("exp", "derived"),
                            ("ratio", "derived"), ("usd", "assumed"), ("resc_p", "derived"),
                            ("lines", "measured")):
                F(f"r4.{s6}.{k}", rec[k], "", kind, src2 + (" (+ machines.csv)" if k == "searching" else ""),
                  lo=rec["rlo"] if k == "ratio" else None, hi=rec["rhi"] if k == "ratio" else None)
        else:
            rec.update(rented=0, searching=0, usd=0.0)
        for k in ("D", "N", "Mlo", "Mhi", "asked", "budget", "key_seed", "target", "max_s"):
            F(f"r4.{s6}.{k}", rec[k], "", "measured", src)
        out.append(rec)
    return out


# ---------------------------------------------------------------- item 2 (hand-entered)
def load_item2():
    S = "handoff-2026-12-22/item2/analysis-summary.md"
    Vd = "handoff-2026-12-22/item2/VERDICT.md"
    Lg = "handoff-2026-12-22/item2/ledger.md"
    runs = {
        "E1": dict(id="20261222-145947-e21b88", seed=2, K=4192516, W=47.1, ratio=1.055, pct=0.6856, minutes=90.5,
                   usd=14.50, tail=0.01323, fleet="Salad batch, optimise, RTX 5080/3090/5090/4090, max 48",
                   launched="14:59", budget=28, inc=174, written=1037, listed=7632, redeliv=249,
                   end=1.106, elo=0.8208, ehi=1.458, ep=0.7428, c=0.9344),
        "E2": dict(id="20261222-145839-a37830", seed=3, K=4156118, W=46.8, ratio=0.8348, pct=0.1655, minutes=72.0,
                   usd=26.16, tail=0.01245, fleet="Vast, 48 x RTX 5080 fixed, bids and unverified hosts",
                   launched="14:58", budget=30, inc=137, written=1037, listed=5942, redeliv=0,
                   end=1.07, elo=0.7945, ehi=1.411, ep=0.6658, c=0.9792),
        "E3": dict(id="20261222-163515-8c744e", seed=4, K=4211940, W=46.6, ratio=0.7712, pct=0.05824, minutes=72.7,
                   usd=11.76, tail=0.01414, fleet="as E1", launched="16:35", budget=28, inc=133, written=1038,
                   listed=5256, redeliv=484, end=1.3, elo=0.9649, ehi=1.714, ep=0.9581, c=0.9927),
        "E4": dict(id="20261222-175056-cbb33b", seed=5, K=4194694, W=46.7, ratio=0.8066, pct=0.1112, minutes=74.0,
                   usd=11.65, tail=0.01543, fleet="as E1", launched="17:50", budget=28, inc=154, written=1035,
                   listed=5612, redeliv=836, end=1.787, elo=1.327, ehi=2.357, ep=0.9999, c=0.9492),
    }
    for k, r in runs.items():
        F(f"it2.{k}.K", r["K"], "keys", "derived", S + " table Runs")
        F(f"it2.{k}.seed", r["seed"], "", "measured", S + " table Runs")
        F(f"it2.{k}.log2W", r["W"], "log2 tries", "derived", S + " section 4 (W at the last group found; measured stat-line tries plus an estimated tail)")
        F(f"it2.{k}.W_over_EW", r["ratio"], "x E[W]", "derived", S + " section 4", lo=0.735, hi=1.447,
          note="lo/hi: the model's central 95% range of W/E[W], not an interval of this run")
        F(f"it2.{k}.pct", r["pct"], "model CDF", "derived", S + " section 4")
        F(f"it2.{k}.tail_share", r["tail"], "fraction of W", "estimated", S + " section 4")
        F(f"it2.{k}.minutes", r["minutes"], "min", "measured", Vd + " table (lab run clock)")
        F(f"it2.{k}.usd", r["usd"], "USD", "assumed", Lg + " (lab fleet spent_usd, tails included)")
        F(f"it2.{k}.budget", r["budget"], "USD", "measured", "handoff-2026-12-22/item2/run-plan.md and ledger.md")
        F(f"it2.{k}.incarnations", r["inc"], "attempt incarnations", "measured", S + " section 3")
        F(f"it2.{k}.written", r["written"], "hit lines", "measured", S + " section 3 (written = delivered in every run)")
        F(f"it2.{k}.mask_listed", r["listed"], "entries", "measured", S + " section 2")
        F(f"it2.{k}.redelivered", r["redeliv"], "payloads", "measured", S + " data notes")
        F(f"it2.{k}.end_ratio", r["end"], "x bulk rate", "derived", S + " section 4 end-phase table", lo=r["elo"], hi=r["ehi"], n=50)
        F(f"it2.{k}.end_p", r["ep"], "one-sided P", "derived", S + " section 4 end-phase table")
        F(f"it2.{k}.c", r["c"], "", "derived", S + " section 4 end-phase table")
    bins = {">200": (6237, 7009, 7081, 0.9898, 0.9668, 1.013), "51-200": (5590, 6253, 6302, 0.9922, 0.9678, 1.017),
            "11-50": (4341, 5175, 5055, 1.024, 0.9961, 1.052), "3-10": (5220, 6686, 6550, 1.021, 0.9964, 1.045),
            "1-2": (2618, 3466, 3479, 0.9963, 0.9634, 1.03), "le50": (12179, 15327, 15080, 1.016, 1.000, 1.032)}
    for b, (nl, o, e, r, lo, hi) in bins.items():
        F(f"it2.det.{b}.lines", nl, "stat lines", "measured", S + " section 1 pooled_all")
        F(f"it2.det.{b}.obs", o, "matches", "measured", S + " section 1 pooled_all")
        F(f"it2.det.{b}.exp", e, "matches", "derived", S + " section 1 pooled_all")
        F(f"it2.det.{b}.ratio", r, "observed/expected", "derived", S + " section 1 pooled_all (Garwood 95%)", lo=lo, hi=hi, n=o)
    F("it2.det.min_bin", 0.99, "", "derived", Vd + " item 1 ('every bin 0.99-1.02')")
    F("it2.det.max_bin", 1.02, "", "derived", Vd + " item 1")
    F("it2.mask.cases", 0, "cases", "derived", S + " section 2")
    F("it2.mask.listed", 7632 + 5942 + 5256 + 5612, "matches", "measured", S + " section 2 (sum of listed entries; VERDICT gives 24,442)")
    F("it2.deliv.lost", 0, "hit lines", "derived", S + " section 3")
    F("it2.deliv.written", 1037 + 1037 + 1038 + 1035, "hit lines", "measured", S + " section 3 (sum; VERDICT gives 4,147)")
    F("it2.deliv.incarnations", 174 + 137 + 133 + 154, "incarnations", "measured", S + " section 3 (sum; VERDICT gives 598)")
    F("it2.fisher_p", 0.9323, "P", "derived", S + " section 5")
    F("it2.above90", 0, "runs", "derived", S + " section 5")
    F("it2.end.pooled", 1.263, "x bulk rate", "derived", S + " section 4 end-phase table, pooled", lo=1.094, hi=1.451, n=200)
    F("it2.end.pooled_p", 0.9992, "one-sided P (slow)", "derived", S + " section 4")
    F("it2.total_usd", 64.07, "USD", "assumed", Lg + " total")
    F("it2.cap_usd", 91, "USD", "measured", "handoff-2026-12-22/item2/run-plan.md")
    F("it2.model_lo", 0.735, "x E[W]", "derived", S + " section 4, model 95% range of W/E[W]")
    F("it2.model_hi", 1.447, "x E[W]", "derived", S + " section 4, model 95% range of W/E[W]")
    F("it2.clock_ahead_max", 23.20, "s", "measured", S + " data notes (E1, worker clock ahead of referee)")
    F("it2.EW_log2", 47.0, "log2 tries", "derived", Vd + " ('E[W] = 2^47.0 for each run's own group sizes')")
    return runs


# ---------------------------------------------------------------- hand-entered from reports and ledgers
def load_hand():
    P1 = R20 + "/phase1-report.md"
    P2 = R20 + "/phase2-report.md"
    SP = R20 + "/spend.md"
    SY = "handoff-2026-12-22/facts/SYNTHESIS.md"
    HO = "handoff-2026-12-22/HANDOFF.md"
    LG1 = "live-tasks/.superpowers/sdd/2026-12-21-live-tasks-powchain/progress.md"
    LG4 = "measure/.superpowers/sdd/2026-12-22-powchain-d64-measurement/progress.md"
    SPEC4 = "measure/docs/superpowers/specs/2026-12-22-powchain-d64-measurement-design.md"
    BF = "handoff-2026-12-22/facts/build/findings.md"
    PF = "handoff-2026-12-22/facts/perf/findings.md"
    SF = "handoff-2026-12-22/facts/stats/findings.md"
    R0 = R20 + "/run0.md"
    HP = R20 + "/hardware-probes.md"
    # caps
    F("rp.cap.p1", 100, "USD", "measured", SP + " header (hard cap, phase 1)")
    F("rp.cap.p2", 100, "USD", "measured", R20 + "/phase2-plan.md (second $100 budget)")
    F("rp.cap.p4", 500, "USD", "measured", LG4 + " Budget")
    F("rp.p1.spend", 42.50, "USD", "assumed", SY + " Money ($42.50 by the ledger; the manifests make it $42.58)")
    F("rp.p2.spend", 67.34, "USD", "assumed", SY + " Money; " + P2 + " Spend")
    # phase 1 small runs
    F("rp.run0.vast.usd", 0.0900, "USD", "assumed", SP + " row 2026-12-21 15:11 run 0 Vast")
    F("rp.run0.runpod.usd", 0.1203, "USD", "assumed", SP + " row 2026-12-21 15:11 run 0 RunPod")
    F("rp.run0.rt.vast", 6.5, "s", "measured", R0 + " section 1 (round trip, median, n=56)")
    F("rp.run0.rt.runpod", 5.0, "s", "measured", R0 + " section 1 (round trip, median, n=61)")
    F("rp.run0.up_max", 35.4, "s", "measured", BF + " section 1 (run 0 Vast, up latency maximum)")
    F("rp.run0.blackout", 7.4, "% of the run", "measured", BF + " section 4 table (run0.md)")
    F("rp.salad1.s", 759, "s", "measured", SP + " row 16:21 (Salad boot fix check: goal in 759 s)")
    F("rp.salad1.boot", 15, "s", "measured", SP + " row 16:21 (Salad running 15 s after create)")
    F("rp.run1.msgs", 26544, "messages", "measured", SP + " row RUN 1; " + P1)
    F("rp.run1.stale", 15916, "messages", "measured", SP + " row RUN 1")
    F("rp.run1.already", 9604, "messages", "measured", SP + " row RUN 1")
    F("rp.run5.solved", 226, "groups", "measured", SP + " row RUN 5")
    F("rp.run5.usd", 2.575, "USD", "assumed", SP + " row RUN 5")
    F("rp.r1.msgs", 1056, "messages", "measured", P1 + " Results table")
    F("rp.run3.msgs", 1059, "messages", "measured", P1 + " Results table")
    F("rp.p1d56.msgs", 1026, "messages", "measured", P1 + " D=56 table")
    F("rp.p1d56.budget", 25, "USD", "measured", SP + " row D=56 ROTATE")
    F("rp.p1d56.left", 0.45, "USD", "measured", P1 + " 'What happened'")
    F("rp.p1d56.asked", 26, "machines", "measured", SP + " row D=56 ROTATE")
    F("rp.p1d56.last3_min", 128, "min", "measured", P1 + " ('the last 3 groups then took 2 h 8 min')")
    F("rp.p1d56.gap_s", 7046, "s", "measured", SP + " row D=56 ROTATE ('one gap of 7,046 s')")
    F("rp.d2.msgs", 1041, "messages", "measured", P2 + " D2 in detail")
    F("rp.d2.budget", 25, "USD", "measured", SP + " row D2")
    F("rp.d4.budget", 35, "USD", "measured", SP + " row D4")
    F("rp.d5.budget", 30, "USD", "measured", SP + " row D5")
    F("rp.d4.swapped", 14, "machines", "measured", P2 + " D4 ('swapped 14 idle 3090s')")
    F("rp.d5.swapped", 3, "machines", "measured", P2 + " D5")
    F("rp.d5.gap_min", 75, "min", "measured", P2 + " D5 ('The last two groups then took 75 min')")
    F("rp.d4.last_s", 2034, "s", "measured", P2 + " D4 Luck; " + SP + " row D4")
    F("rp.d3.bids", 14, "machines", "measured", SP + " row D3")
    # latencies
    F("rp.lat.up.small.lo", 2.0, "s", "measured", SY + " Build (up 2.0-2.6 s at <= 32 machines)")
    F("rp.lat.up.small.hi", 2.6, "s", "measured", SY + " Build")
    F("rp.lat.up.big.lo", 3.3, "s", "measured", SY + " Build (3.3-4.0 s at 40-83 machines)")
    F("rp.lat.up.big.hi", 4.0, "s", "measured", SY + " Build")
    F("rp.lat.down.lo", 1.7, "s", "measured", SY + " Build (down 1.7-2.1 s)")
    F("rp.lat.down.hi", 2.1, "s", "measured", SY + " Build")
    F("rp.chain.waste.lo", 3.2, "x", "derived", SY + " Build (chain mode wasted 3.2-3.6x the tries)")
    F("rp.chain.waste.hi", 3.6, "x", "derived", SY + " Build")
    F("rp.rot.mps.lo", 1.00, "messages/solution", "measured", SY + " Build")
    F("rp.rot.mps.hi", 1.09, "messages/solution", "measured", SY + " Build")
    # kernel
    F("rp.k.mul_share", 87, "% of a step", "measured", P2 + " C ('the multiplication is 87%, SHA-1 13%')")
    F("rp.k.sha_share", 13, "% of a step", "measured", P2 + " C")
    F("rp.k.shoup_ops", 6240, "wide multiply-adds", "estimated", P2 + " C; build claim R07")
    F("rp.k.eo_ops", 8128, "wide multiply-adds", "estimated", P2 + " C; build claim R07")
    F("rp.k.pipe_instr", 1150, "instructions per step", "measured", P2 + " C lookup round table")
    F("rp.k.bitmap_mb", 32, "MB", "measured", P2 + " C lookup round")
    F("rp.k.l2_3090", 6, "MB", "measured", P2 + " C lookup round")
    F("rp.k.l2_4090", 72, "MB", "measured", P2 + " C lookup round")
    F("rp.k.fence_kb", 256, "KB", "measured", P2 + " C lookup round")
    F("rp.k.fence_loads", 7, "loads", "measured", P2 + " C lookup round")
    F("rp.k.plain_loads", 22, "loads", "measured", P2 + " C lookup round")
    F("rp.k.probe_gap.lo", 10, "%", "derived", PF + " section 3 (short benchmarks read 10-25% above in-task)")
    F("rp.k.probe_gap.hi", 25, "%", "derived", PF + " section 3")
    for card, (eo, sh) in {"5080": (0.696, 0.801), "4080": (0.561, 0.686), "4090": (0.927, 1.175),
                           "5090": (1.430, 1.616), "3090": (0.412, 0.339)}.items():
        F(f"rp.k.eo.{card}", eo, "G tries/s", "measured", P2 + " C table (one probe box)")
        F(f"rp.k.shoup.{card}", sh, "G tries/s", "measured", P2 + " C table (one probe box)")
    for card, (old, new, nol) in {"3090": (0.395, 0.585, 0.584), "4090": (1.156, 1.347, 1.298),
                                  "5080": (0.807, 0.845, 0.859)}.items():
        F(f"rp.k.lk.old.{card}", old, "G tries/s", "measured", P2 + " C lookup table (same box, interleaved)")
        F(f"rp.k.lk.new.{card}", new, "G tries/s", "measured", P2 + " C lookup table")
        F(f"rp.k.lk.nolookup.{card}", nol, "G tries/s", "measured", P2 + " C lookup table")
    # hardware probes (eo kernel)
    hp = [("RTX 5080", "Salad batch", 0.1500, 0.749, 60), ("RTX 3090", "Salad batch", 0.0900, 0.402, 60),
          ("RTX 5090", "Salad batch", 0.2500, 1.019, 120), ("RTX 4070 Ti", "Vast", 0.1367, 0.444, 480),
          ("RTX 5090", "Vast", 0.4579, 1.409, 120), ("RTX 3080", "Vast", 0.1017, 0.307, 60),
          ("RTX 4090", "Vast", 0.3550, 0.948, 120), ("RTX 3090", "Vast", 0.1500, 0.391, 540),
          ("RTX 5060 Ti", "Vast", 0.1017, 0.261, 60), ("RTX 4070 Ti Super", "Vast", 0.1683, 0.419, 60),
          ("RTX 5070 Ti", "Vast", 0.1550, 0.293, 180)]
    for i, (c, v, d, g, b) in enumerate(hp):
        F(f"rp.hp.{i}.dph", d, "USD/h", "assumed" if "Salad" in v else "measured", HP + " section 3 table row " + c + ", " + v)
        F(f"rp.hp.{i}.rate", g, "G tries/s", "measured", HP + " section 3 table (eo kernel, one box, short probe)")
        F(f"rp.hp.{i}.boot", b, "s", "measured", HP + " section 3 table (60 s granularity)")
    F("rp.hp.spend", 1.12, "USD", "assumed", HP + " header; " + P2 + " Spend")
    F("rp.hp.pairs", 10, "card x vendor pairs", "measured", P2 + " A")
    # vendors
    F("rp.v.salad.ramp_old_min", 14.5, "min", "measured", P1 + " Findings 2; build claim B07")
    F("rp.v.salad.d1_rented", 33, "machines", "measured", P2 + " B (in D1 33 came within 5 min)")
    F("rp.v.salad.hold_after", 180, "s", "measured", P2 + " B (capacity hold)")
    F("rp.v.salad.hold_for", 600, "s", "measured", P2 + " B")
    F("rp.v.salad.boot.place", 32, "s", "measured", P2 + " B (median Salad boot: placement + pull)")
    F("rp.v.salad.boot.apt", 13, "s", "measured", P2 + " B")
    F("rp.v.salad.boot.uv", 9, "s", "measured", P2 + " B")
    F("rp.v.salad.boot.sync", 5, "s", "measured", P2 + " B")
    F("rp.v.vast.bid_frac", 0.85, "of on-demand", "measured", P2 + " B")
    F("rp.v.vast.bid_lo", 18, "%", "measured", P2 + " B; build claim F01")
    F("rp.v.vast.bid_hi", 34, "%", "measured", P2 + " B")
    F("rp.v.vast.bid_refused", 4, "of 13 creates", "measured", BF + " section 3 Vast")
    F("rp.v.vast.unverified_gain", 62, "%", "measured", P2 + " B; build claim F02")
    F("rp.v.vast.offers_before", 18, "offers", "measured", P2 + " B")
    F("rp.v.vast.offers_after", 32, "offers", "measured", P2 + " B")
    F("rp.v.runpod.cap", 8, "GPUs", "measured", P2 + " B (RunPod $0 tier)")
    F("rp.v.runpod.dph.lo", 0.38, "USD/h", "measured", P2 + " B")
    F("rp.v.runpod.dph.hi", 0.39, "USD/h", "measured", P2 + " B")
    F("rp.v.salad.quota", 50, "replicas", "measured", LG4 + " (Doctor: Salad quota 50/50)")
    # D=64 planning before phase 4
    F("rp.plan64.p1.usd", 2400, "USD", "projected", P1 + " D=64")
    F("rp.plan64.p1.days", 7, "days on 100 cards", "projected", P1 + " D=64")
    # programme
    F("rp.p4.window_h", 16, "h", "measured", LG4 + " Budget")
    F("rp.p4.dry", 486, "USD", "projected", LG4 + " (dry run worst case: 40 + 35 + 51 + 360)")
    F("rp.p4.balance", 909.65, "USD", "measured", LG4 + " WINDOW OPENED (Doctor: balance)")
    F("rp.p4.b5.max_s", 39600, "s", "measured", LG4 + " Block 5 launched")
    F("rp.p4.b5.min_s", 3600, "s", "measured", LG4 + " Block 5 launched")
    F("rp.p4.table.s24", 18.7, "s", "measured", LG4 + " Task 1 (build of a 2^24 table)")
    F("rp.p4.table.s26", 82, "s", "measured", LG4 + " Task 1 (build of a 2^26 table)")
    F("rp.p4.table.mb26_cold", 1590, "MB", "measured", LG4 + " Task 1 complete")
    F("rp.p4.table.mb26_hit", 822, "MB", "measured", LG4 + " Task 1 complete")
    F("rp.p4.salad_ram", 4096, "MB", "measured", LG4 + " Task 1 (Salad container RAM)")
    F("rp.p4.harness.tick256.lo", 13, "s", "measured", LG4 + " R-M4 (load harness, 256 simulated machines)")
    F("rp.p4.harness.tick256.hi", 15, "s", "measured", LG4 + " R-M4")
    F("rp.p4.io_workers", 64, "threads", "measured", LG4 + " R-M4")
    F("rp.p4.smoke.boot.lo", 147, "s", "measured", LG4 + " Smoke (Salad boots 147/360/1022 s)")
    F("rp.p4.smoke.boot.hi", 1022, "s", "measured", LG4 + " Smoke")
    F("rp.p4.tasks_restart", 4, "tasks", "measured", LG4 + " Final analysis (explained_restart, 4 tasks)")
    # build
    F("rp.build.suite4", 5577, "tests passed", "measured", LG4 + " Task 4 implementer")
    F("rp.build.pow4", 395, "tests passed", "measured", LG4 + " Fix wave gates")
    F("rp.item2.pow", 335, "tests passed", "measured", "handoff-2026-12-22/item2/ledger.md gates")
    # model constants quoted in sources
    F("rp.model.c", 1.98581e-3, "x 2^D tries", "derived", SF + " section 1 (mean of the run's tries, real group sizes)")
    F("rp.model.p05", 0.763, "x E[W]", "derived", PF + " Definitions")
    F("rp.model.p95", 1.344, "x E[W]", "derived", PF + " Definitions")
    F("rp.model.p50", 0.968, "x E[W]", "derived", "perf claims def.W_p99 note (p50 0.968)")
    F("rp.model.last24", 52, "% of E[W]", "derived", SF + " section 1")
    F("rp.model.last2", 21, "% of E[W]", "derived", SF + " section 1")
    F("rp.model.last1", 14, "% of E[W]", "derived", SF + " section 1")
    F("rp.model.mean_last", 3593, "keys", "derived", SF + " section 1 (mean size of the last group left)")
    F("rp.model.mean_all", 4096.5, "keys", "derived", SF + " section 1")
    F("rp.old.est.P1", 4, "% of tries estimated", "estimated", SF + " Clocks")
    F("rp.old.est.D2", 26, "% of tries estimated", "estimated", SF + " Clocks")
    F("rp.old.est.D4", 18, "% of tries estimated", "estimated", SF + " Clocks")
    F("rp.old.est.D5", 20, "% of tries estimated", "estimated", SF + " Clocks")
    F("rp.old.est.D2.last2", 93, "% of exposure estimated", "estimated", SF + " Clocks (D2 last-two-groups exposure)")
    F("rp.old.verified_only", 0.825, "x bulk rate", "estimated", SF + " section 2 (verified tries only, P = 0.002)")
    F("rp.old.detect.3_50", 0.928, "observed/expected", "derived", SF + " section 1", lo=0.80, hi=1.07)
    F("rp.audit.total", 109.84, "USD", "assumed", SY + " Money")
    F("rp.audit.machine", 81.10, "USD", "derived", SY + " Money")
    F("rp.audit.tails", 28.82, "USD", "assumed", SY + " Money")
    F("rp.audit.salad_tail", 21.59, "USD", "assumed", SY + " Money")
    F("rp.pr28.commits", 92, "commits", "measured", SY + " Build")
    F("rp.plan.settle.lo", 43, "USD", "projected", SY + " (settling it: $43-91)")
    F("rp.fp.n1", 8.6e-4, "P", "estimated", SY + " Excess tries (stats, calibrated)")
    F("rp.s5080.old", 0.063, "USD per 2^40 tries", "derived", HO + " Key numbers (Salad 5080 in-task)")
    F("rp.s3090.old", 0.051, "USD per 2^40 tries", "derived", HO + " Key numbers (Salad 3090 in-task)")
    F("rp.v5080.old", 0.094, "USD per 2^40 tries", "derived", HO + " Key numbers (Vast 5080 in-task)")
    F("rp.watcher1.usd", 0.12, "USD", "measured", SP + " row fleet watcher droplet (13.3 h at $0.009/h)")
    F("rp.watcher.rate", 0.009, "USD/h", "measured", SP + " row fleet watcher droplet")

    # ---- second batch
    F("rp.p1d56.k1021_min", 184, "min", "measured", P1 + " ('1,021 groups were solved in 184 min')")
    F("rp.p2.window_h", 12, "h", "measured", LG1 + " (USER 18:30 UTC)")
    F("rp.hp.dc.lo", 2, "x", "estimated", P2 + " A (data-centre cards, desk research)")
    F("rp.hp.dc.hi", 10, "x", "estimated", P2 + " A")
    F("rp.attr.share.machines", 63, "% of log speed-up", "derived", PF + " section 4")
    F("rp.attr.share.tries", 30, "% of log speed-up", "derived", PF + " section 4")
    F("rp.attr.share.rate", 12, "% of log speed-up", "derived", PF + " section 4")
    F("rp.attr.share.search", 6, "% of log speed-up (taken back)", "derived", PF + " section 4")
    F("rp.luck.p", 0.06, "P", "estimated", SF + " section 3 (P of 4.0x or more by luck alone)")
    F("rp.d2.ramp_min", 3, "min", "measured", PF + " section 1 (D2 had all 48 machines rented within 3 minutes)")
    F("rp.d2.salad_share", 77, "% of searching", "derived", PF + " brief")
    F("rp.p1.salad_share", 25, "% of searching", "derived", PF + " brief")
    F("rp.d4.task_min", 55, "min", "measured", P2 + " D4")
    F("rp.d4.share3090", 51, "% of searching", "derived", PF + " section 4 (D2 to D4)")
    F("rp.lost.total", 58, "matches", "measured", SY + " Lost-hits bug")
    F("rp.lost.exp.lo", 0.1, "% of run time", "estimated", SY + " Lost-hits bug")
    F("rp.lost.exp.hi", 2.8, "% of run time", "estimated", SY + " Lost-hits bug")
    F("rp.old.end_p", 0.010, "one-sided P", "estimated", SY + " Excess tries")
    F("rp.old.end.before", 0.854, "x bulk", "estimated", SY + " Excess tries (lost hits move 0.854 -> 0.855)")
    F("rp.old.end.after", 0.855, "x bulk", "estimated", SY + " Excess tries")
    F("rp.old.attempts_at_goal", 158, "attempts", "measured", SF + " Answers first (157 of 158)")
    F("rp.salad.bootbug_min", 18.6, "min", "measured", "build claims B04")
    F("rp.salad.bootbug_usd", 0.1347, "USD", "assumed", "build claims B04")
    F("rp.lat.pass.small.lo", 0.58, "s", "measured", "build claims L05")
    F("rp.lat.pass.small.hi", 0.64, "s", "measured", "build claims L05")
    F("rp.lat.pass.big.lo", 1.21, "s", "measured", "build claims L05")
    F("rp.lat.pass.big.hi", 1.51, "s", "measured", "build claims L05")
    F("rp.boot.fast.lo", 80, "s", "measured", P1 + " Findings 2")
    F("rp.boot.fast.hi", 230, "s", "measured", P1 + " Findings 2")
    F("rp.boot.slow.lo", 10, "min", "measured", P1 + " Findings 2")
    F("rp.boot.slow.hi", 13, "min", "measured", P1 + " Findings 2")
    F("rp.k.regmoves", 300, "register moves per row", "estimated", BF + " section 2")
    F("rp.k.drift", 17, "%", "measured", PF + " section 3 (one 5080 box between two repeats)")
    F("rp.k.tensor.lo", 0.8, "x", "estimated", P2 + " C (tensor cores)")
    F("rp.k.tensor.hi", 1.3, "x", "estimated", P2 + " C")
    F("rp.cv.lo", 4, "%", "derived", PF + " section 2")
    F("rp.cv.hi", 12, "%", "derived", PF + " section 2")
    F("rp.cv.task", 0.1, "%", "derived", PF + " section 2")
    F("rp.vs.lo", 1.3, "x", "derived", SY + " Cost per try")
    F("rp.vs.hi", 1.7, "x", "derived", SY + " Cost per try")
    F("rp.runs.maxh", 2.5, "h", "measured", PF + " section 5")
    F("rp.p2.d5_33", 33, "%", "derived", P2 + " D5")
    F("rp.est.chain_h", 2.2, "h", "estimated", LG1 + " (user 16:30 entry: D=52 ~2.2 h -> ~0.6 h)")
    F("rp.est.rot_h", 0.6, "h", "estimated", LG1 + " (user 16:30 entry)")
    F("rp.suite", 5618, "tests passed", "measured", SY + " Build")
    F("rp.v.slow.a", 8, "", "measured", P2 + " B (slow again 8 times in 18)")
    F("rp.v.slow.b", 18, "", "measured", P2 + " B")
    F("rp.v.slow.c", 1, "", "measured", P2 + " B (1 in 80 after a fast boot)")
    F("rp.v.slow.d", 80, "", "measured", P2 + " B")
    F("rp.audit.d64.s5080.intask", 2077, "USD", "projected", PF + " section 5 (in-task cost x E[W], Salad RTX 5080)")
    F("rp.hits.obs", 3765, "match lines", "measured", SY + " Hit model fit (verified tasks, four D=56 runs)")
    F("rp.hits.exp", 3842, "match lines", "derived", SY + " Hit model fit")
    F("rp.gap.lo", 77, "%", "derived", PF + " section 3 (0.77-0.90 of the autotune rate)")
    F("rp.gap.hi", 90, "%", "derived", PF + " section 3")


def compute():
    """Facts computed here; each names its formula."""
    N = 1024
    H = sum(1.0 / k for k in range(1, N + 1))
    Q = math.sqrt(sum(1.0 / k**2 for k in range(1, N + 1)))
    F("my.H1024", H, "", "derived", "facts.py: sum_{k=1..1024} 1/k")
    F("my.cv_equal", Q / H, "sd/mean", "derived", "facts.py: sqrt(sum 1/k^2)/H_N for N = 1024 equal groups")
    F("my.n_for_5pct", (1.959964 / 0.05) ** 2, "matches", "derived",
      "facts.py: (z_0.975 / 0.05)^2, the Poisson count whose 95% half-width is 5%")
    for D in (52, 56, 64):
        F(f"my.EW{D}.log2", math.log2(1.98581e-3) + D, "log2 tries", "derived",
          f"facts.py: log2(1.98581e-3) + {D}; constant from stats/findings.md section 1 (groups of 3,072-5,120 keys, key_seed 1)")
    F("my.frac.50", -math.log(0.5) / H, "of E[W]", "derived", "facts.py: -ln(1-f)/H_N at f = 0.5")
    F("my.frac.90", -math.log(0.1) / H, "of E[W]", "derived", "facts.py: -ln(1-f)/H_N at f = 0.9")
    F("my.frac.99", -math.log(0.01) / H, "of E[W]", "derived", "facts.py: -ln(1-f)/H_N at f = 0.99")
    # campaign money
    p1, p2, p3, p4 = V("rp.p1.spend"), V("rp.p2.spend"), V("it2.total_usd"), V("d64.cost.total_ledger")
    F("my.spend.total", p1 + p2 + p3 + p4, "USD", "assumed",
      "facts.py: rp.p1.spend + rp.p2.spend + it2.total_usd + d64.cost.total_ledger (lab accounting; Salad price and all billing tails assumed)")
    F("my.cap.total", 100 + 100 + 91 + 500, "USD", "measured", "facts.py: sum of the four approved caps")
    F("my.spend.share", (p1 + p2 + p3 + p4) / 791.0, "fraction", "derived", "facts.py: my.spend.total / my.cap.total")
    F("my.runs.p4.launched", 36, "runs", "measured", "d64-run/programme.jsonl: 36 launch records")
    # item 2 pooled W/E[W] mean
    ws = [V(f"it2.E{i}.W_over_EW") for i in (1, 2, 3, 4)]
    F("my.it2.mean_ratio", sum(ws) / 4, "x E[W]", "derived", "facts.py: mean of it2.E1..E4.W_over_EW")
    old = [V("st.L1-P1"), V("st.L1-D2"), V("st.L1-D4"), V("st.L1-D5")]
    F("my.speedup.goal", old[0] / old[1], "x", "derived", "facts.py: st.L1-P1 / st.L1-D2 (goal clock)")
    # block 5 expected fraction of groups solved and per-group expectation
    lam = 2.0 ** (V("d64.b5.log2_tries") + 16 - 64)
    F("my.b5.lambdaT", lam, "expected matches per group", "derived", "facts.py: 2^(log2 tries + 16 - 64), block 5")
    F("my.b5.frac_expected", 1 - math.exp(-lam), "fraction", "derived", "facts.py: 1 - exp(-my.b5.lambdaT)")
    # D=56 -> 2^x
    F("my.b5.rate_agg", V("d64.b5.log2_tries") - math.log2(V("d64.b5.elapsed_min") * 60), "log2 tries/s", "derived",
      "facts.py: block 5 log2 tries - log2(elapsed seconds); mean aggregate rate over the measured span")
    # watcher for phases 3-4 (not in any ledger)
    F("my.watcher2.usd", 0.009 * 10.0, "USD", "estimated",
      "facts.py: $0.009/h x ~10 h (deployed 2026-12-22 14:57 UTC, deleted ~00:5x UTC on 12-23, per item2/ledger.md and the D=64 SDD ledger); not in any ledger")
    # one-match waits (spec key numbers, recomputed)
    r5080 = 29.45
    F("my.wait.d64.k22.min", 2.0 ** (64 - 22 - r5080) / 60, "min", "derived",
      "facts.py: 2^(64-22-29.45) s / 60; one RTX 5080 at 2^29.45 tries/s, K = 2^22")
    F("my.wait.d52.k22.s", 2.0 ** (52 - 22 - r5080), "s", "derived", "facts.py: 2^(52-22-29.45) s")
    F("my.shoup.pred", 1 / (V("rp.k.mul_share") / 100 * V("rp.k.shoup_ops") / V("rp.k.eo_ops") + V("rp.k.sha_share") / 100) - 1, "fraction", "estimated",
      "facts.py: 1/(mul share x shoup ops/eo ops + SHA-1 share) - 1, from rp.k.mul_share, rp.k.sha_share, rp.k.shoup_ops, rp.k.eo_ops")
    F("my.run1.mps", V("rp.run1.msgs") / 1024.0, "messages per solution", "derived", "facts.py: rp.run1.msgs / 1024")
    F("my.run1.tw", V("r12.run1.tries_searched_mid") / V("r12.run1.expected_tries_EW"), "x E[W]", "derived",
      "facts.py: r12.run1.tries_searched_mid / r12.run1.expected_tries_EW")
    f = FACTS["d64.all.D52.match_ratio"]
    F("my.d52.halfwidth", (f["hi"] - f["lo"]) / 2, "fraction", "derived", "facts.py: half the 95% interval of d64.all.D52.match_ratio")
    F("my.equal_less", 1 - 1 / V("d64.proj.unequal_sizes_over_equal"), "fraction", "derived", "facts.py: 1 - 1/d64.proj.unequal_sizes_over_equal")
    F("my.cost.b2", V("d64.cost.block2.ledger_delta") + V("d64.cost.smoke.ledger_delta"), "USD", "assumed",
      "facts.py: d64.cost.block2.ledger_delta + d64.cost.smoke.ledger_delta (the smoke run is a block-2 entry)")
    F("my.b5.first_out_min", V("d64.b5.solved_t.first_out_s") / 60, "min", "derived", "facts.py: d64.b5.solved_t.first_out_s / 60")
    F("my.b5.last_out_min", V("d64.b5.solved_t.last_out_s") / 60, "min", "derived", "facts.py: d64.b5.solved_t.last_out_s / 60")
    F("my.b5.salad.dead_share", 1 - V("d64.b5.salad.launch_yield"), "fraction", "derived", "facts.py: 1 - d64.b5.salad.launch_yield")
    F("my.b5.vast.dead_share", 1 - V("d64.b5.vast.launch_yield"), "fraction", "derived", "facts.py: 1 - d64.b5.vast.launch_yield")
    F("my.split.gain", V("d64.split.N16384_M256.over_ref") - 1, "fraction", "derived", "facts.py: d64.split.N16384_M256.over_ref - 1")
    F("my.b5.short_factor", 2.0 ** (-V("d64.proj.block5_log2_tries_over_M16_all_solved")), "x", "derived",
      "facts.py: 2^(-d64.proj.block5_log2_tries_over_M16_all_solved)")
    F("my.k3090.pool_drop", 1 - V("d64.k.3090.machines.ratio_2p26_over_le2p24"), "fraction", "derived",
      "facts.py: 1 - d64.k.3090.machines.ratio_2p26_over_le2p24")
    for i, k in ((1, "rp.p1.spend"), (2, "rp.p2.spend"), (3, "it2.total_usd")):
        F(f"my.share.p{i}", V(k) / (91.0 if i == 3 else 100.0), "fraction of cap", "derived", f"facts.py: {k} / the phase cap")
    parts = [float(x) for x in str(V("bd.M05")).split("/")]
    F("my.p2.druns", parts[0], "USD", "assumed", "build claims M05, first part (runs D1-D5)")
    F("my.p2.probes", sum(parts[1:]), "USD", "assumed", "facts.py: sum of the other four parts of build claims M05")
    F("my.tailshare.D1", V("r12.D1.tail_usd") / V("r12.D1.accounted_usd"), "fraction", "assumed", "facts.py: r12.D1.tail_usd / r12.D1.accounted_usd")
    F("my.hp.rows", 11, "card x provider pairs", "measured", "research/20-live-tasks/hardware-probes.md section 3: rows of the summary table, the repeated 5070 Ti host counted once")
    # phase 4: tails and the pooled solved-group check
    summ = json.load(open(RUN / "programme/analysis/all/summary.json"))
    F("my.p4.tail", sum(r["tail_usd"]["value"] for r in summ["runs"]), "USD", "assumed",
      "facts.py: sum of tail_usd over the 34 runs of d64-run/programme/analysis/all/summary.json")
    F("my.p4.rented", sum(r["rented_usd"]["value"] for r in summ["runs"]), "USD", "assumed",
      "facts.py: sum of rented_usd over the 34 runs of summary.json")
    last = {}
    for r in csv.DictReader(open(RUN / "programme/analysis/all/solved_groups_t.csv")):
        last[r["run"]] = r
    O = E = Var = 0.0
    n = pos = 0
    for run, r in last.items():
        o, e, hi, N = int(r["cum_solved_observed"]), float(r["cum_solved_expected"]), float(r["band_hi"]), int(r["N"])
        if r["lower_bound"] == "True" or not (0.02 < e / N < 0.98):
            continue
        sd = (hi - e) / 1.96
        O += o; E += e; Var += sd * sd; n += 1; pos += o > e
    z = (O - E) / math.sqrt(Var)
    src = ("facts.py: last row per run of d64-run/programme/analysis/all/solved_groups_t.csv; runs kept where the count is not a "
           "lower bound (lower_bound False) and the expected fraction solved is between 2% and 98%; sd per run = (band_hi - expected)/1.96; "
           "z = (sum observed - sum expected)/sqrt(sum sd^2)")
    F("my.solved.n", n, "runs", "derived", src)
    F("my.solved.pos", pos, "runs above expectation", "derived", src)
    F("my.solved.obs", O, "solved groups", "measured", src)
    F("my.solved.exp", E, "solved groups", "derived", src)
    F("my.solved.ratio", O / E, "observed/expected", "derived", src)
    F("my.solved.z", z, "standard deviations", "derived", src)
    F("my.solved.p", math.erfc(abs(z) / math.sqrt(2)), "two-sided P", "derived", src + "; normal approximation")
    F("my.unit.c40", 2.0**40 / 1e12, "", "derived", "facts.py: 2^40 / 10^12, converts $ per 10^12 tries to $ per 2^40 tries")


def build_all():
    load_claims()
    rs = load_run_summary()
    load_d64()
    prog = load_programme()
    it2 = load_item2()
    load_hand()
    compute()
    return {"run_summary": rs, "programme": prog, "item2": it2, "card_value": load_card_value()}


if __name__ == "__main__":
    build_all()
    print(len(FACTS), "facts")
