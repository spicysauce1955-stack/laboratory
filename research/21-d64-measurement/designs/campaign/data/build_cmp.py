#!/usr/bin/env python3
"""Rebuild the campaign-wide datasets, figures and facts (front matter, section "Across the
campaign" and the appendix).

Writes (next to this script): cmp.json, cmp-figures.json, cmp-facts.json, cmp-runs.json.
With --appendix-a it also prints the markdown table of Appendix A (every run) to stdout.

Reads only (nothing outside this folder is written):
  the other parts' outputs in this folder: p1-facts.json, p2-facts.json, en-facts.json,
      d64-facts.json, p1-runs.json, p2-runs.json, en-runs.json, d64-runs.json, d64.json
      (dataset d64_cost_by_block);
  ERUNS = <e-run>/runs/<run_id>/fleet_state.json of E1-E4 (machine time and assumed tail of each
      rental: billed_dph x (ended_at - rented_at), and billed_dph x billing tail; the tail is
      1,860 s on Salad and 600 s on Vast, the lab's rules);
  the ledgers quoted in SOURCES below (values copied as constants, each with its file and line).

Run with the system python3 (stdlib only):
  python3 research/21-d64-measurement/designs/campaign/data/build_cmp.py [--appendix-a]
Output is deterministic.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path

OUT = Path(__file__).resolve().parent
WT = Path("/home/user/.superset/projects/laboratory/.worktrees")
ERUNS = WT / "e-run/runs"
PERF_CLAIMS = WT / "hit-stats/.superpowers/handoff-2026-12-22/facts/perf/claims.csv"
E_RUNS = [("E1", "20261222-145947-e21b88"), ("E2", "20261222-145839-a37830"),
          ("E3", "20261222-163515-8c744e"), ("E4", "20261222-175056-cbb33b")]
TAIL_S = {"salad": 1860.0, "vast": 600.0, "runpod": 300.0}

# Values read from ledgers that no other part's facts file carries (file:line given).
SOURCES = {
    "droplet_price": (0.009, "$/h", "research/20-live-tasks/spend.md:12 (s-1vcpu-1gb, $0.009/h)"),
    "droplet2_start": ("2026-12-22T14:57:00Z", "UTC",
                       "hit-stats/.superpowers/handoff-2026-12-22/item2/ledger.md:7 "
                       "(deployed 14:57-14:59 UTC)"),
    "droplet2_end": ("2026-12-23T00:50:00Z", "UTC",
                     "measure/.superpowers/sdd/2026-12-22-powchain-d64-measurement/"
                     "progress.md:315 ('Watcher droplet 632716679 deleted; confirmed gone "
                     "00:5x'): the end is a lower bound, deleted between 00:50 and 00:59"),
    "en_ledger": (64.07, "USD", "hit-stats/.superpowers/handoff-2026-12-22/item2/ledger.md:16"),
    "caps": ({"p1": 100.0, "p2": 100.0, "en": 91.0, "d64": 500.0}, "USD",
             "phase 1: p1.money.cap; phase 2: p2.cap; phase 3: en.cost.cap_usd; "
             "phase 4: d64.cost.cap"),
}

PHASES = [
    ("p1", 1, "Phase 1: proof of concept"),
    ("p2", 2, "Phase 2: vendors, kernels, hardware"),
    ("en", 3, "Phase 3: slow D=56 endings"),
    ("d64", 4, "Phase 4: D=64 measurement"),
]
DROPLETS = "Watcher droplets"


def load(name: str):
    return json.loads((OUT / name).read_text())


def ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def fisher_sf(ps: list[float]) -> tuple[float, float, int]:
    """Fisher's combined one-sided p: chi2 = -2 sum ln p on 2n df (closed form for even df)."""
    x = -2.0 * sum(math.log(p) for p in ps)
    n = len(ps)
    half = x / 2.0
    term, s = 1.0, 1.0
    for k in range(1, n):
        term *= half / k
        s += term
    return x, math.exp(-half) * s, 2 * n


def main() -> int:
    F: dict[str, dict] = {}
    for p in ("p1", "p2", "en", "d64"):
        F.update(load(f"{p}-facts.json"))

    def fv(k: str) -> float:
        v = F[k]["value"]
        return float(v)

    facts: dict[str, dict] = {}

    def fact(k, value, unit, basis, source, **extra):
        d = {"value": value, "unit": unit, "basis": basis, "source": source}
        d.update(extra)
        facts["cmp." + k] = d

    # ------------------------------------------------------------------ runs, merged
    runs_rows = []
    cols = None
    per_phase_n = {}
    for key, num, plabel in PHASES:
        ds = next(iter(load(f"{key}-runs.json").values()))
        cols = ds["columns"]
        n = 0
        for r in ds["rows"]:
            row = dict(zip(cols, r))
            grp = plabel
            if row["mode"] == "infrastructure":
                grp = DROPLETS
            else:
                n += 1
            runs_rows.append([*r, grp])
        per_phase_n[key] = n
    # the second watcher droplet: in no part's runs file and in no accounted total
    d2s, d2e = SOURCES["droplet2_start"][0], SOURCES["droplet2_end"][0]
    d2_hours = (ts(d2e) - ts(d2s)).total_seconds() / 3600
    d2_usd = SOURCES["droplet_price"][0] * d2_hours
    runs_rows.append([
        "lab-fleet-watcher-20261222T145713Z", "fleet watcher droplet (phases 3 and 4)", 3, d2s,
        d2e, None, "infrastructure", None, "DigitalOcean droplet `632716679`", 1,
        "end Salad machines of a silent loop", "deleted after block 5",
        round(d2_hours * 60, 1), round(d2_usd, 4),
        "deployed 14:57-14:59 for the slow-endings runs, handed to the D=64 session, deleted "
        "00:50-00:59 (end is a lower bound); spend estimated at the listed $0.009/h; in no "
        "part's accounted spend", DROPLETS])
    run_cols = cols + ["group"]
    runs_rows.sort(key=lambda r: (r[-1] == DROPLETS, r[3] or "", r[0]))
    n_runs = sum(per_phase_n.values())
    fact("runs.total", n_runs, "runs", "measured",
         "rows of p1-runs, p2-runs, en-runs, d64-runs (watcher droplets not counted)")
    for key, _, _ in PHASES:
        fact(f"runs.{key}", per_phase_n[key], "runs", "measured", f"rows of {key}-runs.json")
    starts = [r[3] for r in runs_rows if r[-1] != DROPLETS and r[3]]
    ends = [r[4] for r in runs_rows if r[-1] != DROPLETS and r[4]]
    span_h = (ts(max(ends)) - ts(min(starts))).total_seconds() / 3600
    fact("span.hours", span_h, "h", "measured", f"first run start {min(starts)} to last run end "
         f"{max(ends)} (runs files)")

    # ------------------------------------------------------------------ E1-E4 split
    e_split = {}
    e_prov: dict[str, set] = {}
    for lab, rid in E_RUNS:
        st = json.loads((ERUNS / rid / "fleet_state.json").read_text())
        end = ts(st["observed_at"])
        rented = tail = 0.0
        for m in st["machines"].values():
            dph = m.get("billed_dph")
            if dph is None:
                dph = (m.get("offer_dph") or 0.0) * 1.10
            a = ts(m["rented_at"])
            b = ts(m["ended_at"]) if m.get("ended_at") else end
            rented += dph * (b - a).total_seconds() / 3600
            ts_ = m.get("billing_tail_s") or TAIL_S[m["provider"]]
            tail += dph * ts_ / 3600
        spent = fv(f"en.{lab}.spent_usd")
        assert abs(rented + tail - spent) < 0.005, (lab, rented, tail, spent)
        e_split[lab] = (rented, tail)
        e_prov[lab] = {m["provider"] for m in st["machines"].values()}
        src = f"e-run/runs/{rid}/fleet_state.json (billed_dph x rented time; x tail)"
        fact(f"en.{lab}.machine", rented, "USD", "derived", src)
        fact(f"en.{lab}.tail", tail, "USD", "assumed", src + "; tail assumed")
    fact("en.E2.reproduced", 1, "flag", "derived",
         "E2 machine + Vast tail (600 s) reproduce manifest fleet.spent_usd to the cent")

    # ------------------------------------------------------------------ spend by phase
    p1_machine_runs = fv("p1.cost.total.machine") - fv("p1.cost.watcher.machine")
    salad_e = sum(e_split[x][1] for x in ("E1", "E3", "E4"))
    vast_e = e_split["E2"][1]
    mach_e = sum(v[0] for v in e_split.values())
    cb = next(iter([load("d64.json")["d64_cost_by_block"]]))
    cbc = cb["columns"]
    d64s = {c: sum(r[cbc.index(c)] for r in cb["rows"])
            for c in ("salad_rented_usd", "salad_tail_usd", "vast_rented_usd", "vast_tail_usd")}
    spend = {
        "p1": {"machine": p1_machine_runs, "salad_tail": fv("p1.cost.total.salad_tail"),
               "other_tail": fv("p1.cost.total.other_tail")},
        "p2": {"machine": fv("p2.spend.machine"), "salad_tail": fv("p2.spend.tail_salad"),
               "other_tail": fv("p2.spend.tail_vast_runpod")},
        "en": {"machine": mach_e, "salad_tail": salad_e, "other_tail": vast_e},
        "d64": {"machine": d64s["salad_rented_usd"] + d64s["vast_rented_usd"],
                "salad_tail": d64s["salad_tail_usd"], "other_tail": d64s["vast_tail_usd"]},
    }
    part_total = {"p1": fv("p1.money.total_manifests"), "p2": fv("p2.spend.accounted"),
                  "en": fv("en.cost.total_usd"), "d64": fv("d64.cost.manifest_sum_all")}
    ledger = {"p1": fv("p1.money.total_ledger"), "p2": fv("p2.spend.ledger"),
              "en": SOURCES["en_ledger"][0], "d64": fv("d64.cost.total_ledger")}
    droplet1 = fv("p1.cost.watcher.accounted")
    caps = SOURCES["caps"][0]
    spend_rows = []
    labels = {"p1": "Phase 1", "p2": "Phase 2", "en": "Phase 3", "d64": "Phase 4"}
    comp = [("machine", "Machine time"), ("salad_tail", "Assumed Salad tail"),
            ("other_tail", "Assumed Vast and RunPod tails")]
    for key, _, _ in PHASES:
        s = spend[key]
        runs_total = s["machine"] + s["salad_tail"] + s["other_tail"]
        for c, cl in comp:
            spend_rows.append([labels[key], cl, s[c]])
            fact(f"cost.{key}.{c}", s[c], "USD",
                 "derived" if c == "machine" else "assumed",
                 {"p1": "p1.cost.total.* less the watcher droplet (p1.cost.watcher.*)",
                  "p2": "p2.spend.machine, p2.spend.tail_salad, p2.spend.tail_vast_runpod",
                  "en": "E1-E4 fleet_state.json (see cmp.en.*)",
                  "d64": "d64.json d64_cost_by_block (analysis/all/machines.csv)"}[key])
        fact(f"cost.{key}.tails", s["salad_tail"] + s["other_tail"], "USD", "assumed",
             "the phase's assumed tails, Salad and others")
        fact(f"cost.{key}.runs", runs_total, "USD", "derived",
             "machine time + assumed tails, this phase's runs")
        fact(f"cost.{key}.part_total", part_total[key], "USD", "derived",
             "the part's own accounted total (manifests)")
        fact(f"cost.{key}.ledger", ledger[key], "USD", "derived",
             {"p1": "p1.money.total_ledger (spend.md rows re-added)",
              "p2": "p2.spend.ledger", "en": SOURCES["en_ledger"][2],
              "d64": "d64.cost.total_ledger (programme.jsonl)"}[key])
        fact(f"cost.{key}.cap", caps[key], "USD", "measured", SOURCES["caps"][2])
        fact(f"cost.{key}.share_of_cap", part_total[key] / caps[key], "fraction", "derived",
             "part total / cap")
        fact(f"cost.{key}.runs_share_of_cap", runs_total / caps[key], "fraction", "derived",
             "the phase's runs (machine time + assumed tails) / cap")
    # The watcher droplets ($0.21, facts cmp.cost.droplet1/2) are not a row here: CMP-F2 draws the
    # four phases, and the chart library builds a stack's legend from every row, filtered or not.
    fact("cost.droplet1", droplet1, "USD", "derived",
         "p1.cost.watcher.accounted (listed $0.009/h x 13.3 h; spend.md:12)")
    fact("cost.droplet2", d2_usd, "USD", "estimated",
         f"{SOURCES['droplet_price'][2]} x {d2_hours:.2f} h ({SOURCES['droplet2_start'][2]}; "
         f"{SOURCES['droplet2_end'][2]})")
    fact("cost.droplet2_hours", d2_hours, "h", "measured", "droplet 2 start to deletion (lower bound)")
    fact("cost.droplet_price", SOURCES["droplet_price"][0], "$/h", "measured",
         SOURCES["droplet_price"][2])
    tot = {c: sum(spend[k][c] for k in spend) for c in ("machine", "salad_tail", "other_tail")}
    runs_all = sum(tot.values())
    # CMP-F2's fifth bar: every run of the campaign, so the Salad-tail callout points at the
    # $57.03 it names (round 2c, critic-fable-figures m3)
    for c, cl in comp:
        spend_rows.append(["All runs", cl, tot[c]])
    parts_all = sum(part_total.values())
    ledger_all = sum(ledger.values())
    fact("cost.machine", tot["machine"], "USD", "derived", "sum of cmp.cost.*.machine")
    fact("cost.salad_tail", tot["salad_tail"], "USD", "assumed", "sum of cmp.cost.*.salad_tail")
    fact("cost.other_tail", tot["other_tail"], "USD", "assumed", "sum of cmp.cost.*.other_tail")
    fact("cost.tails", tot["salad_tail"] + tot["other_tail"], "USD", "assumed",
         "sum of the assumed tails")
    fact("cost.runs", runs_all, "USD", "derived", "every run, machine time + assumed tails")
    fact("cost.parts", parts_all, "USD", "derived",
         "sum of the four parts' own totals (phase 1's includes droplet 1)")
    fact("cost.all", parts_all + d2_usd, "USD", "estimated",
         "parts' totals + droplet 2 (estimated)")
    fact("cost.ledgers", ledger_all, "USD", "derived", "sum of the four ledger totals")
    fact("cost.ledger_vs_parts", parts_all - ledger_all, "USD", "derived", "parts - ledgers")
    fact("cost.p1.ledger_gap", part_total["p1"] - ledger["p1"], "USD", "derived",
         "phase 1 manifests - ledger (Salad re-check entered as ~0.05, recorded 0.1347)")
    fact("cost.caps", sum(caps.values()), "USD", "derived", "sum of the four caps")
    fact("cost.share_of_caps", parts_all / sum(caps.values()), "fraction", "derived",
         "parts' totals / caps")
    fact("cost.salad_tail_share", tot["salad_tail"] / runs_all, "fraction", "derived",
         "assumed Salad tails / every run's accounted spend")
    fact("cost.tail_share", (tot["salad_tail"] + tot["other_tail"]) / runs_all, "fraction",
         "derived", "assumed tails / every run's accounted spend")
    fact("cost.machine_share", tot["machine"] / runs_all, "fraction", "derived",
         "machine time / every run's accounted spend")
    fact("cost.salad_tail_x0", parts_all - tot["salad_tail"], "USD", "derived",
         "parts' totals if Salad billed no tail")
    fact("cost.salad_tail_x2", parts_all + tot["salad_tail"], "USD", "derived",
         "parts' totals if Salad's tail were twice the assumed 1,860 s")
    # the same scenarios on the runs' basis (plan section 2: the campaign's spend is cmp.cost.runs)
    fact("cost.salad_tail_x0_runs", runs_all - tot["salad_tail"], "USD", "derived",
         "every run's spend if Salad billed no tail: cmp.cost.runs - cmp.cost.salad_tail")
    fact("cost.salad_tail_x2_runs", runs_all + tot["salad_tail"], "USD", "derived",
         "every run's spend if Salad's tail were twice the assumed 1,860 s: cmp.cost.runs + cmp.cost.salad_tail")
    fact("cost.droplets", droplet1 + d2_usd, "USD", "estimated", "droplet 1 + droplet 2")
    fact("cost.salad_tail_pre_d64", tot["salad_tail"] - spend["d64"]["salad_tail"], "USD",
         "assumed", "phases 1-3 Salad tails")
    fact("cost.salad_tail_pre_en", spend["p1"]["salad_tail"] + spend["p2"]["salad_tail"], "USD",
         "assumed", "phases 1-2 Salad tails (SYNTHESIS: $21.59)")
    fact("cost.p12.machine", spend["p1"]["machine"] + spend["p2"]["machine"] + droplet1, "USD",
         "derived", "phases 1-2 machine time with droplet 1 (SYNTHESIS: $81.10)")
    fact("cost.p12.parts", part_total["p1"] + part_total["p2"], "USD", "derived",
         "phases 1-2 manifests (check-summary A5c: $109.92)")
    fact("cost.p12.ledger", ledger["p1"] + ledger["p2"], "USD", "derived",
         "phases 1-2 ledgers (SYNTHESIS: $109.84)")

    # reconciliation rows (one per phase)
    recon_rows = []
    for key, _, _ in PHASES:
        s = spend[key]
        r = s["machine"] + s["salad_tail"] + s["other_tail"]
        drop = droplet1 if key == "p1" else 0.0
        recon_rows.append([labels[key], round(s["machine"], 4), round(s["salad_tail"], 4),
                           round(s["other_tail"], 4), round(r, 4), round(drop, 4),
                           round(part_total[key], 4), round(ledger[key], 4), caps[key]])

    # ------------------------------------------------------------------ cost per 2^40 tries
    def per40(usd, log2t):
        return usd / 2 ** (log2t - 40)

    cpt = []  # run, phase, D, machine, accounted, tries basis
    cpt.append(["P1-D56", "Phase 1", 56, fv("p1.d56.usd2p40_machine"),
                fv("p1.d56.usd2p40_accounted"), "searched (4% estimated)"])
    for r, k_lt, k_m, k_a, k_e in (
            ("D2", "p2.d2.log2_tries_searched", "p2.d2.usd40_machine", "p2.d2.accounted",
             "p2.d2.est_share_pct"),
            ("D4", "p2.d4.log2_tries_searched", "p2.d4.usd40_machine", "p2.d4.accounted",
             "p2.d4.est_share_pct")):
        lt = fv(k_lt)
        cpt.append([r, "Phase 2", 56, fv(k_m), per40(fv(k_a), lt),
                    f"searched ({fv(k_e):.0f}% estimated)"])
    cpt.append(["D5", "Phase 2", 56, fv("p2.d5.usd40_machine"), fv("p2.d5.usd40_accounted"),
                f"searched ({fv('p2.d5.est_share_pct'):.0f}% estimated)"])
    for lab, _ in E_RUNS:
        lt = fv(f"en.{lab}.tries_log2")
        cpt.append([lab, "Phase 3", 56, per40(e_split[lab][0], lt), fv(f"en.{lab}.usd_per_2p40"),
                    "measured stat-line tries"])
    lt5 = fv("d64.b5.log2_tries")
    cpt.append(["Block 5", "Phase 4", 64, per40(fv("d64.cost.block5.rented_no_tail"), lt5),
                per40(fv("d64.cost.block5.ledger_delta"), lt5), "measured stat-line tries"])
    for row in cpt:
        k = row[0].lower().replace(" ", "").replace("-", "")
        fact(f"cpt.{k}.machine", row[3], "USD per 2^40 tries", "derived",
             "machine $ / (tries / 2^40)")
        fact(f"cpt.{k}.accounted", row[4], "USD per 2^40 tries", "derived",
             "accounted $ / (tries / 2^40); tails assumed")
    # providers each run rented (CMP-F4 colours its bars by them)
    def mix(salad, vast):
        assert salad or vast
        return "Salad and Vast" if salad and vast else "Salad only" if salad else "Vast only"
    p2d = load("p2.json")["p2_params_d"]
    p2prov = {r[0]: r[p2d["columns"].index("providers")] for r in p2d["rows"]}
    vendor_mix = {
        "P1-D56": mix(fv("p1.d56.rented_salad") > 0, fv("p1.d56.rented_vast") > 0),
        "D2": mix(fv("p2.d2.rented_salad") > 0, fv("p2.d2.rented_vast") > 0),
        "D4": mix("salad" in p2prov["D4"], "vast" in p2prov["D4"]),
        "D5": mix("salad" in p2prov["D5"], "vast" in p2prov["D5"]),
        "Block 5": mix(fv("d64.cost.block5.salad") > 0, fv("d64.cost.block5.vast") > 0),
    }
    for lab, _ in E_RUNS:
        assert e_prov[lab] <= {"salad", "vast"}, (lab, e_prov[lab])
        vendor_mix[lab] = mix("salad" in e_prov[lab], "vast" in e_prov[lab])
    assert vendor_mix["E2"] == "Vast only" and vendor_mix["P1-D56"] == "Salad and Vast"
    display = {"Block 5": "D=64 main run"}
    cpt_ds_rows = []
    for row in cpt:
        name = display.get(row[0], row[0])
        cpt_ds_rows.append([name, row[1], "Machine time", round(row[3], 5), row[5],
                            vendor_mix[row[0]]])
        cpt_ds_rows.append([name, row[1], "Accounted (with assumed tails)",
                            round(row[4], 5), row[5], vendor_mix[row[0]]])

    # ------------------------------------------------------------------ rate per card
    def rate(label, card, provider, kernel, run, phase, k, lo=None, hi=None, n=None, method=""):
        v = fv(k)
        lo_v = fv(lo) if lo else None
        hi_v = fv(hi) if hi else None
        return [label, card, provider, kernel, run, phase, round(v, 4),
                None if lo_v is None else round(lo_v, 4), None if hi_v is None else round(hi_v, 4),
                n, method, k]

    def rate_ci(label, card, provider, kernel, run, phase, k, method):
        v = F[k]
        return [label, card, provider, kernel, run, phase, round(float(v["value"]), 4),
                round(float(v["ci_lo"]), 4) if v.get("ci_lo") is not None else None,
                round(float(v["ci_hi"]), 4) if v.get("ci_hi") is not None else None,
                v.get("n"), method, k]

    IT, SU = "in-task (verified tasks)", "sustained (stat lines)"
    # machines behind the phase-1 rates: the audit's card-rate claims (n = "k machines / t tasks");
    # run 1's rate is the run's tries over its machines' search time, all 11 rented machines
    import csv as _csv
    perf_n = {}
    with open(PERF_CLAIMS, newline="") as fh:
        for row in _csv.DictReader(fh):
            if row["id"].startswith("card.") and row["id"].endswith(".rate"):
                perf_n[row["id"]] = int(row["n"].split()[0])
    cr = [
        rate("run 1, Vast, mont32", "RTX 4080", "Vast", "mont32", "run 1", "Phase 1",
             "p1.run1.card_rate_log2", n=int(fv("p1.run1.machines_rented")),
             method="in-task (run's tries over its machines' search time)"),
        rate("R0, Vast, mont32 (1 machine)", "RTX 5080", "Vast", "mont32", "R0", "Phase 1",
             "p1.r0.rate_log2", n=1, method=IT),
        rate("run 5, Vast, mont32", "RTX 5080", "Vast", "mont32", "run 5", "Phase 1",
             "p1.run5.vast_rate_log2", "p1.run5.vast_rate_lo_log2", "p1.run5.vast_rate_hi_log2",
             n=perf_n["card.run5.vast.RTX5080.rate"], method=IT),
        rate("R0b, Vast, eo (1 machine)", "RTX 5080", "Vast", "eo", "R0b", "Phase 1",
             "p1.r0b.rate_log2", n=1, method=IT),
        rate("P1-D56, Vast, eo", "RTX 5080", "Vast", "eo", "P1-D56", "Phase 1",
             "p1.d56.vast_rate_log2", "p1.d56.vast_rate_lo_log2", "p1.d56.vast_rate_hi_log2",
             n=perf_n["card.P1-D56.vast.RTX5080.rate"], method=IT),
        rate("P1-D56, Salad, eo", "RTX 5080", "Salad", "eo", "P1-D56", "Phase 1",
             "p1.d56.salad_rate_log2", "p1.d56.salad_rate_lo_log2", "p1.d56.salad_rate_hi_log2",
             n=perf_n["card.P1-D56.salad.RTX5080.rate"], method=IT),
        rate("D2, Vast, shoup", "RTX 5080", "Vast", "shoup", "D2", "Phase 2",
             "p2.rate.d2_5080_vast_log2", "p2.rate.d2_5080_vast_log2_lo",
             "p2.rate.d2_5080_vast_log2_hi", n=fv("p2.rate.d2_5080_vast_n"), method=IT),
        rate("D2, Salad, shoup", "RTX 5080", "Salad", "shoup", "D2", "Phase 2",
             "p2.rate.d2_5080_salad_log2", "p2.rate.d2_5080_salad_log2_lo",
             "p2.rate.d2_5080_salad_log2_hi", n=fv("p2.rate.d2_5080_salad_n"), method=IT),
        rate("D4, Salad, shoup", "RTX 5080", "Salad", "shoup", "D4", "Phase 2",
             "p2.rate.d4_5080_salad_log2", "p2.rate.d4_5080_salad_log2_lo",
             "p2.rate.d4_5080_salad_log2_hi", n=fv("p2.rate.d4_5080_salad_n"), method=IT),
        rate("D5, Salad, shoup + pipe", "RTX 5080", "Salad", "shoup + pipe", "D5", "Phase 2",
             "p2.rate.d5_5080_salad_log2", "p2.rate.d5_5080_salad_log2_lo",
             "p2.rate.d5_5080_salad_log2_hi", n=fv("p2.rate.d5_5080_salad_n"), method=IT),
        rate_ci("Block 5, Vast, shoup + pipe", "RTX 5080", "Vast", "shoup + pipe", "block 5",
                "Phase 4", "d64.b5.vast.rate", SU),
        rate_ci("Block 5, Salad, shoup + pipe", "RTX 5080", "Salad", "shoup + pipe", "block 5",
                "Phase 4", "d64.b5.salad.rate", SU),
        rate("D4, Salad, eo", "RTX 3090", "Salad", "eo", "D4", "Phase 2",
             "p2.rate.d4_3090_salad_log2", "p2.rate.d4_3090_salad_log2_lo",
             "p2.rate.d4_3090_salad_log2_hi", n=fv("p2.rate.d4_3090_salad_n"), method=IT),
        rate("D5, Salad, shoup + pipe_csb_fence", "RTX 3090", "Salad", "shoup + pipe_csb_fence",
             "D5", "Phase 2", "p2.rate.d5_3090_salad_log2", "p2.rate.d5_3090_salad_log2_lo",
             "p2.rate.d5_3090_salad_log2_hi", n=fv("p2.rate.d5_3090_salad_n"), method=IT),
        rate_ci("Block 3, Salad, K = 2^22", "RTX 3090", "Salad", "shoup + pipe_csb_fence",
                "block 3", "Phase 4", "d64.k.3090.K22.N1024.rate", SU),
        rate_ci("Block 2, Salad, D=52", "RTX 3090", "Salad", "shoup + pipe_csb_fence", "block 2",
                "Phase 4", "d64.hw.3090.salad.D52.rate", SU),
        rate_ci("Block 2, Salad, D=64", "RTX 3090", "Salad", "shoup + pipe_csb_fence", "block 2",
                "Phase 4", "d64.hw.3090.salad.D64.rate", SU),
    ]
    # the report's kernel numbers: 1 mont32, 2 eo, 3 shoup, 4 shoup + the lookup schedule
    KNO = {"mont32": 1, "eo": 2, "shoup": 3, "shoup + pipe": 4, "shoup + pipe_csb_fence": 4}
    cr = [r + [KNO[r[3]]] for r in cr]
    rate_cols = ["label", "card", "provider", "kernel", "run", "phase", "log2_rate", "lo", "hi",
                 "n", "method", "fact", "kernel_no"]
    # derived gains (ratios of rates; log2 differences)
    g5080_mont_shoup_pipe = 2 ** (fv("p2.rate.d5_5080_salad_log2") - fv("p1.run5.vast_rate_log2"))
    g5080_eo = 2 ** (fv("p1.d56.salad_rate_log2") - fv("p1.run5.vast_rate_log2"))
    g5080_b5 = 2 ** (fv("d64.b5.salad.rate") - fv("p2.rate.d5_5080_salad_log2"))
    g3090_b3 = 2 ** (fv("d64.k.3090.K22.N1024.rate") - fv("p2.rate.d5_3090_salad_log2"))
    fact("rate.5080.mont32_to_shoup_pipe", g5080_mont_shoup_pipe, "x", "derived",
         "2^(p2.rate.d5_5080_salad_log2 - p1.run5.vast_rate_log2); different hosts and vendors")
    fact("rate.5080.mont32_to_eo", g5080_eo, "x", "derived",
         "2^(p1.d56.salad_rate_log2 - p1.run5.vast_rate_log2)")
    fact("rate.5080.mont32_to_eo_vast", 2 ** (fv("p1.d56.vast_rate_log2") - fv("p1.run5.vast_rate_log2")), "x",
         "derived", "2^(p1.d56.vast_rate_log2 - p1.run5.vast_rate_log2); same vendor, different hosts")
    fact("rate.5080.d5_to_b5_salad", g5080_b5, "x", "derived",
         "2^(d64.b5.salad.rate - p2.rate.d5_5080_salad_log2); in-task against sustained")
    fact("rate.3090.d5_to_b3", g3090_b3, "x", "derived",
         "2^(d64.k.3090.K22.N1024.rate - p2.rate.d5_3090_salad_log2)")

    # ------------------------------------------------------------------ every D=56 run
    d56 = []
    pri = [("P1-D56", "P1", "Phase 1", "1", "20261221-175959-dcc264"),
           ("D2", "D2", "Phase 2", "1", "20261221-203415-f5e513"),
           ("D4", "D4", "Phase 2", "1", "20261221-231839-20e3bf"),
           ("D5", "D5", "Phase 2", "1", "20261222-015309-78a1a8")]
    for name, k, ph, seed, rid in pri:
        pct = fv(f"en.prior.{k}.pct")
        d56.append([name, ph, seed, int(fv(f"en.prior.{k}.rented")), fv(f"en.prior.{k}.goal_min"),
                    fv(f"en.prior.{k}.w_over_ew"), pct, 1 - pct / 100,
                    fv(f"en.prior.{k}.est_share"), fv(f"en.prior.{k}.end_ratio"),
                    "calibrated effective tries (partly estimated)", "selected"])
    for lab, rid in E_RUNS:
        d56.append([lab, "Phase 3", str(int(fv(f"en.{lab}.key_seed"))), int(fv(f"en.{lab}.rented")),
                    fv(f"en.{lab}.goal_min"), fv(f"en.{lab}.w_over_ew"), fv(f"en.{lab}.pct"),
                    fv(f"en.{lab}.upper_tail_p"), fv(f"en.{lab}.tail_share_w"),
                    fv(f"en.{lab}.end_ratio"), "measured stat-line tries", "pre-registered"])
    d56_cols = ["run", "phase", "key_seed", "machines_rented", "goal_min", "w_over_ew",
                "percentile", "upper_tail_p", "estimated_share", "end_ratio", "basis", "set",
                "estimated_share_pct"]
    x8, p8, df8 = fisher_sf([r[7] for r in d56])
    x4, p4, _ = fisher_sf([r[7] for r in d56[:4]])
    xE, pE, _ = fisher_sf([r[7] for r in d56[4:]])
    fact("d56.fisher_all8.p", p8, "p", "derived",
         "Fisher's combination of the eight upper-tail p (1 - percentile); en.prior.*.pct, "
         "en.E*.upper_tail_p", chi2=x8, df=df8)
    fact("d56.fisher_all8.chi2", x8, "chi2", "derived", "as cmp.d56.fisher_all8.p", n=8)
    fact("d56.fisher_prior.p", p4, "p", "derived",
         "Fisher over P1-D56, D2, D4, D5 from their percentiles (en.prior.fisher_p, 8.6e-4, was "
         "from 50,000 simulations)")
    fact("d56.fisher_E.p", pE, "p", "derived", "Fisher over E1-E4 (reproduces en.verdict.fisher_p)")
    m8 = sum(r[5] for r in d56) / 8
    mE = sum(r[5] for r in d56[4:]) / 4
    mP = sum(r[5] for r in d56[:4]) / 4
    fact("d56.mean_w_all8", m8, "x E[W]", "derived", "mean of the eight W/E[W]")
    fact("d56.mean_w_prior", mP, "x E[W]", "derived", "mean over P1-D56, D2, D4, D5")
    fact("d56.mean_w_E", mE, "x E[W]", "derived", "mean over E1-E4")
    cv = fv("en.law.cv")
    fact("d56.mean_w_all8_sd", cv / math.sqrt(8), "x E[W]", "derived",
         "law's sd of a mean of 8 runs: en.law.cv / sqrt(8)")
    above95 = sum(1 for r in d56 if r[6] > 95)
    fact("d56.above_p95", above95, "runs", "derived", "runs above the law's 95th percentile")
    fact("d56.runs", len(d56), "runs", "measured", "P1-D56, D2, D4, D5, E1-E4")

    # ------------------------------------------------------------------ chain vs rotate
    fact("modes.msgs_rotate_max", max(fv("p2.d1.msgs_per_solution"), fv("p1.r1.msgs_per_solution"),
                                      fv("p1.run3.msgs_per_solution")),
         "messages per solution", "measured", "max over the rotate runs of phases 1-2")
    hl = [fv(f"en.{x}.hit_lines") for x, _ in E_RUNS]
    fact("modes.en_hit_lines_per_solution_lo", min(hl) / 1024, "messages per solution", "derived",
         "en.E*.hit_lines / 1,024")
    fact("modes.en_hit_lines_per_solution_hi", max(hl) / 1024, "messages per solution", "derived",
         "en.E*.hit_lines / 1,024")

    # ------------------------------------------------------------------ source facts
    # Numbers the parts print that their own facts files do not carry, read here from the
    # read-only sources so that the fact check can match them.
    import csv
    import re
    fact("year", 2026, "year", "measured", "the campaign's dates (21-23 December 2026)")
    fact("cost.p12.tails", spend["p1"]["salad_tail"] + spend["p1"]["other_tail"]
         + spend["p2"]["salad_tail"] + spend["p2"]["other_tail"], "USD", "assumed",
         "phases 1-2 assumed tails (SYNTHESIS: $28.82)")
    meas = (WT / "measure/scripts/powchain_measure.py").read_text()
    boot = int(re.search(r"^BOOT_B = (\d+)", meas, re.M).group(1))
    fact("src.d64.bootstrap_resamples", boot, "resamples", "measured",
         "measure/scripts/powchain_measure.py BOOT_B (95% percentile bootstrap over machines)")
    perf_src = (WT / "hit-stats/.superpowers/handoff-2026-12-22/facts/perf/scripts/card_rates.py").read_text()
    boot_p12 = int(re.search(r"^B = (\d+)", perf_src, re.M).group(1))
    fact("src.p12.bootstrap_resamples", boot_p12, "resamples", "measured",
         "hit-stats/.superpowers/handoff-2026-12-22/facts/perf/scripts/card_rates.py B (bootstrap over"
         " machines of the phase 1-2 audit)")
    plan = json.loads((WT / "measure/scripts/powchain_programme_d64.json").read_text())
    entries = [e for b in plan["blocks"].values() for e in b]
    seeds = [e["key_seed"] for e in entries]
    fact("src.d64.key_seed_first", min(seeds), "key seed", "measured",
         "scripts/powchain_programme_d64.json (plan order)")
    fact("src.d64.key_seed_last", max(seeds), "key seed", "measured",
         "scripts/powchain_programme_d64.json (plan order)")
    smoke = next(e for e in entries if e["name"] == "b2-rtx5080-salad-d52")
    fact("src.d64.key_seed_smoke", smoke["key_seed"], "key seed", "measured",
         "scripts/powchain_programme_d64.json, entry b2-rtx5080-salad-d52 (the smoke)")
    b5 = next(e for e in entries if e["name"] == "b5-rtx5080-d64-full")
    fact("src.d64.b5_measure_min_s", b5["measure_min_s"], "s", "measured",
         "scripts/powchain_programme_d64.json, entry b5-rtx5080-d64-full")
    summ = json.loads((WT / "d64-run/programme/analysis/all/summary.json").read_text())
    fact("src.d64.stat_lines_all", sum(r["stat_lines"]["value"] for r in summ["runs"]), "lines",
         "measured", "d64-run/programme/analysis/all/summary.json, runs[].stat_lines summed",
         n=len(summ["runs"]))
    fact("src.d64.hits_listed_all", sum(r["checks"]["hits_listed"]["value"] for r in summ["runs"]),
         "records", "measured",
         "d64-run/programme/analysis/all/summary.json, runs[].checks.hits_listed summed")
    with open(WT / "d64-run/programme/analysis/all/setups.csv", newline="") as fh:
        for row in csv.DictReader(fh):
            if (row["run"] == "20261222-220613-61816f" and row["vendor"] == "vast"
                    and row["quantity"] == "match_ratio"):
                fact("src.d64.b4max_vast_match_ratio", float(row["value"]), "observed/expected",
                     "derived", "d64-run/programme/analysis/all/setups.csv (block 4 max rung, "
                     "Vast machines)", ci_lo=float(row["ci_lo"]), ci_hi=float(row["ci_hi"]))
    fact("src.p1.d56_open3_keys", [int(x) for x in str(F["p1.d56.open3_keys"]["value"]).split(",")],
         "keys", "derived", "p1.d56.open3_keys (facts/stats/data/group_exposure_by_run.csv)")
    for k in ("en.expl.bulk_rate_vs_law", "en.expl.end_rate_vs_law"):
        v = F[k]
        fact("src." + k, v["value"], v["unit"], v["basis"], k + " with its interval as ci_lo/ci_hi",
             ci_lo=v["lo"], ci_hi=v["hi"], n=v.get("n"))

    # values quoted from older reports in the source-disagreements table (Appendix D)
    fact("src.dis.d2_search_alone_s", 3922, "s", "measured",
         "research/20-live-tasks/phase2-report.md:170 ('3,922 s predicted from search alone')")
    fact("src.dis.hwprobe_5080_salad_attempt1", 0.749, "G tries/s", "measured",
         "research/20-live-tasks/hardware-probes.md:111 and :176 (attempt 1)")
    fact("src.dis.hwprobe_5090_salad_attempt1", 1.019, "G tries/s", "measured",
         "research/20-live-tasks/hardware-probes.md:56 and :178 (attempt 1)")
    fact("src.dis.d2_searching_share", 0.857, "fraction", "derived",
         "hit-stats/.superpowers/handoff-2026-12-22/facts/perf/findings.md:64 (D2 state split: "
         "searching before the goal 85.7%)")

    # ------------------------------------------------------------------ outputs
    datasets = {
        "cmp_spend": {
            "note": "Accounted spend of the campaign by phase and component (USD). Machine time = "
                    "billed $/h x rented time (Salad at its assumed list price); tails = the "
                    "lab's assumed billing after each delete (Salad 1,860 s, Vast 600 s, RunPod "
                    "300 s per machine). Phase 1 from p1.cost.* less its watcher droplet; phase 2 "
                    "from p2.spend.*; phase 3 from E1-E4 fleet_state.json; phase 4 from "
                    "d64_cost_by_block; 'All runs' is the sum of the four. The two watcher droplets (droplet 1 as booked by phase 1, "
                    "$0.12; droplet 2 estimated at the listed price, in no part's total) are in "
                    "facts cmp.cost.droplet1 and cmp.cost.droplet2, not in this dataset. build_cmp.py.",
            "columns": ["phase", "component", "usd"],
            "rows": spend_rows,
        },
        "cmp_reconcile": {
            "note": "Per phase: machine time, assumed tails, runs total, watcher droplet booked "
                    "in the part, the part's own total (manifests), the ledger total and the cap "
                    "(USD). build_cmp.py from the four facts files and E1-E4 fleet_state.json.",
            "columns": ["phase", "machine", "salad_tail", "other_tail", "runs_total",
                        "droplet", "part_total", "ledger", "cap"],
            "rows": recon_rows,
        },
        "cmp_cost_per_try": {
            "note": "Dollars per 2^40 tries of the main D=56 and D=64 runs on two bases: machine "
                    "time only and accounted (machine time + assumed tails). Tries: searched "
                    "(phases 1-2, partly estimated) or measured stat-line tries (phases 3-4). "
                    "Sources: p1.d56.usd2p40_*, p2.d*.usd40_*, p2.d*.accounted / tries, "
                    "E1-E4 fleet_state.json split / en.E*.tries_log2, d64.cost.block5.* / "
                    "d64.b5.log2_tries. vendor_mix: the providers the run rented (P1-D56: "
                    "p1.d56.rented_*; D2: p2.d2.rented_*; D4, D5: p2_params_d providers; E1-E4: "
                    "their fleet_state.json machines; the D=64 main run, block 5: "
                    "d64.cost.block5.salad and .vast). build_cmp.py.",
            "columns": ["run", "phase", "basis", "usd_per_2p40", "tries", "vendor_mix"],
            "rows": cpt_ds_rows,
        },
        "cmp_card_rates": {
            "note": "Per-card try rate (log2 tries/s) of the RTX 5080, 3090 and 4080 through the "
                    "campaign's kernel versions: in-task rates from verified tasks (phases 1-2, "
                    "median over machines, bootstrap 95% interval where the part gives one) and "
                    "sustained rates from stat lines (phase 4, median over machines, bootstrap "
                    "95% interval). Phase 4 ran the code's auto kernel choice (no override in "
                    "scripts/powchain_programme_d64.json), as D5. Each row names its fact id. n: "
                    "machines behind the rate (phase 1: the audit's facts/perf/claims.csv card.*.rate "
                    "n; run 1: its 11 rented machines, the rate being the run's tries over their "
                    "search time). kernel_no: the report's kernel numbers (1 mont32, 2 eo, 3 shoup, "
                    "4 shoup with the lookup schedule pipe or pipe_csb_fence). build_cmp.py.",
            "columns": rate_cols,
            "rows": cr,
        },
        "cmp_d56": {
            "note": "The eight D=56 runs of the campaign: work to solve every group against the "
                    "law. P1-D56, D2, D4, D5 (selected for study because three ended slowly): "
                    "the fact base's calibrated effective tries, partly estimated (en.prior.*). "
                    "E1-E4 (pre-registered, not selected): measured stat-line tries "
                    "(en.E*). Upper-tail p = 1 - percentile. build_cmp.py.",
            "columns": d56_cols,
            "rows": [[*r[:5], round(r[5], 4), round(r[6], 2), round(r[7], 4), round(r[8], 4),
                      round(r[9], 4), r[10], r[11], round(100 * r[8], 2)] for r in d56],
        },
    }
    def cv(k: str) -> float:
        return float(facts["cmp." + k]["value"])

    phase_names = {"Phase 1": "1. Proof of concept", "Phase 2": "2. Vendors, kernels, hardware",
                   "Phase 3": "3. Slow D=56 endings", "Phase 4": "4. D=64 measurement",
                   "All runs": f"All {cv('runs.total'):.0f} runs"}
    figures = [
        {"id": "CMP-F2", "type": "bars", "dataset": "cmp_spend",
         "title": "Spend by phase in the lab's accounting",
         "headline": (f"${cv('cost.salad_tail'):.2f} of the runs' ${cv('cost.runs'):.2f} "
                      f"({cv('cost.salad_tail_share') * 100:.0f}%) is Salad billing time that was assumed, "
                      "never read"),
         "reads": ("Each bar is one phase's spend in the lab's accounting, and the last bar all 117 runs, split "
                   "into machine time and the billing assumed after each machine was deleted."),
         "why": (f"Conclusion 5: if Salad bills no tail the runs cost ${cv('cost.salad_tail_x0_runs'):.2f}, "
                 f"and if it bills twice the assumed tail ${cv('cost.salad_tail_x2_runs'):.2f}, so one "
                 "Salad invoice settles the true spend."),
         "caption": (f"Tails: Salad {fv('p2.salad_tail_s'):,.0f} s, Vast {fv('p2.vast_tail_s'):,.0f} s, "
                     f"RunPod {fv('p2.runpod_tail_s'):,.0f} s per machine, assumed."),
         "source": ("Data: every run's manifest and fleet record (machines, $/h, rented time), summed by "
                    "phase."),
         "orientation": "h",
         "x": {"col": "usd", "label": "Spend in the lab's accounting", "unit": "$", "scale": "linear",
               "min": 0, "max": 300},
         "y": {"col": "phase", "label": "Phase"},
         "roles": {"label": "phase", "value": "usd", "stack": "component"},
         "filter": None,
         "labels": phase_names,
         "colors": {"Machine time": 6, "Assumed Salad tail": 4, "Assumed Vast and RunPod tails": 5},
         "value_labels": False,
         "column_labels": {"phase": "Phase", "component": "Component", "usd": "USD"},
         "reference": None,
         "callouts": [
             {"label": "Phase 1", "side": "e", "text": (f"${cv('cost.p1.runs'):.2f} of a "
                                                        f"${cv('cost.p1.cap'):.0f} cap")},
             {"label": "Phase 2", "side": "e", "text": (f"${cv('cost.p2.runs'):.2f} of "
                                                        f"${cv('cost.p2.cap'):.0f}")},
             {"label": "Phase 3", "side": "e", "text": (f"${cv('cost.en.runs'):.2f} of "
                                                        f"${cv('cost.en.cap'):.0f}")},
             {"label": "Phase 4", "side": "e", "text": (f"${fv('d64.cost.total_ledger'):.2f} of "
                                                        f"${cv('cost.d64.cap'):.0f}")},
             {"label": "All runs", "series": "Assumed Salad tail", "side": "n",
              "text": (f"Salad tails: ${cv('cost.salad_tail'):.2f} = "
                       f"{cv('cost.salad_tail_share') * 100:.0f}% of ${cv('cost.runs'):.2f}")}],
         "facts": ["cmp.cost.salad_tail", "cmp.cost.runs", "cmp.cost.salad_tail_share",
                   "cmp.cost.salad_tail_x0_runs", "cmp.cost.salad_tail_x2_runs", "cmp.cost.p1.runs",
                   "cmp.cost.p1.cap", "cmp.cost.p2.runs", "cmp.cost.p2.cap", "cmp.cost.en.runs",
                   "cmp.cost.en.cap", "d64.cost.total_ledger", "cmp.cost.d64.cap", "p2.salad_tail_s",
                   "p2.vast_tail_s", "p2.runpod_tail_s", "cmp.runs.total"]},
        {"id": "CMP-F4", "type": "bars", "dataset": "cmp_cost_per_try",
         "title": "Machine cost per try, every D=56 run and the D=64 main run",
         "headline": (f"Salad-only runs cost ${cv('cpt.d5.machine'):.3f}–{cv('cpt.d4.machine'):.3f} per 2^40 "
                      f"tries; the Vast-only run ${cv('cpt.e2.machine'):.3f}"),
         "reads": ("Each bar is one run's machine time per 2^40 tries, coloured by the providers it rented: the "
                   "phase-1 D=56 run P1-D56, the phase-2 D=56 runs D2, D4 and D5, the four pre-registered "
                   "phase-3 runs E1–E4 (E2 the Vast-only control) and the D=64 main run."),
         "why": ("Conclusion 4: these runs differ in cards as well as providers, so the provider's own share is "
                 "read on one card in the D=64 main run, where Vast cost "
                 f"{fv('d64.b5.vast_over_salad.intask'):.2f} times Salad while searching."),
         "caption": ("Machine time = billed $/h × rented time, over tries searched (partly estimated) in "
                     "phases 1–2 and measured stat-line tries in phases 3–4; one run per bar, no "
                     "interval. The phase-3 Salad runs added RTX 5090s to D5's card mix; E2 rented "
                     "RTX 5080s only."),
         "source": ("Data: each run's fleet record (machines, $/h, rented time) and its tries searched or "
                    "counted in stat lines."),
         "orientation": "h",
         "x": {"col": "usd_per_2p40", "label": "Machine time per 2^40 tries", "unit": "$",
               "scale": "linear", "min": 0, "max": 0.25, "decimals": 3},
         "y": {"col": "run", "label": "Run, in time order"},
         "roles": {"label": "run", "value": "usd_per_2p40", "series": "vendor_mix"},
         "filter": [{"col": "basis", "eq": "Machine time"}],
         "colors": {"Salad only": 1, "Vast only": 2, "Salad and Vast": 5},
         "column_labels": {"run": "Run", "vendor_mix": "Providers rented", "phase": "Phase",
                           "usd_per_2p40": "$ per 2^40 tries, machine time", "basis": "Basis"},
         "reference": None,
         # one callout: a leader from a bar's end crosses that bar's own value label unless it climbs
         # steeply into a row whose bar is short, which only the D=64 main run's row has (above it,
         # E4); the 46% fall to D5 is in the text, not on this chart (round 2c)
         "callouts": [
             {"label": "D=64 main run", "side": "ne", "dx": 6, "dy": -24, "width": 120,
              "text": (f"${fv('d64.cost.block5.vast'):.2f} of its "
                       f"${fv('d64.cost.block5.ledger_delta'):.2f} on Vast")}],
         "facts": ["cmp.cpt.d5.machine", "cmp.cpt.d4.machine", "cmp.cpt.e2.machine",
                   "d64.b5.vast_over_salad.intask",
                   "cmp.cpt.block5.machine", "d64.cost.block5.vast", "d64.cost.block5.ledger_delta",
                   "p1.d56.rented_vast", "p1.d56.rented_salad", "p2.d2.rented_salad",
                   "p2.d2.rented_vast", "d64.cost.block5.salad"]},
    ]
    (OUT / "cmp.json").write_text(json.dumps(datasets, indent=1, ensure_ascii=False) + "\n")
    (OUT / "cmp-figures.json").write_text(json.dumps(figures, indent=1, ensure_ascii=False) + "\n")
    (OUT / "cmp-facts.json").write_text(json.dumps(facts, indent=1, ensure_ascii=False) + "\n")
    runs_ds = {"cmp_runs": {
        "note": "Every run of the campaign (the four parts' runs files merged, sorted by start) "
                "plus the two fleet-watcher droplets; group = phase, or 'Watcher droplets'. "
                "Columns as the parts' runs files. The second droplet is in no part's file: "
                "times from the item-2 and D=64 ledgers, spend estimated. build_cmp.py.",
        "columns": run_cols, "rows": runs_rows}}
    (OUT / "cmp-runs.json").write_text(json.dumps(runs_ds, indent=1, ensure_ascii=False) + "\n")

    if "--appendix-a" in sys.argv:
        print_appendix_a(run_cols, runs_rows)
    return 0


def short_outcome(s: str | None) -> str:
    if not s:
        return "not recorded"
    t = s.lower()
    if t.startswith("succeeded"):
        if "time cap" in t:
            return "succeeded, time cap"
        if "target" in t:
            return "succeeded, target matches"
        return "succeeded, goal reached" if "goal" in t else "succeeded"
    if t.startswith("goal reached"):
        return "succeeded, goal reached"
    if t.startswith("cancelled"):
        return "cancelled, rented nothing" if "nothing" in t else "cancelled"
    if t.startswith("failed"):
        return "failed"
    if t.startswith("deleted"):
        return "deleted"
    return s.split(":")[0]


def fmt_num(v, nd):
    if v is None:
        return "–"
    return f"{v:,.{nd}f}"


def print_appendix_a(cols, rows):
    import re
    ix = {c: i for i, c in enumerate(cols)}
    print("| Run id | Label | Phase | Start (UTC) | End (UTC) | D | Mode | Cards | Providers | "
          "Peak machines | Outcome | Wall (min) | Spend ($) |")
    print("|---|---|---|---|---|---:|---|---|---|---:|---|---:|---:|")
    for r in rows:
        def g(c):
            return r[ix[c]]
        st = g("start_utc")
        en = g("end_utc")
        st_s = f"{st[8:10]} Dec {st[11:16]}" if st else "–"
        en_s = f"{en[8:10]} Dec {en[11:16]}" if en else "–"
        phase = "1–4" if g("group") == DROPLETS else str(g("phase"))
        if g("label").startswith("fleet watcher droplet (phases 3"):
            phase = "3–4"
        elif g("group") == DROPLETS:
            phase = "1–2"
        d = "–" if g("D") is None else str(g("D"))
        cards = re.sub(r" x1(?=,|$)", "", g("cards") or "–").replace("|", "/")
        cards = re.sub(r"(RTX [0-9]{4}(?: Ti(?: Super)?)?S?(?: Ti)?) x(\d+)", r"\1 (\2)", cards)
        prov = (g("providers") or "–").replace("|", "/")
        lab = g("label").replace("|", "/")
        print(f"| `{g('run')}` | {lab} | {phase} | {st_s} | {en_s} | {d} | {g('mode')} | {cards} | "
              f"{prov} | {g('machines_peak') if g('machines_peak') is not None else '–'} | "
              f"{short_outcome(g('outcome'))} | {fmt_num(g('wall_min'), 1)} | "
              f"{fmt_num(g('spend_usd'), 2)} |")


if __name__ == "__main__":
    raise SystemExit(main())
