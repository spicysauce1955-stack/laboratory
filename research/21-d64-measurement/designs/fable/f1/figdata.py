"""Data behind the figures, read from the same sources as facts.py. Embedded in the page as JSON."""
from __future__ import annotations

import csv
import math

import facts
from facts import FB, RUN, V, FACTS

U47 = 2.0**47


def r(x, n=4):
    return None if x is None else float(f"%.{n}g" % x) if abs(x) < 1e6 else round(x, 2)


def solve_curves():
    """Open groups against tries searched for the four D=56 runs of phases 1-2, with the model."""
    p = FB / "facts/perf/data/solve_vs_model.csv"
    out = {}
    for row in csv.DictReader(open(p)):
        if row["run"] not in ("P1-D56", "D2", "D4", "D5"):
            continue
        k = int(row["solution_k"])
        d = out.setdefault(row["run"], {"open": [], "obs": [], "mean": [], "p05": [], "p95": []})
        d["open"].append(1025 - k)  # groups open just before the k-th solution
        for key, col in (("obs", "observed_tries"), ("mean", "model_mean_tries"),
                         ("p05", "model_p05_tries"), ("p95", "model_p95_tries")):
            d[key].append(round(float(row[col]) / U47, 4))
    return out


def kernel():
    rows = []

    def add(group, card, fid, note=""):
        f = FACTS[fid]
        rows.append({"group": group, "card": card, "v": f["value"], "lo": f.get("lo"), "hi": f.get("hi"), "note": note})

    for c in ("RTX3090", "RTX4080", "RTX4090", "RTX5080", "RTX5090"):
        add("eo against mont32", c.replace("RTX", "RTX "), f"pf.kernel.eo_vs_mont32.{c}")
    for c in ("RTX3090", "RTX4080", "RTX4090", "RTX5080", "RTX5090"):
        add("shoup against eo", c.replace("RTX", "RTX "), f"pf.kernel.shoup_vs_eo.{c}")
    add("Key-check schedule, on shoup", "RTX 3090", "pf.kernel.shoup+pipe_csb_fence_vs_shoup+plain.RTX3090", "pipe_csb_fence")
    add("Key-check schedule, on shoup", "RTX 4090", "pf.kernel.shoup+pipe_fence_vs_shoup+plain.RTX4090", "pipe_fence")
    add("Key-check schedule, on shoup", "RTX 5080", "pf.kernel.shoup+pipe_vs_shoup+plain.RTX5080", "pipe")
    return rows


def w_over_ew():
    rows = []
    q = {r_["run"]: r_ for r_ in csv.DictReader(open(FB / "facts/stats/data/luck_runtime_quantiles.csv"))}
    for name in ("P1", "D2", "D4", "D5"):
        facts.F(f"st.q.{name}.ratio", float(q[name]["tries_used_over_mean_need"]), "x mean need", "estimated",
                f"handoff-2026-12-22/facts/stats/data/luck_runtime_quantiles.csv run={name} tries_used_over_mean_need")
        facts.F(f"st.q.{name}.pct", float(q[name]["observed_percentile"]), "model CDF", "estimated",
                f"handoff-2026-12-22/facts/stats/data/luck_runtime_quantiles.csv run={name} observed_percentile")
        facts.F(f"st.q.{name}.expected_min", float(q[name]["expected_min"]), "min", "estimated",
                f"handoff-2026-12-22/facts/stats/data/luck_runtime_quantiles.csv run={name} expected_min",
                lo=float(q[name]["q05_min"]), hi=float(q[name]["q95_min"]))
        rows.append({"run": name, "v": float(q[name]["tries_used_over_mean_need"]), "kind": "old",
                     "est": V(f"rp.old.est.{name}")})
    for name in ("E1", "E2", "E3", "E4"):
        rows.append({"run": name, "v": V(f"it2.{name}.W_over_EW"), "kind": "new",
                     "est": round(100 * V(f"it2.{name}.tail_share"), 1)})
    return {"rows": rows, "lo": V("it2.model_lo"), "hi": V("it2.model_hi"), "p50": V("rp.model.p50")}


def end_rate():
    rows = [{"label": "P1, D2, D4, D5 pooled", "v": V("st.E1-D56_all"), "lo": FACTS["st.E1-D56_all"]["lo"],
             "hi": FACTS["st.E1-D56_all"]["hi"], "kind": "old"},
            {"label": "the same without D5", "v": V("st.E1-D56_without_D5"), "lo": FACTS["st.E1-D56_without_D5"]["lo"],
             "hi": FACTS["st.E1-D56_without_D5"]["hi"], "kind": "old"}]
    for n in ("E1", "E2", "E3", "E4"):
        f = FACTS[f"it2.{n}.end_ratio"]
        rows.append({"label": n, "v": f["value"], "lo": f["lo"], "hi": f["hi"], "kind": "new"})
    f = FACTS["it2.end.pooled"]
    rows.append({"label": "E1 to E4 pooled", "v": f["value"], "lo": f["lo"], "hi": f["hi"], "kind": "new"})
    return rows


def detection():
    old = {}
    for row in csv.DictReader(open(FB / "facts/stats/data/detection_by_bin.csv")):
        if row["run"] == "all":
            old[row["open_groups_bin"]] = row
    rows = []
    for label, ob, nb in ((">200", "201-1024", ">200"), ("51–200", "51-200", "51-200"), ("11–50", "11-50", "11-50"),
                          ("3–10", "3-10", "3-10"), ("1–2", None, "1-2")):
        d = {"bin": label}
        if ob:
            o = old[ob]
            fid = f"st.det.{ob}"
            facts.F(fid + ".ratio", float(o["ratio"]), "observed/expected", "derived",
                    f"handoff-2026-12-22/facts/stats/data/detection_by_bin.csv run=all bin={ob}",
                    lo=float(o["ratio_lo95"]), hi=float(o["ratio_hi95"]), n=int(o["observed"]))
            facts.F(fid + ".obs", int(o["observed"]), "match lines", "measured",
                    f"handoff-2026-12-22/facts/stats/data/detection_by_bin.csv run=all bin={ob}")
            facts.F(fid + ".exp", float(o["expected"]), "match lines", "derived",
                    f"handoff-2026-12-22/facts/stats/data/detection_by_bin.csv run=all bin={ob}")
            d["old"] = [float(o["ratio"]), float(o["ratio_lo95"]), float(o["ratio_hi95"])]
        f = FACTS[f"it2.det.{nb}.ratio"]
        d["new"] = [f["value"], f["lo"], f["hi"]]
        rows.append(d)
    return rows


def block5():
    rid = "20261222-224103-6d3cc4"
    m = {"min": [], "obs": [], "exp": [], "lo": [], "hi": []}
    for row in csv.DictReader(open(RUN / "programme/analysis/all/matches_t.csv")):
        if row["run"] != rid:
            continue
        m["min"].append(int(row["minute"]))
        m["obs"].append(int(row["cum_matches_observed"]))
        m["exp"].append(round(float(row["cum_matches_expected"]), 1))
        m["lo"].append(float(row["band_lo"]))
        m["hi"].append(float(row["band_hi"]))
    s = {"min": [], "obs": [], "exp": [], "lo": [], "hi": [], "tries": []}
    rows = [row for row in csv.DictReader(open(RUN / "programme/analysis/all/solved_groups_t.csv")) if row["run"] == rid]
    t0 = float(rows[0]["s_since_run_start"])
    last_t = -1e9
    for i, row in enumerate(rows):
        t = float(row["s_since_run_start"])
        if t - last_t < 20 and i != len(rows) - 1:
            continue
        last_t = t
        s["min"].append(round(t / 60, 2))
        s["obs"].append(int(row["cum_solved_observed"]))
        s["exp"].append(round(float(row["cum_solved_expected"]), 1))
        s["lo"].append(round(float(row["band_lo"]), 1))
        s["hi"].append(round(float(row["band_hi"]), 1))
        s["tries"].append(round(float(row["log2_cum_tries"]), 3))
    return {"matches": m, "solved": s}


def forest(prog):
    rows = []
    for p in prog:
        if p.get("ratio") is None or p["D"] != 52:
            continue
        K = p["log2K"]
        lab = {"2": "B2", "3": "B3", "4": "B4"}[p["block"]]
        if p["block"] == "2":
            desc = f"{p['card'][4:]} {p['providers'].capitalize()}"
        elif p["block"] == "3":
            desc = f"{p['card'][4:]}, K = 2^{K:.0f}" + ("" if p["N"] == 1024 else f", N = 2^{math.log2(p['N']):.0f}")
        else:
            desc = f"5080, {p['searching']} machine" + ("s" if p["searching"] > 1 else "")
        rows.append({"label": f"{lab}  {desc}", "block": p["block"], "v": r(p["ratio"], 5), "lo": r(p["rlo"], 5),
                     "hi": r(p["rhi"], 5), "n": p["obs"]})
    rows.sort(key=lambda x: (x["block"],))
    f = FACTS["d64.all.D52.match_ratio"]
    rows.append({"label": "All 26 runs at D = 52", "block": "P", "v": r(f["value"], 5), "lo": r(f["lo"], 5), "hi": r(f["hi"], 5),
                 "n": int(V("d64.all.D52.matches_observed"))})
    f = FACTS["d64.b5.match_ratio"]
    rows.append({"label": "Block 5 at D = 64", "block": "5", "v": r(f["value"], 5), "lo": r(f["lo"], 5), "hi": r(f["hi"], 5),
                 "n": int(V("d64.b5.matches_observed"))})
    return rows


def hardware():
    rows = []
    for card in ("3090", "4090", "5080", "5090"):
        for prov in ("salad", "vast"):
            base = f"d64.hw.{card}.{prov}"
            if base + ".D64.rate" not in FACTS:
                continue
            rows.append({"card": "RTX " + card, "prov": prov,
                         "rate": [V(base + ".D52.rate"), V(base + ".D64.rate")],
                         "cost": [V(base + ".D52.usd_per_2p40_in_task"), V(base + ".D64.usd_per_2p40_in_task")]})
    b5 = [{"prov": p, "rate": V(f"d64.b5.{p}.rate"), "rlo": FACTS[f"d64.b5.{p}.rate"]["lo"], "rhi": FACTS[f"d64.b5.{p}.rate"]["hi"],
           "cost": V(f"d64.b5.{p}.usd_per_2p40_in_task"), "clo": FACTS[f"d64.b5.{p}.usd_per_2p40_in_task"]["lo"],
           "chi": FACTS[f"d64.b5.{p}.usd_per_2p40_in_task"]["hi"]} for p in ("salad", "vast")]
    return {"rows": rows, "b5": b5}


def ksweep():
    out = {}
    for card, ks in (("5080", (18, 20, 22, 24, 26)), ("3090", (18, 20, 22, 24, 26)), ("5090", (22, 24))):
        out[card] = [{"k": k, "v": V(f"d64.k.{card}.K{k}.N1024.rate"), "lo": FACTS[f"d64.k.{card}.K{k}.N1024.rate"]["lo"],
                      "hi": FACTS[f"d64.k.{card}.K{k}.N1024.rate"]["hi"]} for k in ks]
    return out


def scaling():
    rows = []
    for n in (1, 4, 16, 62, 94, 115):
        b = f"d64.scale.n{n}"
        rows.append({"n": n, "per": V(b + ".log2_per_machine"), "agg": V(b + ".log2_aggregate"),
                     "tick50": V(b + ".tick_s_p50_scheduled"), "tick95": V(b + ".tick_s_p95_scheduled"),
                     "up50": V(b + ".up_s_p50"), "down50": V(b + ".down_s_p50"), "pass50": V(b + ".pass_s_p50")})
    return {"rows": rows, "sd": V("d64.machine_rate.sd_pooled"), "slope": V("d64.scale.tick_p50_slope"),
            "icpt": V("d64.scale.tick_p50_intercept")}


def build(src):
    return {"solve": solve_curves(), "kernel": kernel(), "wew": w_over_ew(), "endrate": end_rate(),
            "det": detection(), "b5": block5(), "forest": forest(src["programme"]), "hw": hardware(),
            "ksweep": ksweep(), "scaling": scaling()}


if __name__ == "__main__":
    import json
    src = facts.build_all()
    d = build(src)
    print({k: (len(v) if hasattr(v, "__len__") else v) for k, v in d.items()})
    print(len(json.dumps(d)))
    print(d["forest"][:3], len(d["b5"]["solved"]["min"]))
