#!/usr/bin/env python3
"""Read the D=64 programme's saved analysis outputs (read-only) and write phase4.json.

Inputs (never modified):
  A = .worktrees/d64-run/programme/analysis/{all,block2..5,smoke}/{summary.json,setups.csv,
      matches_t.csv,solved_groups_t.csv,scaling.csv,checks.csv}
  F = research/21-d64-measurement/facts.json
Output: phase4.json beside this script (per-run rows, block-5 time series, block membership).
"""
import csv, json, math, os, collections
W = "/home/user/.superset/projects/laboratory/.worktrees"
A = f"{W}/d64-run/programme/analysis"
HERE = os.path.dirname(os.path.abspath(__file__))

def rows(p):
    with open(p) as fh:
        return list(csv.DictReader(fh))

block_of = {}
for b in ("block2", "block3", "block4", "block5"):
    for r in json.load(open(f"{A}/{b}/summary.json"))["runs"]:
        block_of.setdefault(r["run"], b)
smoke = json.load(open(f"{A}/smoke/summary.json"))["runs"][0]["run"]

summ = json.load(open(f"{A}/all/summary.json"))
setups = rows(f"{A}/all/setups.csv")
by = collections.defaultdict(dict)
for r in setups:
    by[(r["run"], r["card"], r["vendor"])][r["quantity"]] = r

def val(d, q, f="value"):
    r = d.get(q)
    if not r or r[f] in ("", None):
        return None
    return float(r[f])

runs = []
for r in summ["runs"]:
    rid = r["run"]
    keys = [k for k in by if k[0] == rid]
    parts = sorted(k for k in keys if k[1] not in ("all", "run"))
    runrow = by.get((rid, "run", "run"), {})
    allrow = by.get((rid, "all", "all"), {})
    top = allrow if len(parts) > 1 else by[parts[0]]
    disp = None
    out = {
        "run": rid, "block": block_of[rid], "smoke": rid == smoke,
        "D": r["D"]["value"], "N": r["N"]["value"], "M": r["params"]["group_size"],
        "log2_K": r["log2_K"]["value"], "work_log2": math.log2(int(r["params"]["work"])),
        "key_seed": int(r["params"]["key_seed"]), "measure_max_s": int(r["params"]["measure_max_s"]),
        "target": int(r["params"]["measure_target_matches"]),
        "cards": sorted({k[1] for k in parts}), "vendors": sorted({k[2] for k in parts}),
        "machines": r["machines"]["value"], "stat_lines": r["stat_lines"]["value"],
        "invalid_lines": r["invalid_stat_lines"]["value"],
        "log2_tries": r["log2_tries"]["value"],
        "obs": r["matches_observed"]["value"], "exp": r["matches_expected"]["value"],
        "ratio": r["match_ratio"]["value"], "lo": r["match_ratio"]["ci_lo"], "hi": r["match_ratio"]["ci_hi"],
        "resc_p": r["rescaling"].get("p_value"),
        "spent": r["lab_spent_usd"]["value"], "rented_usd": r["rented_usd"]["value"],
        "tail_usd": r["tail_usd"]["value"], "end_reason": r["end_reason"], "status": r["status"],
        "git_commit": r["git_commit"][:7], "lab_version": r["lab_version"],
        "searching": val(top, "machines_searching"),
        "solved_obs": val(runrow, "solved_groups_observed"),
        "solved_exp": val(runrow, "solved_groups_expected"),
        "solved_lo": val(runrow, "solved_groups_expected", "ci_lo"),
        "solved_hi": val(runrow, "solved_groups_expected", "ci_hi"),
        "solved_lower_bound": "lower bound" in (runrow.get("solved_groups_observed", {}).get("note") or ""),
        "parts": [],
    }
    for k in parts:
        d = by[k]
        out["parts"].append({
            "card": k[1], "vendor": k[2],
            "machines": val(d, "machines"), "searching": val(d, "machines_searching"),
            "bid": val(d, "machines_bid"),
            "rate": val(d, "log2_tries_per_s"), "rate_lo": val(d, "log2_tries_per_s", "ci_lo"),
            "rate_hi": val(d, "log2_tries_per_s", "ci_hi"),
            "dph": val(d, "dph"), "dph_kind": d["dph"]["kind"],
            "boot_s": val(d, "boot_s"), "life_s": val(d, "life_s"),
            "intask": val(d, "usd_per_2p40_in_task"), "intask_lo": val(d, "usd_per_2p40_in_task", "ci_lo"),
            "intask_hi": val(d, "usd_per_2p40_in_task", "ci_hi"),
            "rented": val(d, "usd_per_2p40_all_rented"),
            "tail1": val(d, "usd_per_2p40_all_rented_tail_k1"),
        })
    runs.append(out)

# dispersion per run from checks.csv (all)
for c in rows(f"{A}/all/checks.csv"):
    if c["check"] == "dispersion":
        for o in runs:
            if o["run"] == c["run"]:
                o["dispersion"] = float(c["observed"]) if c["observed"] else None
                o["dispersion_p"] = float(c["p_value"]) if c.get("p_value") else None

# block 5 time series
mt = [r for r in rows(f"{A}/block5/matches_t.csv")]
matches_t = [{"min": int(r["minute"]), "obs": float(r["cum_matches_observed"]),
              "exp": float(r["cum_matches_expected"]), "lo": float(r["band_lo"]), "hi": float(r["band_hi"]),
              "log2_tries": float(r["log2_cum_tries"]) if r["log2_cum_tries"] else None,
              "machines": int(r["machines_reporting"])} for r in mt]
sg = rows(f"{A}/block5/solved_groups_t.csv")
# thin to the last line at or before each 60 s mark (20,106 lines -> ~105 points)
solved_t = []
nxt = 0.0
last = None
for r in sg:
    t = float(r["s_since_run_start"])
    while t > nxt and last is not None:
        solved_t.append(last | {"t_min": nxt / 60.0}); nxt += 60.0
    if last is None and t > nxt:
        nxt = 60.0 * math.ceil(t / 60.0)
    last = {"obs": float(r["cum_solved_observed"]), "exp": float(r["cum_solved_expected"]),
            "lo": float(r["band_lo"]), "hi": float(r["band_hi"]),
            "log2_tries": float(r["log2_cum_tries"])}
solved_t.append(last | {"t_min": float(sg[-1]["s_since_run_start"]) / 60.0})

json.dump({"runs": runs, "matches_t": matches_t, "solved_t": solved_t,
           "sources": {"runs": "analysis/all/summary.json + all/setups.csv + all/checks.csv",
                       "matches_t": "analysis/block5/matches_t.csv",
                       "solved_t": "analysis/block5/solved_groups_t.csv (last line at or before each minute)"}},
          open(f"{HERE}/phase4.json", "w"), indent=1)
print(len(runs), "runs;", len(matches_t), "minutes;", len(solved_t), "solved points")
