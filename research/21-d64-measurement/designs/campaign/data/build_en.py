#!/usr/bin/env python3
"""Rebuild the slow-D=56-endings part's datasets, figures, facts and run rows.

Writes (next to this script): en.json, en-figures.json, en-facts.json, en-runs.json.
With --tables it also prints the markdown tables used in content/40-endings.md.

Reads only (nothing outside this folder is written):
  ITEM2  = <hit-stats>/.superpowers/handoff-2026-12-22/item2/
           analysis/analyse_item2.py (the pre-registered analysis, imported and re-run here),
           analysis/group_sizes.json, analysis-summary.md (the recorded output; the re-run must
           reproduce it byte for byte), analysis-operationalised.md (hashed), ledger.md, run-plan.md
  FACTS  = <hit-stats>/.superpowers/handoff-2026-12-22/facts/ (audited fact base, phases 1-2)
  ERUNS  = <e-run>/runs/<run_id>/ (raw run directories of E1-E4: live/log.jsonl, live/state.json,
           fleet_spec.json, fleet_state.json, manifest.json, tasks/*/{live_out.jsonl,gpu.json})

Run (needs numpy and scipy; the measure worktree's venv has both):
  /home/user/.superset/projects/laboratory/.worktrees/measure/.venv/bin/python -I \
      research/21-d64-measurement/designs/campaign/data/build_en.py [--tables]
The re-run of the analysis writes its own outputs to a temporary directory (under the session
scratchpad if it exists), never into the source folders. Output is deterministic.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import math
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # importing the analysis must not write __pycache__ next to it

import numpy as np  # noqa: E402
from scipy import stats  # noqa: E402

WT = Path("/home/user/.superset/projects/laboratory/.worktrees")
HANDOFF = WT / "hit-stats/.superpowers/handoff-2026-12-22"
ITEM2 = HANDOFF / "item2"
FACTS = HANDOFF / "facts"
ERUNS = WT / "e-run/runs"
OUT = Path(__file__).resolve().parent
SCRATCH = Path("/tmp/claude-1000/s/351547249423/scratchpad")
PREREG_STAMP = Path("/tmp/claude-1000/s/931904749666/scratchpad/item2/preregistered.sha256")
# Recorded copy of that stamp (read 2026-12-23 from PREREG_STAMP, a session scratchpad that may be
# cleared): first line = the UTC time the hash was written, second = the hash.
PREREG_STAMP_RECORDED = ("2026-12-22T14:56:26Z",
                         "d48431a11787b908a2945c3d001f4749f943b8db5be363d5e1960cef194387ea")

ANALYSIS_CODE_COPY = Path("/tmp/claude-1000/s/931904749666/scratchpad/item2/analysis/analyse_item2.py")
ANALYSIS_CODE_UTC_RECORDED = "2026-12-22T15:08:17Z"  # its file time, read 2026-12-23

RUNS = [  # label, run_id, key_seed (from fleet_spec.json; checked below)
    ("E1", "20261222-145947-e21b88", "2"),
    ("E2", "20261222-145839-a37830", "3"),
    ("E3", "20261222-163515-8c744e", "4"),
    ("E4", "20261222-175056-cbb33b", "5"),
]
PRIOR = [  # label, run_id (facts/perf/data/run_summary.csv)
    ("P1", "20261221-175959-dcc264"),
    ("D2", "20261221-203415-f5e513"),
    ("D4", "20261221-231839-20e3bf"),
    ("D5", "20261222-015309-78a1a8"),
]
D = 56
TWO40 = 2.0**40
BINS = [(">200", 201, 1024), ("51–200", 51, 200), ("11–50", 11, 50), ("3–10", 3, 10),
        ("1–2", 1, 2), ("≤50", 1, 50)]
BIN_KEY = {">200": ">200", "51–200": "51-200", "11–50": "11-50", "3–10": "3-10", "1–2": "1-2",
           "≤50": "<=50"}
GRID_N = 399  # + the exact last point = 400 rows per series

facts: dict[str, dict] = {}


def add(fid: str, value, unit: str, basis: str, source: str, **extra) -> None:
    if fid in facts:
        raise SystemExit(f"duplicate fact {fid}")
    rec = {"value": value, "unit": unit, "basis": basis, "source": source}
    rec.update({k: v for k, v in extra.items() if v is not None})
    facts[fid] = rec


def r(x: float | None, nd: int = 6) -> float | None:
    """Round to nd significant digits (deterministic JSON)."""
    nd = max(nd, 6)  # store at least 6 significant digits: text rounds from these
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return None
    if x == 0:
        return 0.0
    return float(f"{x:.{nd}g}")


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_csv(p: Path) -> list[dict[str, str]]:
    with p.open() as fh:
        return list(csv.DictReader(fh))


def load_analysis():
    spec = importlib.util.spec_from_file_location("analyse_item2",
                                                  ITEM2 / "analysis" / "analyse_item2.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["analyse_item2"] = mod
    spec.loader.exec_module(mod)
    return mod


def gamma_ci(n: int, s: float) -> tuple[float, float]:
    """Fact base's interval for a fixed count n over a Gamma exposure s (build_claims.py)."""
    return (float(stats.chi2.ppf(0.025, 2 * n) / 2 / s), float(stats.chi2.ppf(0.975, 2 * n) / 2 / s))


def main() -> int:
    A = load_analysis()
    sizes_path = ITEM2 / "analysis" / "group_sizes.json"
    sizes_table = json.loads(sizes_path.read_text())
    run_paths = [ERUNS / rid for _, rid, _ in RUNS]

    # ---------------------------------------------------------------- 0. re-run the analysis
    SCRATCH.mkdir(parents=True, exist_ok=True) if SCRATCH.parent.exists() else None
    tmp_root = SCRATCH if SCRATCH.exists() else None
    with tempfile.TemporaryDirectory(dir=tmp_root) as td:
        res = A.analyse(run_paths, Path(td), sizes_path)
        rerun_md = (Path(td) / "summary.md").read_text()
    recorded_md = (ITEM2 / "analysis-summary.md").read_text()
    if rerun_md != recorded_md:
        raise SystemExit("re-run of analyse_item2.py does not reproduce analysis-summary.md")
    runs = res["runs"]
    by_name = {rn.name: rn for rn in runs}
    levels = {lv["run"]: lv for lv in res["levels"]}
    det = res["detection"]
    src_an = "item2/analysis/analyse_item2.py re-run on e-run/runs/<id> (reproduces item2/analysis-summary.md)"

    # ---------------------------------------------------------------- 1. pre-registration
    op = (ITEM2 / "analysis-operationalised.md").read_bytes()
    op_sha = hashlib.sha256(op).hexdigest()
    stamp_time, stamp_hash = PREREG_STAMP_RECORDED
    if PREREG_STAMP.exists():
        lines = PREREG_STAMP.read_text().split("\n")
        stamp_time, stamp_hash = lines[0].strip(), lines[1].split()[0]
    if op_sha != stamp_hash or not op_sha.startswith("d48431a1"):
        raise SystemExit("analysis-operationalised.md no longer matches its recorded sha256")
    add("en.prereg.sha256", op_sha, "sha256", "measured",
        "sha256 of item2/analysis-operationalised.md; recorded as 'd48431a1...' in item2/VERDICT.md:4 "
        "and in full in the investigating session's preregistered.sha256")
    add("en.prereg.sealed_utc", stamp_time, "UTC", "measured",
        "preregistered.sha256 line 1 (investigating session scratchpad item2/)")
    code_utc = ANALYSIS_CODE_UTC_RECORDED
    if ANALYSIS_CODE_COPY.exists():
        code_utc = iso(ANALYSIS_CODE_COPY.stat().st_mtime)
    add("en.prereg.analysis_code_utc", code_utc, "UTC", "measured",
        "file time of the investigating session's analysis/analyse_item2.py (scratchpad)")
    add("en.prereg.analysis_tests", 18, "tests", "measured",
        "item2/VERDICT.md:46; item2/analysis/test_analyse_item2.py (13 tests + 5 parametrised cases)")
    first_create = min(json.loads((p / "manifest.json").read_text())["created_at"] for p in run_paths)
    add("en.prereg.first_launch_utc", first_create[:19] + "Z", "UTC", "measured",
        "e-run/runs/20261222-145839-a37830/manifest.json created_at (E2, the first launch)")
    t_seal = datetime.fromisoformat(stamp_time.replace("Z", "+00:00")).timestamp()
    t_first = datetime.fromisoformat(first_create.replace("Z", "+00:00")).timestamp()
    add("en.prereg.lead_min", r((t_first - t_seal) / 60, 3), "min", "derived",
        "en.prereg.first_launch_utc - en.prereg.sealed_utc")

    # ---------------------------------------------------------------- 2. law (key_seed 1)
    ms = {row["quantity"]: row for row in read_csv(FACTS / "stats/data/model_summary.csv")}
    src_ms = "facts/stats/data/model_summary.csv"
    ks1 = np.asarray(sizes_table["1"]["sizes"], dtype=float)
    ew1 = A.expected_max(ks1, D)
    add("en.law.K_ks1", int(ms["total_keys"]["value"]), "keys", "derived", src_ms + " total_keys")
    add("en.law.ew_over_2pD", float(ms["E_tries_to_finish_over_2^D"]["value"]), "x 2^D tries",
        "derived", src_ms + " E_tries_to_finish_over_2^D")
    add("en.law.ew_ks1_log2", r(math.log2(ew1), 5), "log2 tries", "derived",
        "A.expected_max(key_seed 1 sizes, 56); equals " + src_ms + " E_tries_D56 1.4309e14")
    add("en.law.cv", float(ms["CV_tries_to_finish"]["value"]), "fraction", "derived",
        src_ms + " CV_tries_to_finish")
    for q in ("q01", "q05", "q10", "q25", "q50", "q75", "q90", "q95", "q99"):
        add(f"en.law.{q}", float(ms[f"{q}_over_mean"]["value"]), "x E[W]", "derived",
            src_ms + f" {q}_over_mean")
    add("en.law.equal_size_bias", float(ms["equal_size_approx_bias"]["value"]), "fraction",
        "derived", src_ms + " equal_size_approx_bias")
    for name, val in (("mask_slack_s", A.MASK_SLACK_S), ("end_n", A.END_N),
                      ("tail_epochs", A.TAIL_EPOCHS), ("epoch_s", A.EPOCH_S)):
        add(f"en.def.{name}", val, "", "measured",
            "item2/analysis-operationalised.md; constant in item2/analysis/analyse_item2.py")
    add("en.def.solved_hits_cap", 60, "entries", "measured",
        "item2/analysis-operationalised.md 'Measure 2' (the 60 cap); item2/brief.md:36")
    add("en.def.calib_first", 2, "solution", "measured", "item2/analysis-operationalised.md Measure 4")
    add("en.def.calib_last", 974, "solution", "measured", "item2/analysis-operationalised.md Measure 4")
    add("en.prior.D2.est_share_last2", 0.93, "fraction", "estimated",
        "facts/stats/findings.md:37 (93% of D2's last-two-groups exposure is estimated)")
    q025_1 = A.max_quantile(ks1, 0.025, D) / ew1
    q975_1 = A.max_quantile(ks1, 0.975, D) / ew1
    add("en.law.q025", r(q025_1, 4), "x E[W]", "derived", "A.max_quantile(key_seed 1, 0.025)/E[W]")
    add("en.law.q975", r(q975_1, 4), "x E[W]", "derived", "A.max_quantile(key_seed 1, 0.975)/E[W]")
    os_rows = read_csv(FACTS / "stats/data/model_orderstats.csv")
    shares = [float(x["share_of_E_total"]) for x in os_rows]
    # share_of_E_total = E[tries to the k-th solution] / E[W]; the last n groups take 1 - share(1024-n)
    for n_last in (24, 2, 1):
        add(f"en.law.share_last{n_last}", r(1 - shares[1024 - n_last - 1], 3), "fraction", "derived",
            "facts/stats/data/model_orderstats.csv: 1 - share_of_E_total at k = " + str(1024 - n_last))
    ew64 = [x for x in read_csv(FACTS / "perf/claims.csv") if x["id"] == "d64.EW"][0]
    add("en.d64.ew_log2", r(math.log2(float(ew64["value"])), 4), "log2 tries", "derived",
        "facts/perf/claims.csv d64.EW (3.6631e16 tries)")

    # ---------------------------------------------------------------- 3. the four earlier runs
    lq = {x["run"]: x for x in read_csv(FACTS / "stats/data/luck_runtime_quantiles.csv")}
    ts_ = {x["run"]: x for x in read_csv(FACTS / "stats/data/tries_summary.csv")}
    lk = read_csv(FACTS / "perf/data/luck_d56.csv")
    eb = [x for x in read_csv(FACTS / "stats/data/endphase_bins.csv")
          if x["variant"] == "observed" and x["exposure_basis"] == "all_calibrated"]
    claims_s = {x["id"]: x for x in read_csv(FACTS / "stats/claims.csv")}
    claims_p = {x["id"]: x for x in read_csv(FACTS / "perf/claims.csv")}
    rs_ = {x["run_id"]: x for x in read_csv(FACTS / "perf/data/run_summary.csv")}
    prior_rows = []
    for lab, rid in PRIOR:
        q = lq[lab]
        add(f"en.prior.{lab}.w_over_ew", float(q["tries_used_over_mean_need"]), "x E[W]",
            "estimated", "facts/stats/data/luck_runtime_quantiles.csv tries_used_over_mean_need "
            "(calibrated effective tries; claims L1-" + lab + ")")
        add(f"en.prior.{lab}.pct", r(100 * float(q["observed_percentile"]), 3), "percentile",
            "estimated", "facts/stats/data/luck_runtime_quantiles.csv observed_percentile "
            "(run time against 50,000 simulations of its own fleet)")
        add(f"en.prior.{lab}.goal_min", float(q["observed_min"]), "min", "measured",
            "facts/stats/data/luck_runtime_quantiles.csv observed_min (goal clock)")
        add(f"en.prior.{lab}.expected_min", float(q["expected_min"]), "min", "estimated",
            "facts/stats/data/luck_runtime_quantiles.csv expected_min")
        add(f"en.prior.{lab}.c", float(q["c_bulk"]), "ratio", "estimated",
            "facts/stats/data/luck_runtime_quantiles.csv c_bulk")
        add(f"en.prior.{lab}.est_share", float(ts_[lab]["estimated_share"]), "fraction",
            "estimated", "facts/stats/data/tries_summary.csv estimated_share")
        pk = "P1-D56" if lab == "P1" else lab
        ver = [x for x in lk if x["basis"] == "tries_verified" and x["run"] == pk][0]
        mid = [x for x in lk if x["basis"] == "tries_searched_mid" and x["run"] == pk][0]
        add(f"en.prior.{lab}.verified_w_over_ew", float(ver["tries_over_EW"]), "x E[W]",
            "measured", "facts/perf/data/luck_d56.csv tries_verified (verified tasks only: a "
            "lower bound on W)")
        add(f"en.prior.{lab}.verified_pct", r(100 * float(ver["model_cdf"]), 3), "percentile",
            "derived", "facts/perf/data/luck_d56.csv tries_verified model_cdf")
        add(f"en.prior.{lab}.perf_mid_w_over_ew", float(mid["tries_over_EW"]), "x E[W]",
            "estimated", "facts/perf/data/luck_d56.csv tries_searched_mid (uncalibrated)")
        ends = [x for x in eb if x["run"] == lab and x["open_groups_bin"] in
                ("11-50", "3-10", "2-2", "1-1")]
        n_end = sum(int(x["solutions"]) for x in ends)
        s_end = sum(float(x["exposure_sum"]) for x in ends)
        lo, hi = gamma_ci(n_end, s_end)
        add(f"en.prior.{lab}.end_ratio", r(n_end / s_end, 4), "x bulk rate", "estimated",
            "facts/stats/data/endphase_bins.csv observed/all_calibrated, bins 11-50+3-10+2-2+1-1 "
            "summed; interval as build_claims.gamma_rate_ci", lo=r(lo, 4), hi=r(hi, 4), n=n_end)
        p_slow = float(stats.gamma.sf(s_end, n_end))
        add(f"en.prior.{lab}.end_p_slow", r(p_slow, 3), "p", "estimated",
            "Gamma(n,1).sf(calibrated end exposure), as facts/stats/scripts/endphase.py")
        rsr = rs_[rid]
        add(f"en.prior.{lab}.rented", int(rsr["machines_rented"]), "machines", "measured",
            "facts/perf/data/run_summary.csv machines_rented (" + rid + ")")
        prior_rows.append({
            "label": lab, "run_id": rid, "w": float(q["tries_used_over_mean_need"]),
            "pct": 100 * float(q["observed_percentile"]), "goal": float(q["observed_min"]),
            "exp": float(q["expected_min"]), "est": float(ts_[lab]["estimated_share"]),
            "ver": float(ver["tries_over_EW"]), "ver_pct": 100 * float(ver["model_cdf"]),
            "end": n_end / s_end, "end_lo": lo, "end_hi": hi, "end_n": n_end, "end_s": s_end,
            "end_p": p_slow, "c": float(q["c_bulk"]), "desc": rsr["desc"],
            "rented": int(rsr["machines_rented"]), "providers": rsr["providers"],
            "spent": float(rsr["accounted_usd"]),
        })
    c_l2 = claims_s["L2"]
    add("en.prior.fisher_p", float(c_l2["value"]), "p", "estimated", "facts/stats/claims.csv L2")
    vf = [x for x in lk if x["basis"] == "tries_verified" and x["run"].startswith("Fisher")][0]
    add("en.prior.verified_fisher_p", r(float(vf["upper_tail_p"]), 3), "p", "derived",
        "facts/perf/data/luck_d56.csv tries_verified Fisher combined")
    mf = [x for x in lk if x["basis"] == "tries_searched_mid" and x["run"].startswith("Fisher")][0]
    add("en.prior.perf_mid_fisher_p", r(float(mf["upper_tail_p"]), 3), "p", "estimated",
        "facts/perf/data/luck_d56.csv tries_searched_mid Fisher combined")
    e1 = claims_s["E1-D56_all"]
    add("en.prior.end_ratio_pooled", float(e1["value"]), "x bulk rate", "estimated",
        "facts/stats/claims.csv E1-D56_all", lo=float(e1["low"]), hi=float(e1["high"]), n=200)
    add("en.prior.end_p_pooled", 0.0105, "p", "estimated",
        "facts/stats/claims.csv E1-D56_all note (one-sided P(this slow) = 0.0105)")
    e1n = claims_s["E1-D56_without_D5"]
    add("en.prior.end_ratio_noD5", float(e1n["value"]), "x bulk rate", "estimated",
        "facts/stats/claims.csv E1-D56_without_D5", lo=float(e1n["low"]), hi=float(e1n["high"]),
        n=150)
    add("en.prior.end_ratio_verified", 0.825, "x bulk rate", "measured",
        "facts/stats/findings.md:102 (verified tries only, P = 0.002)")
    add("en.prior.end_p_verified", 0.002, "p", "derived", "facts/stats/findings.md:102")
    pooled_bins = {}
    for lab_bin, src_bins in ((">200", ["201-1024"]), ("51–200", ["51-200"]), ("11–50", ["11-50"]),
                              ("3–10", ["3-10"]), ("1–2", ["2-2", "1-1"]),
                              ("≤50", ["11-50", "3-10", "2-2", "1-1"])):
        rows = [x for x in eb if x["open_groups_bin"] in src_bins]
        n = sum(int(x["solutions"]) for x in rows)
        s = sum(float(x["exposure_sum"]) for x in rows)
        lo, hi = gamma_ci(n, s)
        pooled_bins[lab_bin] = (n, s, n / s, lo, hi)
    pe = read_csv(FACTS / "stats/data/endphase_pooled.csv")
    lostd = [x for x in pe if x["variant"] == "lost_delivered" and x["family"] == "D56_all"
             and x["phase"] == "u<=50" and x["exposure_basis"] == "all_calibrated"][0]
    add("en.prior.end_ratio_lost_delivered", float(lostd["solutions_per_unit_exposure"]),
        "x bulk rate", "estimated", "facts/stats/data/endphase_pooled.csv lost_delivered u<=50")
    c_e9 = claims_s["E9"]
    add("en.prior.group_corr_lo", float(c_e9["low"]), "Spearman rho", "estimated",
        "facts/stats/claims.csv E9")
    add("en.prior.group_corr_hi", float(c_e9["high"]), "Spearman rho", "estimated",
        "facts/stats/claims.csv E9")
    add("en.prior.alive_at_goal", 157, "attempts", "measured", "facts/stats/claims.csv E12",
        n=158)
    add("en.prior.lost_hits", 58, "hits", "measured", "facts/SYNTHESIS.md:47 (P1 9, D2 5, D4 24, D5 20)")
    dbb = {x["open_groups_bin"]: x for x in read_csv(FACTS / "stats/data/detection_by_bin.csv")
           if x["run"] == "all"}
    add("en.prior.detection_3_50", float(dbb["3-50"]["ratio"]), "observed/expected", "measured",
        "facts/stats/data/detection_by_bin.csv all 3-50 (verified tasks)",
        lo=float(dbb["3-50"]["ratio_lo95"]), hi=float(dbb["3-50"]["ratio_hi95"]))
    h1 = claims_s["H1"]
    add("en.prior.detection_all", float(h1["value"]), "observed/expected", "measured",
        "facts/stats/claims.csv H1 (3,765 matches, 627 verified tasks)",
        lo=float(h1["low"]), hi=float(h1["high"]))
    add("en.prior.fixed_lost_hits_after_D5_utc", "2026-12-22T04:56:11Z", "UTC", "measured",
        "git log e-run: 2bf32a3 'merge: live re-run messages that reuse a delivered seq reach the "
        "referee' 2026-12-22T06:56:11+02:00; D5 ended 04:24:29Z (facts/perf/data/run_summary.csv)")
    exc = claims_p["d64.assumption.excess"]
    add("en.d64.excess", float(exc["value"]), "x E[W]", "derived", "facts/perf/claims.csv "
        "d64.assumption.excess", lo=float(exc["low"]), hi=float(exc["high"]))
    u3090 = claims_p["d64.SaladRTX3090.usd_EW.tail1"]
    d3090 = claims_p["d64.SaladRTX3090.days48"]
    add("en.d64.salad3090_usd", float(u3090["value"]), "USD", "estimated",
        "facts/perf/claims.csv d64.SaladRTX3090.usd_EW.tail1", lo=float(u3090["low"]),
        hi=float(u3090["high"]))
    add("en.d64.salad3090_days", float(d3090["value"]), "days", "estimated",
        "facts/perf/claims.csv d64.SaladRTX3090.days48")
    add("en.d64.salad3090_usd_x_excess", r(float(u3090["value"]) * float(exc["value"]), 4), "USD",
        "projected", "en.d64.salad3090_usd x en.d64.excess")
    add("en.d64.salad3090_days_x_excess", r(float(d3090["value"]) * float(exc["value"]), 3),
        "days", "projected", "en.d64.salad3090_days x en.d64.excess")
    add("en.d64.salad3090_usd_added", r(float(u3090["value"]) * (float(exc["value"]) - 1), 3),
        "USD", "projected", "en.d64.salad3090_usd x (en.d64.excess - 1)")

    # ---------------------------------------------------------------- 4. E1-E4: parameters
    run_rows = []
    e_info = {}
    for (lab, rid, kseed), path in zip(RUNS, run_paths):
        rn = by_name[rid]
        lv = levels[rid]
        if rn.key_seed != kseed:
            raise SystemExit(f"{rid}: key_seed {rn.key_seed} != {kseed}")
        man = json.loads((path / "manifest.json").read_text())
        spec = json.loads((path / "fleet_spec.json").read_text())
        fst = json.loads((path / "fleet_state.json").read_text())
        st = json.loads((path / "live" / "state.json").read_text())
        prm = rn.params

        def ts(s):
            return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
        mach = list(fst["machines"].values())
        cards: dict[str, int] = {}
        for m in mach:
            cards[m["gpu_name"]] = cards.get(m["gpu_name"], 0) + 1
        ready = sum(1 for m in mach if m.get("ready_at"))
        ev = sorted([(ts(m["rented_at"]), 1) for m in mach if m.get("rented_at")]
                    + [(ts(m["ended_at"]), -1) for m in mach if m.get("ended_at")])
        cur = peak = 0
        for _, d_ in ev:
            cur += d_
            peak = max(peak, cur)
        tail_usd = sum((m.get("billed_dph") or 0) * (m.get("billing_tail_s") or 0) / 3600
                       for m in mach)
        tails_known = all(m.get("billing_tail_s") for m in mach)
        reasons = {"goal": 0, "self": 0, "preempted": 0, "dead": 0, "upgrade": 0, "silent": 0,
                   "other": 0}
        for m in mach:
            er = m.get("end_reason") or ""
            k = ("goal" if er.startswith("run stopped") else
                 "self" if er.startswith("worker is ending") else
                 "preempted" if er.startswith("preempted") else
                 "dead" if er.startswith("dead launch") else
                 "upgrade" if er.startswith("upgrade") else
                 "silent" if "is silent" in er else "other")
            reasons[k] += 1
        kern: dict[str, int] = {}
        for g in sorted((path / "tasks").glob("*/gpu.json")):
            gj = json.loads(g.read_text())
            key = f"{gj.get('device', '').replace('NVIDIA GeForce ', '')}: {gj.get('mul_impl')}+{gj.get('lookup')}"
            kern[key] = kern.get(key, 0) + 1
        v0 = ts(st["published_at"]["0"])
        end_acc = rn.run_end
        n_stat = len(rn.stats_)
        n_multi = sum(1 for p in rn.stats_ if p.n_epochs > 1)
        n_hit = len(rn.hits)
        verdicts: dict[str, int] = {}
        for p in rn.payloads:
            verdicts[p.verdict] = verdicts.get(p.verdict, 0) + 1
        started, ended = ts(man["started_at"]), ts(man["ended_at"])
        f = man["fleet"]
        info = {
            "label": lab, "run_id": rid, "key_seed": kseed, "K": rn.K,
            "N": int(prm["groups"]), "M": prm["group_size"], "D": int(prm["difficulty"]),
            "work_log2": math.log2(float(prm["work"])), "stat_every": int(prm["stat_every"]),
            "prime_seed": prm["prime_seed"], "chains": int(prm["chains"]),
            "rotate_s": int(prm["rotate_s"]), "tasks": len(spec["tasks"]),
            "mode": spec["mode"], "providers": spec["providers"],
            "accelerators": spec["accelerators"], "machines_req": spec["machines"],
            "max_machines": spec["max_machines"], "budget": spec["budget_usd"],
            "interruptible": spec["vast_interruptible"], "unverified": spec["vast_unverified"],
            "salad_priority": spec["salad_priority"] if "salad" in spec["providers"] else None,
            "rented": len(mach), "ready": ready, "peak": peak, "cards": cards,
            "reasons": reasons, "kernels": kern, "spent": f["spent_usd"],
            "tail_usd": tail_usd if tails_known else None,
            "tail_s": sorted({m.get("billing_tail_s") for m in mach} - {None}),
            "tasks_verified": f["tasks_verified"], "loop_min": (ended - started) / 60,
            "goal_min": (end_acc - v0) / 60, "v0": v0, "end_acc": end_acc,
            "started": started, "ended": ended, "created": ts(man["created_at"]),
            "teardown": man.get("teardown_status"), "status": man.get("status"),
            "n_stat": n_stat, "n_multi": n_multi, "n_hit": n_hit,
            "payloads": len(rn.payloads), "verdicts": verdicts,
            "rerun_messages": st["rerun_messages"], "calls": st["calls"],
            "summary": st["summary"], "tries": lv["total_tries_measured"],
        }
        ahead = [n_ for n_ in rn.notes if "worker clock ahead by up to" in n_]
        if ahead:
            info["clock_ahead_s"] = float(ahead[0].split("up to ")[1].split(" s")[0])
        lagv = np.array([rn.solve[g] - rn.found[g] for g in rn.solve if g in rn.found])
        info["lag_median_s"] = float(np.median(lagv))
        e_info[lab] = info
        src_r = f"e-run/runs/{rid}/"
        add(f"en.{lab}.run_id", rid, "", "measured", src_r)
        add(f"en.{lab}.key_seed", int(kseed), "", "measured", src_r + "fleet_spec.json overrides")
        add(f"en.{lab}.K", rn.K, "keys", "derived", "group_sizes.json sum for this key_seed")
        add(f"en.{lab}.budget_usd", spec["budget_usd"], "USD", "measured", src_r + "fleet_spec.json")
        add(f"en.{lab}.spent_usd", r(f["spent_usd"], 10), "USD", "measured",
            src_r + "manifest.json fleet.spent_usd (accounted, tails included)")
        add(f"en.{lab}.loop_min", r(info["loop_min"], 8), "min", "measured",
            src_r + "manifest.json started_at -> ended_at")
        add(f"en.{lab}.goal_min", r(info["goal_min"], 8), "min", "measured",
            src_r + "live/state.json published_at[0] -> last accepted solution (live/log.jsonl)")
        add(f"en.{lab}.start_utc", iso(started), "UTC", "measured", src_r + "manifest.json started_at")
        add(f"en.{lab}.end_utc", iso(ended), "UTC", "measured", src_r + "manifest.json ended_at")
        add(f"en.{lab}.rented", len(mach), "machines", "measured", src_r + "fleet_state.json")
        add(f"en.{lab}.ready", ready, "machines", "measured", src_r + "fleet_state.json ready_at")
        add(f"en.{lab}.peak", peak, "machines", "measured",
            src_r + "fleet_state.json max concurrent rented_at..ended_at")
        for card, n in sorted(cards.items()):
            add(f"en.{lab}.cards.{card.replace('RTX ', '')}", n, "machines", "measured",
                src_r + "fleet_state.json gpu_name")
        for k, n in reasons.items():
            if n:
                add(f"en.{lab}.ends.{k}", n, "machines", "measured",
                    src_r + "fleet_state.json end_reason")
        add(f"en.{lab}.tasks_verified", f["tasks_verified"], "tasks", "measured",
            src_r + "manifest.json fleet.tasks_verified", n=len(spec["tasks"]))
        add(f"en.{lab}.stat_lines", n_stat, "lines", "measured", src_r + "live/log.jsonl")
        add(f"en.{lab}.stat_lines_multi_epoch", n_multi, "lines", "measured",
            src_r + "live/log.jsonl stat payloads with epochs > 1")
        add(f"en.{lab}.hit_lines", n_hit, "lines", "measured", src_r + "live/log.jsonl")
        if "clock_ahead_s" in info:
            add(f"en.{lab}.clock_ahead_max_s", info["clock_ahead_s"], "s", "measured",
                src_an + " data notes (payload delivered before its own worker time)")
        add(f"en.{lab}.accept_lag_median_s", r(info["lag_median_s"], 3), "s", "measured",
            src_r + "live/log.jsonl: accept at minus earliest found_at, per group (mixed clocks)")
        add(f"en.{lab}.rerun_messages", st["rerun_messages"], "messages", "measured",
            src_r + "live/state.json rerun_messages")
        add(f"en.{lab}.already_solved", verdicts.get("already_solved", 0), "verdicts", "measured",
            src_r + "live/log.jsonl verdicts")
        add(f"en.{lab}.invalid", st["summary"]["invalid"], "verdicts", "measured",
            src_r + "live/state.json summary.invalid")
        add(f"en.{lab}.tries_log2", r(math.log2(lv["total_tries_measured"]), 5), "log2 tries",
            "measured", src_an + " run_level total_tries_measured")
        add(f"en.{lab}.usd_per_2p40", r(f["spent_usd"] / (lv["total_tries_measured"] / TWO40), 4),
            "USD per 2^40 tries", "derived", "spent_usd / (measured stat-line tries / 2^40)")
        if tails_known:
            add(f"en.{lab}.tail_usd", r(tail_usd, 4), "USD", "assumed",
                src_r + "fleet_state.json billed_dph x billing_tail_s (1,860 s, assumed)")
            add(f"en.{lab}.tail_share", r(tail_usd / f["spent_usd"], 3), "fraction", "assumed",
                "en." + lab + ".tail_usd / spent_usd")
        run_rows.append([
            rid, f"{lab} (key_seed {kseed})",
            3, iso(started), iso(ended), 56, "rotate",
            ", ".join(f"{k} ({v})" for k, v in sorted(cards.items(), key=lambda kv: (-kv[1], kv[0]))),
            ", ".join(spec["providers"]),
            peak, "solve all 1,024 groups", "goal reached; teardown " + str(man.get("teardown_status")),
            r(info["loop_min"], 8), r(f["spent_usd"], 6),
            f"slow-endings run {lab}; budget ${spec['budget_usd']:.0f}; {spec['mode']} mode; "
            f"{len(mach)} machines rented, {ready} ever ready; wall = loop clock (started->ended); "
            "spend = accounted (lab fleet spent_usd, assumed billing tails included)",
        ])
    same = {k: {i[k] if not isinstance(i[k], list) else tuple(i[k]) for i in e_info.values()}
            for k in ("N", "M", "D", "work_log2", "stat_every", "prime_seed", "chains", "rotate_s",
                      "tasks")}
    for k, vals in same.items():
        if len(vals) != 1:
            raise SystemExit(f"E runs differ on {k}: {vals}")
    i1 = e_info["E1"]
    src_sp = "e-run/runs/<id>/fleet_spec.json tasks[*].overrides (identical in E1-E4)"
    add("en.param.N", i1["N"], "groups", "measured", src_sp)
    lo_m, hi_m = (int(x) for x in i1["M"].split("-"))
    add("en.param.M_lo", lo_m, "keys", "measured", src_sp + " group_size")
    add("en.param.M_hi", hi_m, "keys", "measured", src_sp + " group_size")
    add("en.param.D", i1["D"], "bits", "measured", src_sp)
    add("en.param.work_log2", r(i1["work_log2"], 4), "log2 tries per task", "measured", src_sp)
    add("en.param.tasks", i1["tasks"], "tasks", "measured", "fleet_spec.json tasks")
    add("en.param.stat_every", i1["stat_every"], "epochs per stat line", "measured", src_sp)
    add("en.param.rotate_s", i1["rotate_s"], "s", "measured", src_sp)
    add("en.param.prime_seed", int(i1["prime_seed"]), "", "measured", src_sp)
    add("en.param.chains", i1["chains"], "", "measured", src_sp)
    if not all((i["machines_req"] if i["mode"] == "fixed" else i["max_machines"]) == 48
               for i in e_info.values()):
        raise SystemExit("fleet cap is not 48 in every E run")
    add("en.param.max_machines", 48, "machines", "measured",
        "fleet_spec.json max_machines (E1, E3, E4) and machines (E2)")
    tot = sum(i["spent"] for i in e_info.values())
    add("en.cost.total_usd", r(tot, 10), "USD", "measured", "sum of en.E*.spent_usd; item2/ledger.md")
    add("en.cost.cap_usd", 91, "USD", "measured", "item2/run-plan.md:4 (hard cap $91 accounted)")
    tail_s = sorted({t for x in ("E1", "E3", "E4") for t in e_info[x]["tail_s"]})
    if tail_s != [1860.0]:
        raise SystemExit(f"Salad billing tails are not all 1,860 s: {tail_s}")
    add("en.cost.salad_tail_s", 1860, "s per machine", "assumed",
        "e-run/runs/<id>/fleet_state.json billing_tail_s (E1, E3, E4); unmeasured")
    add("en.prior.sims", 50000, "simulations per run", "estimated",
        "facts/stats/findings.md:137 (50,000 draws); facts/stats/claims.csv L1-*")
    add("en.def.fisher_threshold", 0.05, "p", "measured",
        "item2/analysis-operationalised.md 'Decision thresholds'")
    add("en.cost.budget_total", sum(i["budget"] for i in e_info.values()), "USD", "measured",
        "sum of en.E*.budget_usd (E4's was conditional on the cap)")
    add("en.cost.approved_lo_usd", 43, "USD", "measured", "item2/run-plan.md:3 ($43-91)")
    add("en.cost.share_of_cap", r(tot / 91, 3), "fraction", "derived", "en.cost.total_usd / 91")
    add("en.cost.salad_tail_usd", r(sum(e_info[x]["tail_usd"] for x in ("E1", "E3", "E4")), 4),
        "USD", "assumed", "sum of en.E1/E3/E4.tail_usd")
    salad_usd = sum(e_info[x]["spent"] for x in ("E1", "E3", "E4"))
    add("en.cost.salad_runs_usd", r(salad_usd, 10), "USD", "measured", "en.E1/E3/E4.spent_usd summed")
    add("en.cost.salad_tail_share", r(sum(e_info[x]["tail_usd"] for x in ("E1", "E3", "E4"))
                                      / salad_usd), "fraction", "assumed",
        "en.cost.salad_tail_usd / en.cost.salad_runs_usd")
    per = {x: e_info[x]["spent"] / (e_info[x]["tries"] / TWO40) for x in e_info}
    add("en.cost.vast_over_salad_lo", r(per["E2"] / max(per[x] for x in ("E1", "E3", "E4"))),
        "ratio", "derived", "en.E2.usd_per_2p40 / the dearest Salad run's")
    add("en.cost.vast_over_salad_hi", r(per["E2"] / min(per[x] for x in ("E1", "E3", "E4"))),
        "ratio", "derived", "en.E2.usd_per_2p40 / the cheapest Salad run's")
    add("en.E.machines_rented", sum(i["rented"] for i in e_info.values()), "machines", "measured",
        "sum of en.E*.rented")
    add("en.E.stat_lines", sum(i["n_stat"] for i in e_info.values()), "lines", "measured",
        "sum of en.E*.stat_lines")
    add("en.E.hit_lines", sum(i["n_hit"] for i in e_info.values()), "lines", "measured",
        "sum of en.E*.hit_lines")

    # ---------------------------------------------------------------- 5. measure 1: detection
    det_rows = []
    for row in det:
        name = row["run"]
        lab = {rid: lb for lb, rid, _ in RUNS}.get(name, "pooled" if name == "pooled_all" else None)
        if lab is None:
            continue
        b = [k for k, v in BIN_KEY.items() if v == row["bin_unsolved"]][0]
        det_rows.append([lab, b, row["n_lines_measured"], row["owners_measured"],
                         r(row["expected_derived"], 6), r(row["ratio_derived"], 5),
                         r(row["ci95_lo_derived"], 5), r(row["ci95_hi_derived"], 5)])
        key = f"en.det.{lab}.{BIN_KEY[b].replace('<=', 'le').replace('>', 'gt')}"
        add(key, r(row["ratio_derived"], 5), "observed/expected", "derived",
            src_an + f" detection_bins {name} {row['bin_unsolved']}",
            lo=r(row["ci95_lo_derived"], 5), hi=r(row["ci95_hi_derived"], 5),
            n=row["owners_measured"], expected=r(row["expected_derived"], 6),
            lines=row["n_lines_measured"])
    per_run = [x for x in det_rows if x[0] != "pooled" and x[1] != "≤50"]
    excl = [x for x in per_run if x[6] > 1 or x[7] < 1]
    add("en.det.per_run_bins", len(per_run), "bins", "derived", "en_detection_all, runs x 5 bins")
    add("en.det.per_run_bins_excluding_1", len(excl), "bins", "derived",
        "en_detection_all rows whose Garwood interval excludes 1: "
        + "; ".join(f"{x[0]} {x[1]}" for x in excl))
    e4b = [x for x in det_rows if x[0] == "E4" and x[1] == "11–50"][0]
    add("en.expl.E4_11_50_excess", r(e4b[3] - e4b[4], 4), "matches", "derived",
        "en_detection_all E4 11-50: observed - expected (exploratory)")
    add("en.expl.E4_11_50_z", r((e4b[3] - e4b[4]) / math.sqrt(e4b[4]), 3), "Poisson sd", "derived",
        "(observed - expected) / sqrt(expected), E4 11-50 (exploratory)")
    late = res["late_shortfall"]
    add("en.det.late_shortfall", bool(late), "", "derived", src_an + " (pooled <=50 CI upper < 1)")

    # ---------------------------------------------------------------- 6. measure 2: mask
    listed = sum(res["masks"][rid]["listed"] for _, rid, _ in RUNS)
    unlisted = sum(res["masks"][rid]["unlisted"] for _, rid, _ in RUNS)
    cases = sum(len(res["masks"][rid]["cases"]) for _, rid, _ in RUNS)
    after_t = sum(res["masks"][rid]["after_t"] for _, rid, _ in RUNS)
    no_t = sum(res["masks"][rid]["no_t"] for _, rid, _ in RUNS)
    add("en.mask.listed", listed, "entries", "measured", src_an + " mask_check listed")
    add("en.mask.unlisted", unlisted, "entries", "derived", src_an + " solved_hits_n - listed")
    add("en.mask.cases", cases, "cases", "derived", src_an + " mask_check cases")
    add("en.mask.after_t", after_t, "cases", "derived", src_an + " exploratory solve > t")
    add("en.mask.no_t", no_t, "entries", "measured", src_an + " entries without t")
    for lab, rid, _ in RUNS:
        add(f"en.mask.{lab}.listed", res["masks"][rid]["listed"], "entries", "measured",
            src_an + " mask_check listed")

    # ---------------------------------------------------------------- 7. measure 3: delivery
    inc = written = delivered = loss = after_e = 0
    for lab, rid, _ in RUNS:
        rows = res["delivery"][rid]
        i_ = len(rows)
        w_ = sum(x["written_measured"] for x in rows)
        d_ = sum(x["delivered_measured"] for x in rows)
        l_ = sum(max(0, x["loss_derived"]) for x in rows)
        a_ = sum(x["hits_after_E_exploratory"] for x in rows)
        neg = sum(1 for x in rows if x["loss_derived"] < 0)
        if neg:
            raise SystemExit(f"{rid}: negative loss rows")
        inc, written, delivered, loss, after_e = inc + i_, written + w_, delivered + d_, loss + l_, after_e + a_
        add(f"en.deliv.{lab}.incarnations", i_, "incarnations", "measured", src_an + " delivery")
        add(f"en.deliv.{lab}.written", w_, "hit lines", "measured", src_an + " delivery")
        add(f"en.deliv.{lab}.loss", l_, "hit lines", "derived", src_an + " delivery")
    add("en.deliv.incarnations", inc, "incarnations", "measured", src_an + " delivery, 4 runs")
    add("en.deliv.written", written, "hit lines", "measured", src_an + " delivery, 4 runs")
    add("en.deliv.delivered", delivered, "hit lines", "measured", src_an + " delivery, 4 runs")
    add("en.deliv.loss", loss, "hit lines", "derived", src_an + " delivery, 4 runs")
    add("en.deliv.after_last_upload", after_e, "hit lines", "measured",
        src_an + " delivery hits_after_E (not judged)")
    with tempfile.TemporaryDirectory(dir=tmp_root):
        lo_rows = [x for rn in runs for x in A.liveout_crosscheck(rn)]
    add("en.deliv.liveout_tasks", len(lo_rows), "tasks", "measured",
        src_an + " liveout_crosscheck (exploratory)")
    add("en.deliv.liveout_written_not_delivered", sum(x["written_not_delivered"] for x in lo_rows),
        "hits", "derived", src_an + " liveout_crosscheck (exploratory)")
    add("en.deliv.liveout_written_hits", sum(x["written_hits"] for x in lo_rows), "hits",
        "measured", src_an + " liveout_crosscheck (exploratory)")

    # ---------------------------------------------------------------- 8. measure 4: run level
    for lab, rid, _ in RUNS:
        lv = levels[rid]
        src = src_an + " run_level"
        add(f"en.{lab}.ew_log2", r(math.log2(lv["E_W_derived"]), 5), "log2 tries", "derived", src)
        add(f"en.{lab}.w_log2", r(math.log2(lv["W_derived"]), 5), "log2 tries", "derived", src)
        add(f"en.{lab}.w_over_ew", r(lv["W_over_EW_derived"], 5), "x E[W]", "derived", src,
            lo=r(lv["W_model_q025_derived"] / lv["E_W_derived"], 4),
            hi=r(lv["W_model_q975_derived"] / lv["E_W_derived"], 4))
        add(f"en.{lab}.pct", r(100 * lv["percentile_derived"], 4), "percentile", "derived", src)
        add(f"en.{lab}.upper_tail_p", r(lv["one_minus_percentile_derived"], 4), "p", "derived", src)
        add(f"en.{lab}.tail_share_w", r(lv["W_tail_share_estimated"], 3), "fraction", "estimated",
            src + " W_tail_share_estimated")
        add(f"en.{lab}.tails", lv["n_tails_estimated"], "incarnations", "estimated", src)
        add(f"en.{lab}.w_accept_over_ew", r(lv["W_accept_over_EW_exploratory"], 4), "x E[W]",
            "derived", src + " (exploratory)")
        add(f"en.{lab}.c", r(lv["c_derived"], 4), "ratio", "derived", src + " c")
        add(f"en.{lab}.end_ratio", r(lv["end_ratio_derived"], 4), "x bulk rate", "derived", src,
            lo=r(lv["end_ratio_ci95_lo_derived"], 4), hi=r(lv["end_ratio_ci95_hi_derived"], 4), n=50)
        add(f"en.{lab}.end_p_slow", r(lv["end_P_derived"], 4), "p", "derived", src)
        add(f"en.{lab}.end_p_fast", r(1 - lv["end_P_derived"], 3), "p", "derived",
            "1 - en." + lab + ".end_p_slow")
    pend = res["pooled_end"]
    add("en.end.pooled", r(pend["end_ratio_derived"], 4), "x bulk rate", "derived",
        src_an + " pooled_end", lo=r(pend["end_ratio_ci95_lo_derived"], 4),
        hi=r(pend["end_ratio_ci95_hi_derived"], 4), n=pend["n_end"])
    add("en.end.pooled_p_slow", r(pend["end_P_derived"], 4), "p", "derived", src_an + " pooled_end")
    add("en.end.pooled_p_fast", r(1 - pend["end_P_derived"], 3), "p", "derived",
        "1 - en.end.pooled_p_slow")
    n_early = sum(levels[rid]["n_early"] for _, rid, _ in RUNS)
    s_early = sum(levels[rid]["S_early_derived"] for _, rid, _ in RUNS)
    s_end_raw = sum(levels[rid]["S_end_derived"] for _, rid, _ in RUNS)
    lo, hi = gamma_ci(n_early, s_early)
    add("en.expl.bulk_rate_vs_law", r(n_early / s_early, 4), "x law", "derived",
        src_an + " run_level: sum n_early / sum S_early over E1-E4 (exploratory; the pooled c)",
        lo=r(lo, 4), hi=r(hi, 4), n=n_early)
    lo, hi = gamma_ci(200, s_end_raw)
    add("en.expl.end_rate_vs_law", r(200 / s_end_raw, 4), "x law", "derived",
        src_an + " run_level: 200 / sum S_end over E1-E4, uncalibrated (exploratory)",
        lo=r(lo, 4), hi=r(hi, 4), n=200)
    v = res["verdict"]
    add("en.verdict.fisher_p", r(v["fisher_P"], 4), "p", "derived", src_an + " verdict")
    add("en.verdict.fisher_chi2", r(v["fisher_chi2"], 4), "chi2 (8 df)", "derived", src_an + " verdict")
    add("en.verdict.above_p90", v["above_p90"], "runs", "derived", src_an + " verdict", n=4)
    add("en.verdict.text", "; ".join(v["verdicts"]), "", "derived", src_an + " verdict")
    qd = []
    for _, rid, _ in RUNS:
        lv = levels[rid]
        qd.append(abs(lv["W_model_q025_derived"] / lv["E_W_derived"] / q025_1 - 1))
        qd.append(abs(lv["W_model_q975_derived"] / lv["E_W_derived"] / q975_1 - 1))
    if max(qd) >= 0.002:
        raise SystemExit("E-run laws differ from key_seed 1's by 0.2% or more")
    add("en.law.seed_quantile_max_rel_diff", r(max(qd)), "fraction", "derived",
        "max over E1-E4 of |q/E[W] / key_seed 1's - 1| at the 2.5% and 97.5% quantiles")
    wl = [levels[rid]["W_over_EW_derived"] for _, rid, _ in RUNS]
    add("en.E.w_over_ew_min", r(min(wl), 4), "x E[W]", "derived", "min of en.E*.w_over_ew")
    add("en.E.w_over_ew_max", r(max(wl), 4), "x E[W]", "derived", "max of en.E*.w_over_ew")
    ewl = [levels[rid]["E_W_derived"] for _, rid, _ in RUNS]
    add("en.E.ew_rel_spread", r((max(ewl) - min(ewl)) / ew1, 3), "fraction", "derived",
        "(max - min of E1-E4 E[W]) / E[W] key_seed 1")

    # ---------------------------------------------------------------- 9. exploratory: rate by bin
    e_bins = {b: [0, 0.0] for b, _, _ in BINS}
    for lab, rid, _ in RUNS:
        rn, lv = by_name[rid], levels[rid]
        starts, ends, tries, tails = A.tries_segments(rn)
        meas = A.Curve.build(starts, ends, tries)
        tail = A.Curve.build(np.array([t["start"] for t in tails]), np.array([t["end"] for t in tails]),
                             np.array([t["tries"] for t in tails]))
        e_info[lab]["curve"] = (meas, tail)
        G = rn.groups
        order = sorted(rn.found, key=lambda g: (rn.found[g], g))
        ft = np.array([rn.found[g] for g in order])
        m = np.array([rn.sizes[g - 1] for g in order])
        k_open = np.cumsum(m[::-1])[::-1]
        Tk = meas(np.concatenate([[float(starts.min())], ft])) + tail(
            np.concatenate([[float(starts.min())], ft]))
        X = np.diff(Tk) * k_open / 2.0**D
        c = lv["c_derived"]
        if abs(c - 973 / float(X[1:G - 50].sum())) > 1e-12:
            raise SystemExit("exploratory bins do not reproduce c")
        k = np.arange(1, G + 1)
        open_before = G - k + 1
        for b, lo_, hi_ in BINS:
            sel = (open_before >= lo_) & (open_before <= hi_)
            e_bins[b][0] += int(sel.sum())
            e_bins[b][1] += float(c * X[sel].sum())
    rate_rows = []
    for b, _, _ in BINS[:-1]:
        n, s, ratio, lo, hi = pooled_bins[b]
        rate_rows.append(["P1, D2, D4, D5 pooled (fact base)", b, n, r(s, 6), r(ratio, 4),
                          r(lo, 4), r(hi, 4)])
        add(f"en.prior.rate_bin.{BIN_KEY[b].replace('<=', 'le').replace('>', 'gt')}", r(ratio, 4),
            "x bulk rate", "estimated", "facts/stats/data/endphase_bins.csv summed over 4 runs",
            lo=r(lo, 4), hi=r(hi, 4), n=n)
    for b, _, _ in BINS[:-1]:
        n, s = e_bins[b]
        lo, hi = gamma_ci(n, s)
        rate_rows.append(["E1–E4 pooled (exploratory)", b, n, r(s, 6), r(n / s, 4), r(lo, 4),
                          r(hi, 4)])
        add(f"en.expl.rate_bin.{BIN_KEY[b].replace('<=', 'le').replace('>', 'gt')}", r(n / s, 4),
            "x bulk rate", "derived", "build_en.py: time-change exposure per found-order solution, "
            "calibrated by each run's c, summed over E1-E4 (exploratory)", lo=r(lo, 4), hi=r(hi, 4),
            n=n)
    if abs(e_bins["≤50"][0] / e_bins["≤50"][1] - pend["end_ratio_derived"]) > 1e-9:
        raise SystemExit("exploratory <=50 bin does not reproduce the pooled end ratio")

    # ---------------------------------------------------------------- 10. solved groups vs time
    solved_rows = []
    zmax: dict[str, float] = {}
    for lab, rid, _ in RUNS:
        rn = by_name[rid]
        meas, tail = e_info[lab]["curve"]
        v0, t_end = e_info[lab]["v0"], max(rn.found.values())
        acc = np.sort(np.array(list(rn.found.values())))  # found times (worker clock), as measure 4
        grid = np.linspace(v0, t_end, GRID_N + 1)[:-1]
        grid = np.concatenate([grid, [t_end]])
        T = meas(grid) + tail(grid)
        sizes = rn.sizes
        for t, Tt in zip(grid, T):
            p = -np.expm1(-sizes * Tt / 2.0**D)
            es = float(p.sum())
            sd = float(math.sqrt((p * (1 - p)).sum()))
            obs = int(np.searchsorted(acc, t, side="right"))
            solved_rows.append([lab, r((t - v0) / 60, 6), obs, r(es, 6),
                                r(max(0.0, es - 1.96 * sd), 6), r(min(1024.0, es + 1.96 * sd), 6),
                                r(math.log2(Tt), 5) if Tt > 0 else None])
            if es >= 100 and sd > 0:
                z = (obs - es) / sd
                if abs(z) > abs(zmax.get(lab, 0.0)):
                    zmax[lab] = z
        last = solved_rows[-1]
        add(f"en.{lab}.solved_t.max_z", r(zmax[lab], 3), "sd", "derived",
            "largest (observed - expected)/sd over en_solved_t rows with expected >= 100 "
            "(serially correlated points: descriptive, not a test)")
        add(f"en.{lab}.expected_solved_at_end", last[3], "groups", "derived",
            "sum_g 1 - exp(-m_g T/2^56) at the last group's found time, T = measured tries + tails")
    in_band = sum(1 for x in solved_rows if x[4] <= x[2] <= x[5])
    add("en.solved_t.frac_in_band", r(in_band / len(solved_rows), 3), "fraction", "derived",
        "en_solved_t rows with observed inside the band", n=len(solved_rows))
    add("en.solved_t.rows_below", sum(1 for x in solved_rows if x[2] < x[4]), "rows", "derived",
        "en_solved_t rows below the band")
    add("en.solved_t.rows_above", sum(1 for x in solved_rows if x[2] > x[5]), "rows", "derived",
        "en_solved_t rows above the band")

    # ---------------------------------------------------------------- 11. W/E[W] eight runs
    wew_rows = []
    # EN-F4 (review/figures-plan.md 5.8): set = the series, group = the row header; the estimated
    # share range in the earlier runs' header is read from the facts (min and max over the four)
    est = {p["label"]: facts[f"en.prior.{p['label']}.est_share"]["value"] for p in prior_rows}
    lo_e, hi_e = min(est, key=est.get), max(est, key=est.get)
    if (lo_e, hi_e) != ("P1", "D2"):
        raise SystemExit(f"EN-F4 header facts moved: estimated share min {lo_e}, max {hi_e}")
    SET_EARLY = "Earlier runs (studied because three ended slowly)"
    SET_E = "Pre-registered runs E1–E4"
    GRP_EARLY = f"Four earlier runs (calibrated work, {100 * est[lo_e]:.0f}–{100 * est[hi_e]:.0f}% estimated)"
    GRP_E = "Pre-registered runs E1–E4 (work measured)"
    for p in prior_rows:
        wew_rows.append([{"P1": "P1-D56"}.get(p["label"], p["label"]),
                         "Phases 1–2: effective tries, calibrated, partly estimated",
                         r(p["w"], 4), r(q025_1, 4), r(q975_1, 4), r(p["pct"], 3), SET_EARLY, GRP_EARLY])
    for lab, rid, _ in RUNS:
        lv = levels[rid]
        wew_rows.append([lab, "E1–E4: measured tries (pre-registered)",
                         r(lv["W_over_EW_derived"], 4),
                         r(lv["W_model_q025_derived"] / lv["E_W_derived"], 4),
                         r(lv["W_model_q975_derived"] / lv["E_W_derived"], 4),
                         r(100 * lv["percentile_derived"], 3), SET_E, GRP_E])
    # law histogram: expected runs per bin out of eight, under key_seed 1's law
    edges = np.round(np.arange(0.6, 1.8001, 0.1), 2)
    vals = [x[2] for x in wew_rows]
    hist_rows = []
    for a, b in zip(edges[:-1], edges[1:]):
        pa = A.max_cdf(ks1, a * ew1, D)
        pb = A.max_cdf(ks1, b * ew1, D)
        cnt = sum(1 for x in vals if a <= x < b)
        hist_rows.append([float(a), float(b), cnt, r(8 * (pb - pa), 5), r(pb - pa, 5)])
    if sum(h[2] for h in hist_rows) != 8:
        raise SystemExit("histogram does not hold all eight runs")
    add("en.law.p_outside_hist", r(1 - (A.max_cdf(ks1, 1.8 * ew1, D) - A.max_cdf(ks1, 0.6 * ew1, D)), 3),
        "probability", "derived", "1 - P(0.6 <= W/E[W] < 1.8), key_seed 1")

    # ---------------------------------------------------------------- 12. end-phase eight runs
    end_rows = []
    for p in prior_rows:
        end_rows.append([p["label"], "Phases 1–2 (fact base; Gamma interval)", r(p["end"], 4),
                         r(p["end_lo"], 4), r(p["end_hi"], 4), r(p["c"], 4), r(p["end_p"], 4)])
    end_rows.append(["P1–D5 pooled", "Phases 1–2 (fact base; Gamma interval)",
                     float(e1["value"]), float(e1["low"]), float(e1["high"]), None, 0.0105])
    for lab, rid, _ in RUNS:
        lv = levels[rid]
        end_rows.append([lab, "E1–E4 (pre-registered; Garwood interval)",
                         r(lv["end_ratio_derived"], 4), r(lv["end_ratio_ci95_lo_derived"], 4),
                         r(lv["end_ratio_ci95_hi_derived"], 4), r(lv["c_derived"], 4),
                         r(lv["end_P_derived"], 4)])
    end_rows.append(["E1–E4 pooled", "E1–E4 (pre-registered; Garwood interval)",
                     r(pend["end_ratio_derived"], 4), r(pend["end_ratio_ci95_lo_derived"], 4),
                     r(pend["end_ratio_ci95_hi_derived"], 4), None, r(pend["end_P_derived"], 4)])

    # ---------------------------------------------------------------- 13. detection figure rows
    detfig = []
    for b in (">200", "51–200", "11–50", "3–10", "1–2", "≤50"):
        row = [x for x in det_rows if x[0] == "pooled" and x[1] == b][0]
        detfig.append([b, "E1–E4, every try (pre-registered)", row[5], row[6], row[7], row[3],
                       row[4]])
    for b, src_b in ((">200", "201-1024"), ("51–200", "51-200"), ("11–50", "11-50"),
                     ("3–10", "3-10"), ("3–50", "3-50")):
        x = dbb[src_b]
        detfig.append([b, "P1, D2, D4, D5, verified tasks only (fact base)", float(x["ratio"]),
                       float(x["ratio_lo95"]), float(x["ratio_hi95"]), int(x["observed"]),
                       float(x["expected"])])
    detrun = [[x[0], x[5], x[6], x[7], x[3], x[4]] for x in det_rows if x[1] == "≤50"]
    # EN-F2 (review/figures-plan.md 5.7): the pre-registered test, E1-E4 by bin, and the earlier
    # runs' one comparable bin (3-50 open, verified tasks only)
    G_TEST, G_BINS, G_PRIOR = ("The pre-registered test", "E1–E4 by groups open",
                               "Earlier runs (verified tasks only)")
    TEST_ROW = "E1–E4, 50 or fewer groups open"
    pooled = {x[1]: x for x in det_rows if x[0] == "pooled"}
    det_test = [[G_TEST, TEST_ROW] + [pooled["≤50"][k] for k in (5, 6, 7, 3, 4)]]
    for b, name in ((">200", "more than 200"), ("51–200", "51–200"), ("11–50", "11–50"),
                    ("3–10", "3–10"), ("1–2", "1–2")):
        det_test.append([G_BINS, name] + [pooled[b][k] for k in (5, 6, 7, 3, 4)])
    x = dbb["3-50"]
    det_test.append([G_PRIOR, "3–50 groups open", float(x["ratio"]), float(x["ratio_lo95"]),
                     float(x["ratio_hi95"]), int(x["observed"]), float(x["expected"])])
    for row in det_test:
        row.append("matches found ÷ expected")

    # ---------------------------------------------------------------- write datasets
    data = {
        "en_wew": {
            "note": "Work to solve every group (W) over the law's mean E[W] for the eight D=56 runs. "
                    "P1-D5: calibrated effective tries / mean need from facts/stats/data/"
                    "luck_runtime_quantiles.csv (partly estimated; percentile = run time against "
                    "50,000 simulations of each run's fleet). E1-E4: measured tries at the last "
                    "group's first hit, from the pre-registered analysis (item2/analysis/"
                    "analyse_item2.py re-run on e-run/runs). lo/hi = the law's 2.5% and 97.5% "
                    "quantiles of W/E[W] for that run's own group sizes.",
            "columns": ["run", "basis", "w_over_ew", "law_lo", "law_hi", "percentile", "set",
                        "group"],
            "rows": wew_rows},
        "en_law_hist": {
            "note": "Law of W/E[W] for key_seed 1's 1,024 group sizes (W = max_g Exp(m_g/2^56)): "
                    "expected number of the eight runs per bin (8 x probability) against the count "
                    "of the eight runs observed there (values from en_wew). The E1-E4 laws "
                    "(key_seeds 2-5) differ from key_seed 1's by at most 0.13% at the 2.5% and 97.5% quantiles.",
            "columns": ["bin_lo", "bin_hi", "runs", "expected_runs", "probability"],
            "rows": hist_rows},
        "en_detection_bins": {
            "note": "Measure 1 (detection): matches found / expected (tries x K / 2^56) per bin of "
                    "groups open at each stat line's span midpoint. E1-E4 pooled over every stat "
                    "line of every attempt (pre-registered; Garwood 95%). For comparison, the fact "
                    "base's per-verified-task detection for P1, D2, D4, D5 (facts/stats/data/"
                    "detection_by_bin.csv; verified tasks only; its 1-2 bin is biased to 0 by "
                    "selection and is left out).",
            "columns": ["bin", "series", "ratio", "lo", "hi", "observed", "expected"],
            "rows": detfig},
        "en_detection_test": {
            "note": "EN-F2 view: measure 1 (matches found / expected, tries x K / 2^56) as tested: the "
                    "pre-registered pooled bin with 50 or fewer groups open, E1-E4 pooled by bin (both "
                    "from en_detection_all, every stat line of every attempt, Garwood 95%), and the fact "
                    "base's earlier runs on verified tasks with 3-50 groups open (facts/stats/data/"
                    "detection_by_bin.csv; its other bins are in en_detection_bins). series: one "
                    "colour for every row.",
            "columns": ["group", "label", "ratio", "lo", "hi", "observed", "expected", "series"],
            "rows": det_test},
        "en_detection_runs": {
            "note": "Measure 1 per run and pooled, bin <= 50 groups open (pre-registered; Garwood "
                    "95%). Source: item2/analysis/analyse_item2.py re-run on e-run/runs.",
            "columns": ["run", "ratio", "lo", "hi", "observed", "expected"],
            "rows": detrun},
        "en_detection_all": {
            "note": "Measure 1, every run and bin: stat lines, matches observed (owners), expected "
                    "(tries x K / 2^56), ratio and Garwood 95% interval. Source as en_detection_runs.",
            "columns": ["run", "bin", "lines", "observed", "expected", "ratio", "lo", "hi"],
            "rows": det_rows},
        "en_endphase": {
            "note": "Solution rate with <= 50 groups open relative to the same run's bulk rate "
                    "(time-change exposure, calibrated by c fitted on solutions 2-974). P1-D5: "
                    "facts/stats/data/endphase_bins.csv (observed, all_calibrated; tries partly "
                    "estimated), pooled from facts/stats/claims.csv E1-D56_all; interval = Gamma "
                    "(chi2 2n both ends, build_claims.gamma_rate_ci). E1-E4: pre-registered "
                    "measure 4 (Garwood, as the pre-registered script). p_slow = P(exposure at "
                    "least this large) under the model.",
            "columns": ["run", "series", "ratio", "lo", "hi", "c", "p_slow"],
            "rows": end_rows},
        "en_rate_bins": {
            "note": "Solution rate relative to bulk by groups open before each solution. P1-D5: "
                    "facts/stats/data/endphase_bins.csv summed over the four runs. E1-E4: "
                    "EXPLORATORY (not pre-registered), computed here with the pre-registered "
                    "measure 4 definitions (found-time order, measured tries curve plus estimated "
                    "tails, each run's c); its <= 50 row equals the pre-registered pooled end "
                    "ratio. Interval: Gamma (chi2 2n both ends) for both series.",
            "columns": ["series", "bin", "solutions", "calibrated_exposure", "ratio", "lo", "hi"],
            "rows": rate_rows},
        "en_solved_t": {
            "note": "Groups solved against minutes since the version-0 publish, for E1-E4: "
                    "observed = groups with a delivered hit by its earliest found_at (worker clock; "
                    "the referee accepted it a median 3.8-4.8 s later), as the pre-registered "
                    "measure 4 times W; expected = the law given the measured tries curve T(t) "
                    "(stat lines spread over their 30 s spans plus estimated tails, as the "
                    "pre-registered measure 4): sum_g 1 - exp(-m_g T/2^56), band = expected +- 1.96 "
                    "sd (sd^2 = sum p(1-p)), clipped to [0, 1024]. 399 evenly spaced times plus the "
                    "exact last found time per run (step-hold of the observed count).",
            "columns": ["run", "minute", "observed", "expected", "band_lo", "band_hi", "log2_tries"],
            "rows": solved_rows},
    }
    # ---------------------------------------------------------------- figures
    # review/figures-plan.md 5.7 and 5.8. EN-F1 and EN-F3 were merged into EN-F4 and EN-F2; EN-F5,
    # EN-F6 and EN-F7 were cut (their numbers are in EN-T8, EN-T11 and the exploratory text).
    def fv(fid):
        return facts[fid]["value"]

    def f3(fid, k="value"):
        return f"{facts[fid][k]:.3f}"

    def f2(fid, k="value"):
        return f"{facts[fid][k]:.2f}"

    def ordinal(x):
        n = int(round(x))
        return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"

    def sci(x):
        e = math.floor(math.log10(abs(x)))
        return f"{x / 10 ** e:.1f} × 10^−{-e}" if e < 0 else f"{x:g}"
    le50 = facts["en.det.pooled.le50"]
    p350 = facts["en.prior.detection_3_50"]
    if abs(le50["value"] - det_test[0][2]) > 1e-6 or abs(p350["value"] - det_test[-1][2]) > 1e-6:
        raise SystemExit("en_detection_test does not match its facts")
    pct_rows = [("P1-D56", "en.prior.P1.pct"), ("D2", "en.prior.D2.pct"), ("D4", "en.prior.D4.pct"),
                ("D5", "en.prior.D5.pct"), ("E1", "en.E1.pct"), ("E2", "en.E2.pct"), ("E3", "en.E3.pct"),
                ("E4", "en.E4.pct")]
    for (lab, fid), row in zip(pct_rows, wew_rows):
        if row[0] != lab or abs(row[5] - fv(fid)) > 0.01:
            raise SystemExit(f"en_wew row {row[0]} does not match {fid}")
    # fix round 2c (R2): the law's spread is open; count the D=56 runs above its 95th percentile
    above95 = [lab for lab, fid in pct_rows if fv(fid) > 95]
    add("en.d56.above_p95", len(above95), "runs", "derived",
        "count of the eight D=56 runs (en.prior.*.pct, en.E*.pct) above the law's 95th percentile: "
        + ", ".join(above95))
    add("en.d56.runs", len(pct_rows), "runs", "derived", "P1-D56, D2, D4, D5, E1-E4")

    def pct_label(lab, fid):  # one decimal where a run sits near the law's 95th-99th percentiles
        x = fv(fid)
        if x < 95:
            return ordinal(x)
        t = f"{x:.1f}"
        return t + ("th" if t[-1] not in "123" else {"1": "st", "2": "nd", "3": "rd"}[t[-1]])
    figures = [
        {"id": "EN-F2", "type": "interval_dots", "dataset": "en_detection_test",
         "title": "Matches found against expected, by groups still open",
         "headline": f"With 50 or fewer groups open, matches found met the law: {f3('en.det.pooled.le50')} "
                     f"({f3('en.det.pooled.le50', 'lo')}–{f3('en.det.pooled.le50', 'hi')})",
         "reads": "Each row is matches found ÷ matches the law expects, pooled over the runs and grouped by "
                  "how many groups were still open, with an exact (Garwood) 95% range for E1–E4 and a "
                  "Poisson one for the earlier runs.",
         "why": "Conclusion 3: a defect that slowed endings would push the 50-or-fewer row below 1, and "
                f"it sits at {f3('en.det.pooled.le50')}, so the current code loses no matches near the end.",
         "caption": "E1–E4: every stat line of every attempt, matches against tries × K / 2^56 at the "
                    "line's span midpoint (Garwood interval); earlier runs: the fact base's verified "
                    "tasks only (Poisson interval).",
         "source": "Data: the stat lines of runs E1–E4 (pre-registered analysis, re-run); the audited fact "
                   "base's detection by groups open for the four earlier runs",
         "x": {"col": "ratio", "label": "Matches found ÷ matches expected", "scale": "linear",
               "min": 0.75, "max": 1.15, "note": "1 = exactly as the law predicts"},
         "y": {"label": "Groups still open"},
         "roles": {"label": "label", "value": "ratio", "lo": "lo", "hi": "hi", "group": "group",
                   "series": "series"},
         "colors": {"matches found ÷ expected": 4},
         "highlight": {"rows": [TEST_ROW], "label": "the pre-registered test", "others": "other rows"},
         "zones": [{"axis": "value", "from": 0.75, "to": 1,
                    "label": "a defect: the whole interval would lie here"}],
         "reference": [{"kind": "value", "value": 1, "label": "the law"}],
         "callouts": [
             {"label": TEST_ROW, "group": G_TEST,
              "text": f"{le50['n']:,} matches: {f3('en.det.pooled.le50')} ({f3('en.det.pooled.le50', 'lo')}–"
                      f"{f3('en.det.pooled.le50', 'hi')})"},
             {"label": "3–50 groups open", "group": G_PRIOR,
              "text": f"{f3('en.prior.detection_3_50')} ({f3('en.prior.detection_3_50', 'lo')}–"
                      f"{f3('en.prior.detection_3_50', 'hi')}), verified tasks only"},
         ],
         "table_columns": ["observed", "expected"],
         "column_labels": {"group": "Set", "label": "Groups open", "ratio": "Found ÷ expected",
                           "lo": "95% low", "hi": "95% high", "observed": "Matches found",
                           "expected": "Matches expected"},
         "facts": ["en.det.pooled.le50", "en.det.pooled.gt200", "en.det.pooled.51-200",
                   "en.det.pooled.11-50", "en.det.pooled.3-10", "en.det.pooled.1-2",
                   "en.prior.detection_3_50"],
         "filter": []},
        {"id": "EN-F4", "type": "interval_dots", "dataset": "en_wew",
         "title": "Work to solve every group, eight D=56 runs",
         "headline": f"Three earlier D=56 runs needed {f2('en.prior.P1.w_over_ew')}–{f2('en.prior.D4.w_over_ew')} "
                     f"× the law's mean work; four new runs {f2('en.E.w_over_ew_min')}–"
                     f"{f2('en.E.w_over_ew_max')}",
         "reads": "Each dot is one D=56 run's work to solve every group ÷ the law's mean work, labelled "
                  "with its percentile under the law; the shaded zone lies above the law's 95th percentile.",
         "why": f"Conclusion 3: four unselected runs needed {f2('en.E.w_over_ew_min')}–"
                f"{f2('en.E.w_over_ew_max')} × the law's mean work, so plans use the mean without phase 2's "
                f"{f2('en.d64.excess')} × hedge (set on tries searched); with {fv('en.d56.above_p95')} of "
                f"{fv('en.d56.runs')} runs above the 95th percentile, the law's spread is not shown.",
         "caption": "Earlier runs: the audited fact base's calibrated effective tries; E1–E4: measured "
                    "tries at the last group's first hit; the zone starts at the law's 95th percentile for "
                    "key_seed 1's group sizes (E1–E4's own laws differ from it by at most "
                    f"{100 * fv('en.law.seed_quantile_max_rel_diff'):.2f}% at the 2.5% and 97.5% quantiles).",
         "source": "Data: the audited fact base's calibrated work of the four earlier runs; the "
                   "pre-registered analysis of runs E1–E4, re-run; the law for key_seed 1",
         "x": {"col": "w_over_ew", "label": "Work ÷ the law's mean work", "scale": "linear",
               "min": 0.6, "max": 1.8},
         "y": {"label": "Run"},
         "roles": {"label": "run", "value": "w_over_ew", "group": "group", "series": "set"},
         "colors": {SET_EARLY: 4, SET_E: 6},
         "zones": [{"axis": "value", "from": fv("en.law.q95"), "to": None,
                    "label": "above the law's 95th percentile"}],
         "reference": [{"kind": "value", "value": 1, "label": "the law's mean"}],
         "callouts": [{"label": lab, "text": pct_label(lab, fid), "ring": False, "side": "e"}
                      for lab, fid in pct_rows],
         "table_columns": ["percentile", "law_lo", "law_hi"],
         "column_labels": {"run": "Run", "group": "Set", "set": "Series",
                           "w_over_ew": "Work ÷ the law's mean work", "percentile": "Percentile under the law",
                           "law_lo": "Law 2.5%", "law_hi": "Law 97.5%"},
         "facts": ["en.prior.P1.w_over_ew", "en.prior.D2.w_over_ew", "en.prior.D4.w_over_ew",
                   "en.prior.D5.w_over_ew", "en.prior.P1.pct", "en.prior.D2.pct", "en.prior.D4.pct",
                   "en.prior.D5.pct", "en.prior.P1.est_share", "en.prior.D2.est_share",
                   "en.E1.w_over_ew", "en.E2.w_over_ew", "en.E3.w_over_ew", "en.E4.w_over_ew",
                   "en.E1.pct", "en.E2.pct", "en.E3.pct", "en.E4.pct", "en.E.w_over_ew_min",
                   "en.E.w_over_ew_max", "en.d64.excess", "en.d56.above_p95", "en.d56.runs",
                   "en.law.q95", "en.law.seed_quantile_max_rel_diff"],
         "filter": []},
    ]
    runs_ds = {"en_runs": {
        "note": "E1-E4 of the slow-endings investigation (phase 3). start/end = manifest "
                "started_at/ended_at (loop clock); spend = the lab's accounted fleet spent_usd "
                "(assumed billing tails included); machines_peak = most machines rented at once "
                "(fleet_state.json). Source: e-run/runs/<run_id>/.",
        "columns": ["run", "label", "phase", "start_utc", "end_utc", "D", "mode", "cards",
                    "providers", "machines_peak", "goal", "outcome", "wall_min", "spend_usd",
                    "notes"],
        "rows": run_rows}}

    figures.sort(key=lambda fsp: int(fsp["id"].split("F")[1]))
    lo, hi = gamma_ci(200, 200 / pend["end_ratio_derived"])
    add("en.end.pooled_gamma_lo", r(lo), "x bulk rate", "derived",
        "Gamma interval (chi2 2n both ends) on the pooled E1-E4 end ratio, for comparison")
    add("en.end.pooled_gamma_hi", r(hi), "x bulk rate", "derived",
        "Gamma interval (chi2 2n both ends) on the pooled E1-E4 end ratio, for comparison")

    def dump(name, obj):
        (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n")
    dump("en.json", data)
    dump("en-figures.json", figures)
    dump("en-facts.json", facts)
    dump("en-runs.json", runs_ds)

    if "--tables" in sys.argv:
        print_tables(e_info, prior_rows, det_rows, levels, res, rate_rows)
    print(f"en: {len(data)} datasets, {len(figures)} figures, {len(facts)} facts, "
          f"{len(run_rows)} runs; analysis re-run reproduces analysis-summary.md")
    return 0


def print_tables(e_info, prior_rows, det_rows, levels, res, rate_rows) -> None:
    """Markdown tables for content/40-endings.md (pasted, not generated at build time)."""
    def f(x, nd=3):
        return "not recorded" if x is None else f"{x:,.{nd}f}"
    print("\n# prior runs")
    for p in prior_rows:
        print(f"| {p['label']} | {p['run_id']} | {p['rented']} | {f(p['w'], 3)} | {p['pct']:.1f} | "
              f"{f(100 * p['est'], 0)} | {f(p['ver'], 3)} | {p['ver_pct']:.1f} | {p['goal']:.1f} | "
              f"{p['exp']:.1f} |")
    print("\n# prior end per run")
    for p in prior_rows:
        print(f"| {p['label']} | {p['c']:.3f} | {p['end']:.3f} | {p['end_lo']:.3f}–{p['end_hi']:.3f} | {p['end_p']:.3g} |")
    print("\n# E params")
    for lab, i in e_info.items():
        cards = ", ".join(f"{k.replace('RTX ', '')} {v}" for k, v in
                          sorted(i["cards"].items(), key=lambda kv: (-kv[1], kv[0])))
        print(f"| {lab} | {i['run_id']} | {i['key_seed']} | {i['K']:,} | {i['mode']} | "
              f"{','.join(i['providers'])} | {cards} | {i['rented']} | {i['ready']} | {i['peak']} | "
              f"{i['budget']:.0f} | {i['tasks_verified']} | {i['kernels']} | {i['reasons']} | "
              f"{i['n_stat']} {i['n_multi']} {i['n_hit']} {i['rerun_messages']}")
    print("\n# detection all")
    for x in det_rows:
        print(f"| {x[0]} | {x[1]} | {x[2]:,} | {x[3]:,} | {x[4]:,.1f} | {x[5]:.3f} | {x[6]:.3f}–{x[7]:.3f} |")
    print("\n# run level")
    for lab, i in e_info.items():
        lv = levels[i["run_id"]]
        print(f"| {lab} | 2^{math.log2(lv['E_W_derived']):.2f} | 2^{math.log2(lv['W_derived']):.2f} | "
              f"{lv['W_over_EW_derived']:.3f} | {lv['W_model_q025_derived'] / lv['E_W_derived']:.3f}–"
              f"{lv['W_model_q975_derived'] / lv['E_W_derived']:.3f} | {100 * lv['percentile_derived']:.1f} | "
              f"{100 * lv['W_tail_share_estimated']:.1f} | {lv['c_derived']:.3f} | "
              f"{lv['end_ratio_derived']:.3f} | {lv['end_ratio_ci95_lo_derived']:.3f}–"
              f"{lv['end_ratio_ci95_hi_derived']:.3f} | {lv['end_P_derived']:.4f} |")
    print("\n# costs")
    for lab, i in e_info.items():
        print(f"| {lab} | {i['budget']:.0f} | {i['spent']:.2f} | {f(i['tail_usd'], 2)} | "
              f"{i['loop_min']:.1f} | {i['goal_min']:.1f} | 2^{math.log2(i['tries']):.2f} | "
              f"{i['spent'] / (i['tries'] / TWO40):.4f} |")
    print("\n# rate bins")
    for x in rate_rows:
        print(f"| {x[0]} | {x[1]} | {x[2]} | {x[4]:.3f} | {x[5]:.3f}–{x[6]:.3f} |")


if __name__ == "__main__":
    sys.exit(main())
