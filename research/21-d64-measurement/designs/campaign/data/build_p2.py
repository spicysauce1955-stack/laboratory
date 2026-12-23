#!/usr/bin/env python3
"""Rebuild the phase-2 datasets, figure specs, facts and run list of the campaign report.

Phase 2 = 2026-12-21 18:32 UTC to 2026-12-22 05:10 UTC (second $100 budget): vendor work,
kernel rounds (shoup, lookup), hardware probes, runs D1-D5, the live re-run bug and its fix,
and the D=64 options phase 2 produced.

Inputs (all read-only):
  * the audited fact base  .../hit-stats/.superpowers/handoff-2026-12-22/facts/{perf,stats,build}
    (canonical numbers; its scripts derive them from the run directories);
  * the run directories in the run worktrees (manifest.json, fleet_spec.json, fleet_state.json,
    live/log.jsonl) for run parameters, the run list and the observed solved-groups series;
  * the phase-2 reports in research/20-live-tasks/ and the plan ledger (progress.md and the
    workstream reports) for numbers that exist only as text; each such fact names its file and line,
    found here by an anchor string so a moved or edited line fails the build instead of drifting.

Outputs (in this directory): p2.json, p2-figures.json, p2-facts.json, p2-runs.json.
Pure standard library; deterministic (no clocks, no randomness): two runs give identical bytes.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
WT = "/home/user/.superset/projects/laboratory/.worktrees"
FB = WT + "/hit-stats/.superpowers/handoff-2026-12-22/facts"
CHECK = WT + "/hit-stats/.superpowers/handoff-2026-12-22/check-summary.txt"
R20 = WT + "/measure/research/20-live-tasks"
LEDGER = WT + "/live-tasks/.superpowers/sdd/2026-12-21-live-tasks-powchain"

SHORT = [  # long path prefix -> short name used in "source" strings
    (FB + "/", "facts/"),
    (CHECK, "handoff-2026-12-22/check-summary.txt"),
    (R20 + "/", "research/20-live-tasks/"),
    (LEDGER + "/", "ledger/"),
    (WT + "/", "worktrees/"),
]

TO40 = 2 ** 40 / 1e12  # $ per 1e12 tries -> $ per 2^40 tries


def short(p: str) -> str:
    for a, b in SHORT:
        if p.startswith(a):
            return b + p[len(a):]
    return p


def read_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fnum(x):
    if x is None or x == "":
        return None
    return float(x)


def l2(x: float) -> float:
    return math.log2(x)


def r(x, n=6):
    """Round for storage (keeps datasets small and stable)."""
    if x is None:
        return None
    if isinstance(x, (int,)) and not isinstance(x, bool):
        return x
    return float(f"{x:.{n}g}")


def ts(s: str) -> float:
    s = s.replace("Z", "+00:00")
    return datetime.fromisoformat(s).timestamp()


def iso(s: str | None) -> str | None:
    if not s:
        return None
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------------------------
# facts
# --------------------------------------------------------------------------------------------
FACTS: dict[str, dict] = {}


def fact(fid: str, value, unit: str, basis: str, source: str) -> None:
    if fid in FACTS:
        raise SystemExit(f"duplicate fact id {fid}")
    if isinstance(value, float):
        value = r(value, 6)
    FACTS[fid] = {"value": value, "unit": unit, "basis": basis, "source": source}


_LINES: dict[str, list[str]] = {}


def at(path: str, anchor: str) -> str:
    """'file:line' of the first line containing anchor; the build fails if it is missing."""
    if path not in _LINES:
        with open(path, encoding="utf-8") as f:
            _LINES[path] = f.read().split("\n")
    for i, line in enumerate(_LINES[path], 1):
        if anchor in line:
            return f"{short(path)}:{i}"
    # the anchor may wrap across lines: search the text with line breaks as spaces
    norm = " ".join(anchor.split())
    starts, text, pos = [], [], 0
    for line in _LINES[path]:
        starts.append(pos)
        piece = " ".join(line.split())
        text.append(piece)
        pos += len(piece) + 1
    joined = " ".join(text)
    k = joined.find(norm)
    if k >= 0:
        i = max(j for j, st in enumerate(starts) if st <= k)
        return f"{short(path)}:{i + 1}"
    raise SystemExit(f"anchor not found in {path}: {anchor!r}")


def row_of(path: str, **match) -> dict:
    for row in read_csv(path):
        if all(row.get(k) == v for k, v in match.items()):
            return row
    raise SystemExit(f"no row {match} in {path}")


def csrc(path: str, **match) -> str:
    keys = ", ".join(f"{k}={v}" for k, v in match.items())
    return f"{short(path)} row {keys}"


def claim(path: str, cid: str) -> tuple[dict, str]:
    row = row_of(path, id=cid)
    return row, f"{short(path)} row {cid}"


PERF = FB + "/perf/data"
STATS = FB + "/stats/data"
BUILD = FB + "/build/scripts"
PERF_CLAIMS = FB + "/perf/claims.csv"
STATS_CLAIMS = FB + "/stats/claims.csv"

# --------------------------------------------------------------------------------------------
# the phase-2 run list (spend.md, Phase 2 section; build/scripts/money_split.py groups)
# --------------------------------------------------------------------------------------------
# (run_id, worktree, label, workstream)
P2_RUNS = [
    # A: hardware probes (gpu_probe.py, one card each)
    ("20261221-183219-0d130f", "hw-probe", "HW probe RTX 4090 Salad", "A"),
    ("20261221-183223-f62f14", "hw-probe", "HW probe RTX 3090 Salad (first try)", "A"),
    ("20261221-183228-5aa726", "hw-probe", "HW probe RTX 4070 Ti Super Salad", "A"),
    ("20261221-183718-bbc7a0", "hw-probe", "HW probe RTX 4090 Vast", "A"),
    ("20261221-183723-487e92", "hw-probe", "HW probe RTX 4070 Ti Super Vast", "A"),
    ("20261221-184214-ec3bb9", "hw-probe", "HW probe RTX 5070 Ti Vast", "A"),
    ("20261221-184727-29c35b", "hw-probe", "HW probe RTX 3080 Vast", "A"),
    ("20261221-184807-54e6cd", "hw-probe", "HW probe RTX 5060 Ti Vast", "A"),
    ("20261221-185109-089678", "hw-probe", "HW probe RTX 5090 Salad (no stock)", "A"),
    ("20261221-185113-3c81fe", "hw-probe", "HW probe RTX 4070 Ti Salad (no stock)", "A"),
    ("20261221-185341-3126a2", "hw-probe", "HW probe RTX 5090 Vast", "A"),
    ("20261221-185345-51e9e9", "hw-probe", "HW probe RTX 4070 Ti Vast", "A"),
    ("20261221-185349-568d8e", "hw-probe", "HW probe RTX 3090 Vast", "A"),
    ("20261221-190004-ebebf1", "hw-probe", "HW probe RTX 5080 Salad", "A"),
    ("20261221-190414-35cfa4", "hw-probe", "HW probe RTX 4090 Salad (retry)", "A"),
    ("20261221-190418-747da0", "hw-probe", "HW probe RTX 5090 Salad (retry)", "A"),
    ("20261221-191127-bf1416", "hw-probe", "HW probe RTX 5070 Ti Vast (same host)", "A"),
    ("20261221-191133-bedcec", "hw-probe", "HW probe RTX 4070 Ti Super Salad (retry)", "A"),
    ("20261221-191707-8fb2e4", "hw-probe", "HW probe RTX 3090 Salad (retry)", "A"),
    ("20261221-191944-b987ba", "hw-probe", "HW probe RTX 4070 Ti Salad (retry)", "A"),
    ("20261221-191949-18923e", "hw-probe", "HW probe RTX 4070 Ti Super Salad (retry 2)", "A"),
    # B: vendor validation (tiny live D=40 runs)
    ("20261221-185833-fa0e9b", "vendor-vast", "Vast check A: 4090 bids", "B"),
    ("20261221-190040-253920", "vendor-vast", "Vast check B: 5080 bid + on-demand", "B"),
    ("20261221-190516-18c2fe", "vendor-salad", "Salad check: 8 x 5080 ramp", "B"),
    ("20261221-190532-ad1870", "vendor-salad", "Boot hand-off check: Vast 5080", "B"),
    ("20261221-190544-685efd", "vendor-salad", "Boot hand-off check: RunPod 5080", "B"),
    ("20261221-191117-59f11d", "vendor-vast", "Vast check C: 4 x 4090 bids", "B"),
    ("20261221-192839-879555", "vendor-vast", "Vast check D: unverified hosts", "B"),
    ("20261221-194225-68a2cb", "vendor-salad", "Salad fix-round check: 1 x 5080", "B"),
    # C: kernel, shoup round
    ("20261221-184833-f001c3", "powchain-kernel", "Kernel shoup probe 5080 (hung)", "C1"),
    ("20261221-184847-226fd6", "powchain-kernel", "Kernel shoup probe 4080 (hung)", "C1"),
    ("20261221-191353-e0322d", "powchain-kernel", "Kernel shoup probe 5080 (spill)", "C1"),
    ("20261221-192232-3f6d94", "powchain-kernel", "Kernel shoup probe 5080", "C1"),
    ("20261221-192246-6b593f", "powchain-kernel", "Kernel shoup probe 4080", "C1"),
    ("20261221-193916-1fe798", "powchain-kernel", "Kernel shoup probe 3090", "C1"),
    ("20261221-193930-35e8f3", "powchain-kernel", "Kernel shoup probe 4090", "C1"),
    ("20261221-193943-39c2d2", "powchain-kernel", "Kernel shoup probe 5090", "C1"),
    ("20261221-195222-7c8efe", "powchain-kernel", "Kernel shoupl probe 3090", "C1"),
    ("20261221-195236-582651", "powchain-kernel", "Kernel shoupl probe 4080", "C1"),
    ("20261221-195250-b7e872", "powchain-kernel", "Kernel shoupl probe 5080", "C1"),
    ("20261221-200301-af7eff", "powchain-kernel", "Kernel auto: tiny live 5080", "C1"),
    # C: kernel, lookup round
    ("20261221-234338-867df1", "powchain-lookup", "Lookup probe 1 3090 Salad", "C2"),
    ("20261221-234350-338aae", "powchain-lookup", "Lookup probe 1 5080 Vast", "C2"),
    ("20261221-234358-85f648", "powchain-lookup", "Lookup probe 1 4090 Vast", "C2"),
    ("20261222-000308-b19048", "powchain-lookup", "Lookup probe 2 3090 Salad", "C2"),
    ("20261222-000316-a01d5d", "powchain-lookup", "Lookup probe 2 5080 Vast", "C2"),
    ("20261222-001709-6fb29e", "powchain-lookup", "Lookup probe 3 3090 Salad (GPU lost)", "C2"),
    ("20261222-001717-be2bd7", "powchain-lookup", "Lookup probe 3 4090 Vast", "C2"),
    ("20261222-002647-8d6663", "powchain-lookup", "Lookup probe 4 3090 Vast", "C2"),
    # D: end-to-end runs
    ("20261221-195857-f9f1d7", "d-run", "D1", "D"),
    ("20261221-203415-f5e513", "d2-run", "D2", "D"),
    ("20261221-203500-3967d2", "d2-run", "D3", "D"),
    ("20261221-231839-20e3bf", "d4-run", "D4", "D"),
    ("20261222-015309-78a1a8", "d5-run", "D5", "D"),
]
D_RUNS = {"D1": "20261221-195857-f9f1d7", "D2": "20261221-203415-f5e513",
          "D3": "20261221-203500-3967d2", "D4": "20261221-231839-20e3bf",
          "D5": "20261222-015309-78a1a8"}
D_WT = {"D1": "d-run", "D2": "d2-run", "D3": "d2-run", "D4": "d4-run", "D5": "d5-run"}


def run_dir(wt: str, rid: str) -> str:
    return f"{WT}/{wt}/runs/{rid}"


def load_json(p: str):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def overrides(task: dict) -> dict:
    out = {}
    for o in task.get("overrides", []):
        k, _, v = o.partition("=")
        out[k] = v
    return out


def run_params(wt: str, rid: str) -> dict:
    d = run_dir(wt, rid)
    spec = load_json(d + "/fleet_spec.json")
    man = load_json(d + "/manifest.json")
    state = load_json(d + "/fleet_state.json")
    tasks = spec.get("tasks") or []
    ov = overrides(tasks[0]) if tasks else {}
    machines = list(state["machines"].values()) if isinstance(state["machines"], dict) \
        else state["machines"]
    by_prov: dict[str, int] = {}
    cards: dict[str, int] = {}
    for m in machines:
        by_prov[m["provider"]] = by_prov.get(m["provider"], 0) + 1
        g = m.get("gpu_name") or "?"
        cards[g] = cards.get(g, 0) + 1
    # peak number of rented machines at once, from rent/end times
    ev = []
    for m in machines:
        if m.get("rented_at"):
            ev.append((ts(m["rented_at"]), 1))
            if m.get("ended_at"):
                ev.append((ts(m["ended_at"]), -1))
    ev.sort(key=lambda e: (e[0], e[1]))
    cur = peak = 0
    for _, dlt in ev:
        cur += dlt
        peak = max(peak, cur)
    fleet = man.get("fleet") or {}
    gs = ov.get("group_size")
    if gs and "-" in gs:
        lo, hi = (int(x) for x in gs.split("-"))
    elif gs:
        lo = hi = int(gs)
    else:
        lo = hi = None
    groups = int(ov["groups"]) if "groups" in ov else None
    return dict(
        run_id=rid, worktree=wt, spec=spec, manifest=man, machines=machines,
        D=int(ov["difficulty"]) if "difficulty" in ov else None,
        N=groups, M_lo=lo, M_hi=hi,
        work=int(ov["work"]) if "work" in ov else None, n_tasks=len(tasks),
        mode=spec.get("mode"), accelerators=spec.get("accelerators"),
        providers=spec.get("providers"), machines_asked=spec.get("machines"),
        max_machines=spec.get("max_machines"), budget=spec.get("budget_usd"),
        bids=bool(spec.get("vast_interruptible")), unverified=bool(spec.get("vast_unverified")),
        salad_priority=spec.get("salad_priority") if "salad" in (spec.get("providers") or []) else None,
        command=spec.get("command"), commit=(man.get("code") or {}).get("git_commit", "")[:7],
        status=man.get("status"), end_reason=man.get("end_reason") or "",
        started=man.get("started_at"), ended=man.get("ended_at"),
        spent=fleet.get("spent_usd"), rented=len(machines), by_prov=by_prov, cards=cards,
        peak=peak,
        interruptible=sum(1 for m in machines if m.get("interruptible")),
        preempted=sum(1 for m in machines if m.get("preempted_at")),
        never_ready=sum(1 for m in machines if not m.get("ready_at")),
    )


# --------------------------------------------------------------------------------------------
# group sizes and the solved-groups law (copy of derive.group_sizes, as the fact base keeps one)
# --------------------------------------------------------------------------------------------
def group_sizes(key_seed=1, groups=1024, lo=3072, hi=5120):
    return [lo + int.from_bytes(hashlib.sha256(b"powchain-size:%d:%d" % (key_seed, i)).digest())
            % (hi - lo + 1) for i in range(1, groups + 1)]


SIZES = group_sizes()


def solved_law(W: float, D: int) -> tuple[float, float]:
    """Mean and variance of the number of solved groups after W tries (each try checks every
    key; group g is solved with probability 1 - exp(-W m_g / 2^D))."""
    mean = var = 0.0
    for m in SIZES:
        p = -math.expm1(-W * m / 2 ** D)
        mean += p
        var += p * (1 - p)
    return mean, var


def solutions_from_log(path: str) -> tuple[float, list[float]]:
    """(time of version 0, sorted acceptance times) from a run's live/log.jsonl call lines."""
    t0 = None
    acc = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            if d.get("kind") != "call":
                continue
            t = ts(d["at"])
            if d.get("version") == 0 and t0 is None:
                t0 = t
            for v in d.get("verdicts", []):
                if v.get("verdict") == "accepted":
                    acc.append(t)
    acc.sort()
    return t0, acc


# ============================================================================================
def main() -> None:
    datasets: dict[str, dict] = {}
    figures: list[dict] = []

    # ---------------------------------------------------------------- run parameters (raw)
    params = {lab: run_params(wt, rid) for (rid, wt, lab, ws) in P2_RUNS}
    allp = {rid: params[lab] for (rid, wt, lab, ws) in P2_RUNS}

    # D-run parameter table
    perf_runs = {r_["run"]: r_ for r_ in read_csv(PERF + "/run_summary.csv")}
    rows = []
    kern = {"D1": "eo (debba94)", "D2": "shoup via auto (8d0743d)", "D3": "shoup via auto (8d0743d)",
            "D4": "shoup; eo on the 3090 (f0af8e2)",
            "D5": "shoup + lookup auto: pipe on 5080, pipe_csb_fence on 3090 (bc0efd6)"}
    for lab in ["D1", "D2", "D3", "D4", "D5"]:
        p = params[lab]
        K = sum(group_sizes(1, p["N"], p["M_lo"], p["M_hi"]))
        rows.append([
            lab, p["run_id"], p["D"], p["N"], f"{p['M_lo']:,}–{p['M_hi']:,}", K, r(l2(K), 6),
            {"optimize": "optimise"}.get(p["mode"], p["mode"]), "/".join(a.replace("RTX", "RTX ") for a in p["accelerators"]),
            "+".join(p["providers"]), p["machines_asked"] if p["machines_asked"] else p["max_machines"],
            "max" if p["machines_asked"] is None else "fixed", p["rented"], p["peak"],
            "yes" if p["bids"] else "no", "yes" if p["unverified"] else "no", p["budget"],
            p["n_tasks"], r(l2(p["work"]), 6), kern[lab], p["commit"],
        ])
    datasets["p2_params_d"] = {
        "note": "Parameters of runs D1-D5, read from each run's fleet_spec.json (task overrides, "
                "providers, budget, mode, Vast flags), manifest.json (code commit) and "
                "fleet_state.json (machines rented; peak = most machines rented at once from rent/end "
                "times). K = sum of the drawn group sizes (key_seed 1). Goal of every run: all N groups "
                "solved. Run dirs: worktrees/{d-run,d2-run,d4-run,d5-run}/runs/<id>/.",
        "columns": ["run", "run_id", "D", "N", "M", "K", "log2_K", "mode", "cards", "providers",
                    "machines_asked_or_cap", "fleet", "machines_rented", "machines_peak", "vast_bids",
                    "vast_unverified", "budget_usd", "tasks", "log2_work", "kernel", "commit"],
        "rows": rows,
    }

    # probe and validation run groups
    def grp(ws_):
        return [params[lab] for (rid, wt, lab, ws) in P2_RUNS if ws == ws_]
    rows = []
    for ws_, name in [("A", "Hardware probes (gpu_probe.py)"), ("B", "Vendor validation (live, D=40)"),
                      ("C1", "Kernel round 2: shoup probes + 1 live"), ("C2", "Kernel round 3: lookup probes")]:
        g = grp(ws_)
        n = len(g)
        rented = sum(p["rented"] for p in g)
        spent = sum(p["spent"] or 0 for p in g)
        launched = sum(1 for p in g if p["rented"] > 0)
        ds = sorted({(str(p["D"]) + " (live)") if p["D"] else "52 (probe)" for p in g})
        commits = sorted({p["commit"] for p in g})
        provs = sorted({x for p in g for x in p["providers"]})
        budgets = sorted({p["budget"] for p in g})
        rows.append([ws_, name, n, launched, rented, "; ".join(ds),
                     "+".join(provs), "/".join(f"{b:g}" for b in budgets), r(spent, 6),
                     ", ".join(commits)])
    datasets["p2_params_small"] = {
        "note": "Phase-2 probe and validation runs grouped by workstream, from each run's "
                "fleet_spec.json and manifest.json. 'launched' = runs that rented at least one "
                "machine. D of the probes: gpu_probe.py times the step at D=52 on a 1,024-group table "
                "(probe.json check3 table entries 4,202,475). spent = manifest fleet.spent_usd "
                "(accounted: machine time + assumed tail).",
        "columns": ["workstream", "what", "runs", "launched", "machines_rented", "D", "providers",
                    "budget_usd_each", "spent_usd", "commits"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- p2_runs (appendix A rows)
    pr = {r_["run_id"]: r_ for r_ in read_csv(PERF + "/run_summary.csv")}
    runs_rows = []
    goals = {"A": "probe one card: rates per kernel, GPU = CPU checks",
             "B": "validate vendor code live (goal: 64 groups at D=40)",
             "C1": "probe the shoup product; validate mul_impl=auto",
             "C2": "probe key-check schedules", "D": "solve all 1,024 groups"}
    for (rid, wt, lab, ws) in P2_RUNS:
        p = params[lab]
        start, end = iso(p["started"]), iso(p["ended"])
        wall = (ts(p["ended"]) - ts(p["started"])) / 60 if p["started"] and p["ended"] else None
        cards = ", ".join(f"{k.replace('NVIDIA GeForce ', '')} x{v}" for k, v in sorted(p["cards"].items())) \
            if p["cards"] else "/".join(a.replace("_", " ").replace("RTX", "RTX ").replace("  ", " ")
                                        for a in (p["accelerators"] or []))
        provs = "+".join(sorted(p["by_prov"])) if p["by_prov"] else "+".join(p["providers"])
        outcome = p["status"]
        reason = p["end_reason"].split(";")[0][:80].replace(
            "cancelled by user", "cancelled by the operating agent (the owner was away)")
        notes = []
        if p["rented"] == 0:
            notes.append("nothing rented")
        if p["preempted"]:
            notes.append(f"{p['preempted']} preempted")
        if p["interruptible"]:
            notes.append(f"{p['interruptible']} bid rentals")
        notes.append(reason)
        if ws == "D":
            rs = pr[rid]
            notes.append(f"goal clock {float(rs['goal_clock_min']):.1f} min")
        runs_rows.append([
            rid, lab, 2, start, end, p["D"] if p["D"] else (52 if ws in ("A", "C1", "C2") and "gpu_probe" in p["command"] else None),
            ("probe" if "gpu_probe" in p["command"] else
             ({"optimize": "optimise"}.get(p["mode"], p["mode"]) + (" fleet, rotate" if p["D"] else ""))),
            cards, provs, p["peak"], goals[ws], outcome, r(wall, 5), r(p["spent"] or 0.0, 6),
            "; ".join(notes),
        ])
    runs_rows.sort(key=lambda x: x[3] or "")
    runs_json = {"p2_runs": {
        "note": "Every phase-2 run (54): start/end/status/spend from manifest.json (started_at, "
                "ended_at, status, end_reason, fleet.spent_usd = accounted $ incl. the assumed billing "
                "tail); D and mode from fleet_spec.json (probes time the step at D=52); cards, providers "
                "and machines_peak (most machines rented at once) from fleet_state.json. wall_min = "
                "manifest start to end (loop clock). Run list: research/20-live-tasks/spend.md, Phase 2.",
        "columns": ["run", "label", "phase", "start_utc", "end_utc", "D", "mode", "cards", "providers",
                    "machines_peak", "goal", "outcome", "wall_min", "spend_usd", "notes"],
        "rows": runs_rows,
    }}

    # ---------------------------------------------------------------- kernel rates per card
    kr = read_csv(PERF + "/kernel_rates_by_card.csv")

    def krow(card, impl, sched):
        for x in kr:
            if x["card"] == card and x["impl"] == impl and x["schedule"] == sched:
                return x
        return None
    steps = [(1, "mont32", "plain", "mont32"), (2, "eo", "plain", "eo"), (3, "shoup", "plain", "shoup"),
             (4, "shoup", None, "shoup + lookup schedule")]
    lookup_of = {"RTX 3090": "pipe_csb_fence", "RTX 4090": "pipe_fence", "RTX 5080": "pipe"}
    rows = []
    for card in ["RTX 3090", "RTX 4080", "RTX 4090", "RTX 5080", "RTX 5090"]:
        for (i, impl, sched, name) in steps:
            s = sched or lookup_of.get(card)
            if s is None:
                continue
            x = krow(card, impl, s)
            if x is None:
                continue
            med, lo, hi = (fnum(x[k]) * 1e9 for k in ("rate_G_median_over_boxes", "rate_G_min", "rate_G_max"))
            lab = name if sched else f"shoup + {s}"
            rows.append([card, i, lab, r(l2(med), 6), r(l2(lo), 6), r(l2(hi), 6),
                         r(med / 1e9, 5), int(x["n_boxes"]), x["vendors"]])
    datasets["p2_kernel_rates"] = {
        "note": "Probe rate of the full step per card and kernel version (1 mont32, 2 eo, 3 shoup, "
                "4 shoup with the lookup schedule mul_impl/lookup=auto picks: 3090 pipe_csb_fence, 4090 "
                "pipe_fence, 5080 pipe; not probed on the 4080 and 5090). Median over boxes, min-max over "
                "boxes; log2 of tries/s. Source: facts/perf/data/kernel_rates_by_card.csv (from every "
                "probe.json, perf/scripts/kernel_probes.py).",
        "columns": ["card", "version", "kernel", "log2_rate", "log2_lo", "log2_hi", "rate_G", "n_boxes",
                    "vendors"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- kernel gains: probe vs live
    kg = read_csv(PERF + "/kernel_gains.csv")

    def kgrow(comp, card):
        return row_of(PERF + "/kernel_gains.csv", comparison=comp, card=card)
    rows = []
    for comp, lab in [("eo vs mont32", "eo vs mont32"), ("shoup vs eo", "shoup vs eo")]:
        for card in ["RTX 3090", "RTX 4080", "RTX 4090", "RTX 5080", "RTX 5090"]:
            x = kgrow(comp, card)
            rows.append([f"{card}: {lab}", r(fnum(x["ratio_median"]), 5), r(fnum(x["ratio_min"]), 5),
                         r(fnum(x["ratio_max"]), 5), "probe, paired on one box", int(x["n_boxes"]),
                         int(x["n_probes"])])
    for comp, card, lab in [
        ("shoup+pipe_csb_fence vs eo+plain (3090 old->new auto)", "RTX 3090", "RTX 3090: new auto vs eo"),
        ("shoup+pipe_fence vs shoup+plain (4090 old->new auto)", "RTX 4090", "RTX 4090: new auto vs shoup"),
        ("shoup+pipe vs shoup+plain (5080 old->new auto)", "RTX 5080", "RTX 5080: new auto vs shoup"),
    ]:
        x = kgrow(comp, card)
        rows.append([lab, r(fnum(x["ratio_median"]), 5), r(fnum(x["ratio_min"]), 5),
                     r(fnum(x["ratio_max"]), 5), "probe, paired on one box", int(x["n_boxes"]),
                     int(x["n_probes"])])
    lr = read_csv(PERF + "/live_rate_changes.csv")
    for (fr, to, prov, card, lab) in [
        ("P1-D56", "D2", "salad", "RTX 5080", "RTX 5080 Salad: shoup vs eo (P1 to D2)"),
        ("P1-D56", "D2", "vast", "RTX 5080", "RTX 5080 Vast: shoup vs eo (P1 to D2)"),
        ("D2", "D4", "salad", "RTX 5080", "RTX 5080 Salad: same kernel (D2 to D4)"),
        ("D4", "D5", "salad", "RTX 5080", "RTX 5080 Salad: pipe vs plain (D4 to D5)"),
        ("D4", "D5", "salad", "RTX 3090", "RTX 3090 Salad: new auto vs eo (D4 to D5)"),
    ]:
        x = [y for y in lr if y["from_run"] == fr and y["to_run"] == to and y["provider"] == prov
             and y["card"] == card][0]
        rows.append([lab, r(fnum(x["ratio"]), 5), r(fnum(x["ratio_lo95"]), 5), r(fnum(x["ratio_hi95"]), 5),
                     "live, in-task between runs", int(x["n_to"]), int(x["n_from"])])
    datasets["p2_kernel_gains"] = {
        "note": "Kernel gains as ratios. Probe rows: paired ratio on the same box, median over boxes, "
                "lo/hi = min and max over boxes (n = boxes, second n = probes); "
                "facts/perf/data/kernel_gains.csv. Live rows: ratio of in-task medians over machines "
                "between two runs, bootstrap 95% interval over machines (n = machines in the later "
                "run, second n = in the earlier run); facts/perf/data/live_rate_changes.csv. "
                "Live ratios also carry any change of host population.",
        "columns": ["label", "ratio", "lo", "hi", "kind", "n", "n2"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- P2-F2 view: live vs benchmark
    # The five live rows of p2_kernel_gains, each beside the benchmark (paired probe) ratio of the
    # same kernel change; the same-kernel control has no benchmark. One group per change, because
    # an interval_dots row holds one mark: rows "in real runs" and "short benchmark on one box".
    kg_by = {x[0]: x for x in rows}
    LIVE_VIEW = [  # (display change, live row of p2_kernel_gains, benchmark row or None)
        ("RTX 3090, Salad: kernel 2 → 4 (D4 → D5)", "RTX 3090 Salad: new auto vs eo (D4 to D5)",
         "RTX 3090: new auto vs eo"),
        ("RTX 5080, Salad: kernel 2 → 3 (phase 1 → D2)", "RTX 5080 Salad: shoup vs eo (P1 to D2)",
         "RTX 5080: shoup vs eo"),
        ("RTX 5080, Vast: kernel 2 → 3 (phase 1 → D2)", "RTX 5080 Vast: shoup vs eo (P1 to D2)",
         "RTX 5080: shoup vs eo"),
        ("RTX 5080, Salad: kernel 3 → 4 (D4 → D5)", "RTX 5080 Salad: pipe vs plain (D4 to D5)",
         "RTX 5080: new auto vs shoup"),
        ("RTX 5080, Salad: same kernel, D2 → D4 (control)", "RTX 5080 Salad: same kernel (D2 to D4)",
         None),
    ]
    lv_rows = []
    for change, live, bench in LIVE_VIEW:
        x = kg_by[live]
        lv_rows.append([change, "in real runs", x[1], x[2], x[3], x[6], x[5], None, x[0]])
        if bench:
            b = kg_by[bench]
            lv_rows.append([change, "short benchmark on one box", b[1], None, None, None, None, b[5],
                            b[0]])
    datasets["p2_kernel_live"] = {
        "note": "Figure view of p2_kernel_gains: the five live (in-task) ratios between runs, speed after "
                "a kernel change over speed before it on the same card and provider, with the bootstrap "
                "95% interval over machines, each beside the paired one-box probe ratio of the same "
                "change (no interval drawn: one to two boxes; the probe rows of p2_kernel_gains keep "
                "their ranges). machines_from / machines_to: machines with a rate in the earlier and "
                "later run (live rows); boxes: boxes probed (benchmark rows). Kernel 1 mont32, 2 eo, 3 shoup, "
                "4 shoup + lookup schedule (pipe on the 5080, pipe_csb_fence on the 3090).",
        "columns": ["change", "series", "ratio", "lo", "hi", "machines_from", "machines_to", "boxes",
                    "source_row"],
        "rows": lv_rows,
    }

    # ---------------------------------------------------------------- probe price per card/vendor
    kp = read_csv(PERF + "/kernel_probe_rates.csv")
    hw = [x for x in kp if x["worktree"] == "hw-probe" and x["impl"] == "eo" and x["variant"] == "full"
          and x["schedule"] == "plain"]
    seen = set()
    rows = []
    for x in hw:
        key = (x["card"], x["vendor"], x["host_id"])
        if key in seen:  # the 5070 Ti was probed twice on one Vast host: one sample
            continue
        seen.add(key)
        rate = fnum(x["rate_G_median"]) * 1e9
        dph = fnum(x["dph_usd_per_h"])
        usd40 = dph / 3600 / rate * 2 ** 40
        rows.append([f"{x['card']} {x['vendor'].capitalize()}", r(usd40, 5), x["vendor"].capitalize(),
                     x["card"], r(dph, 5), r(rate / 1e9, 5), r(l2(rate), 6), x["probe_run"]])
    rows.sort(key=lambda z: z[1])
    datasets["p2_probe_price"] = {
        "note": "Hardware probes (workstream A): machine $ per 2^40 tries on the eo kernel = billed $/h "
                "(fleet_state billed_dph; Salad = batch list price, assumed to be what Salad bills) / "
                "probe rate (full step, D=52, median of repeats) x 2^40 / 3600. Machine time only: no "
                "boot, idle or billing tail. Probe rates run 11-31% above sustained in-task rates "
                "(check-summary A2), so these overstate tries per $. One row per card, vendor and host. "
                "Source: facts/perf/data/kernel_probe_rates.csv (worktree hw-probe).",
        "columns": ["label", "usd_per_2p40", "vendor", "card", "usd_per_h", "rate_G", "log2_rate",
                    "probe_run"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- in-task / rented / tail price
    cv = read_csv(PERF + "/card_value.csv")
    bases = [("usd_per_1e12_in_task", "in-task"), ("usd_per_1e12_machine_tail0", "all rented time"),
             ("usd_per_1e12_machine_tail1", "rented + 1 x assumed tail"),
             ("usd_per_1e12_machine_tail2", "rented + 2 x assumed tail")]
    order = [("D5", "salad", "RTX 3090"), ("D5", "salad", "RTX 5080"), ("D4", "salad", "RTX 5090"),
             ("D4", "salad", "RTX 5080"), ("D2", "salad", "RTX 5080"), ("D4", "salad", "RTX 3090"),
             ("D2", "vast", "RTX 5080")]
    rows = []
    for (run, prov, card) in order:
        x = [y for y in cv if y["run"] == run and y["provider"] == prov and y["card"] == card][0]
        lab = f"{card.replace('RTX ', '')} {prov.capitalize()}, {x['kernel']} ({run})"
        for col, bname in bases:
            v, lo, hi = fnum(x[col]), fnum(x[col + "_lo95"]) if col + "_lo95" in x else None, \
                fnum(x[col + "_hi95"]) if col + "_hi95" in x else None
            rows.append([lab, bname, r(v * TO40, 5), r(lo * TO40, 5) if lo else None,
                         r(hi * TO40, 5) if hi else None, int(x["machines_rented"]),
                         int(x["machines_with_rate"]), r(fnum(x["dph_median"]), 5)])
    datasets["p2_card_price"] = {
        "note": "$ per 2^40 tries by card, vendor and kernel in the D=56 runs of phase 2, on four bases: "
                "in-task ($/h over the in-task rate: the cost of a machine while it searches); all rented "
                "time (machine $ over tries searched, incl. boot, idle, dead launches and the cut-off at "
                "the goal); plus 1 or 2 x the assumed billing tail (Salad 1,860 s, Vast 600 s). "
                "Converted from facts/perf/data/card_value.csv ($ per 1e12) by x 2^40/1e12 = 1.0995. "
                "Brackets: bootstrap 95% over machines. Salad $/h = batch list price, assumed billed.",
        "columns": ["label", "basis", "usd_per_2p40", "lo", "hi", "machines_rented", "machines_with_rate",
                    "usd_per_h_median"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- P2-F4 view: two bases
    # p2_card_price on two bases, in plain words, configurations in ascending cost while searching;
    # the tail basis carries no interval (its marks are drawn without whiskers).
    CP_NAMES = {
        "3090 Salad, shoup+pipe_csb_fence (D5)": "RTX 3090, Salad, kernel 4 (D5)",
        "5090 Salad, shoup+plain (D4)": "RTX 5090, Salad, kernel 3 (D4)",
        "5080 Salad, shoup+pipe (D5)": "RTX 5080, Salad, kernel 4 (D5)",
        "5080 Salad, shoup+plain (D4)": "RTX 5080, Salad, kernel 3 (D4)",
        "5080 Salad, shoup+plain (D2)": "RTX 5080, Salad, kernel 3 (D2)",
        "3090 Salad, eo+plain (D4)": "RTX 3090, Salad, kernel 2 (D4)",
        "5080 Vast, shoup+plain (D2)": "RTX 5080, Vast, kernel 3 (D2)",
    }
    CP_BASES = {"in-task": "while searching", "rented + 1 x assumed tail": "machine time + one assumed tail"}
    intask = {x[0]: x[2] for x in rows if x[1] == "in-task"}
    cp_order = sorted(intask, key=lambda k: intask[k])
    if [CP_NAMES[k] for k in cp_order] != list(CP_NAMES.values()):
        raise SystemExit("P2-F4 row order is not ascending cost while searching")
    cp_rows = []
    for lab in cp_order:
        for x in rows:
            if x[0] == lab and x[1] in CP_BASES:
                tail = x[1] != "in-task"
                cp_rows.append([CP_NAMES[lab], CP_BASES[x[1]], x[2], None if tail else x[3],
                                None if tail else x[4], x[5], x[6], lab])
    datasets["p2_card_price_two_bases"] = {
        "note": "Figure view of p2_card_price on two bases: while searching (in-task: $/h over the "
                "in-task rate, bootstrap 95% over machines) and machine time + one assumed tail "
                "(all rented time plus one assumed billing tail per machine: Salad 1,860 s, Vast 600 s; "
                "its interval is left out of the figure and kept in p2_card_price). Configurations in "
                "ascending cost while searching; kernel 2 eo, 3 shoup, 4 shoup + lookup schedule.",
        "columns": ["config", "basis", "usd_per_2p40", "lo", "hi", "machines_rented",
                    "machines_with_rate", "source_label"],
        "rows": cp_rows,
    }

    # ---------------------------------------------------------------- per-machine in-task rates
    cm = read_csv(PERF + "/card_rates_per_machine.csv")
    rows = []
    for x in cm:
        if x["run"] not in ("D2", "D4", "D5"):
            continue
        rate = fnum(x["rate_in_task_median_G"])
        if not rate:
            continue
        cat = f"{x['run']} {x['card'].replace('RTX ', '')} {x['provider'].capitalize()} {x['kernel']}"
        rows.append([cat, r(l2(rate * 1e9), 6), x["provider"].capitalize(), x["run"], x["card"],
                     x["kernel"], x["machine"], int(x["n_tasks"]), r(rate, 5)])
    rows.sort(key=lambda z: (z[3], z[4], z[2], z[6]))
    datasets["p2_machine_rates"] = {
        "note": "In-task rate of every machine with a verified task in D2, D4 and D5 (median of its "
                "tasks), log2 tries/s. Source: facts/perf/data/card_rates_per_machine.csv.",
        "columns": ["category", "log2_rate", "provider", "run", "card", "kernel", "machine", "n_tasks",
                    "rate_G"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- boot times
    mc = read_csv(PERF + "/machines.csv")
    rows = []
    for x in mc:
        if x["run"] not in ("D1", "D2", "D3", "D4", "D5") or not x["ready_utc"]:
            continue
        rows.append([f"{x['run']} {x['provider'].capitalize()}", r(fnum(x["boot_s"]), 5),
                     x["provider"].capitalize(), x["run"], x["card"], x["machine"],
                     x["interruptible"] == "True"])
    rows.sort(key=lambda z: (z[3], z[2], z[5]))
    datasets["p2_boot"] = {
        "note": "Boot time (rent to the loop seeing the worker ready) of every machine that became ready "
                "in D1-D5, seconds. Machines never ready are left out (D1 5, D2 4, D3 8, D4 1, D5 1; "
                "build/scripts/never_ready_cost.out). Source: facts/perf/data/machines.csv (from "
                "fleet_state.json rented_at/ready_at).",
        "columns": ["category", "boot_s", "provider", "run", "card", "machine", "interruptible"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- solved groups vs expected
    fpm = read_csv(PERF + "/fleet_per_minute.csv")
    rows = []
    obs_check = {}
    for lab in ["D2", "D4", "D5"]:
        p = params[lab]
        logp = run_dir(D_WT[lab], D_RUNS[lab]) + "/live/log.jsonl"
        t0, acc = solutions_from_log(logp)
        goal_s = acc[-1] - t0
        obs_check[lab] = (len(acc), goal_s)
        mins = [x for x in fpm if x["run"] == lab]
        cum = [(0.0, 0.0)] + [((int(x["minute"]) + 1) * 60.0, float(x["cum_tries_searched"])) for x in mins]

        def W_at(t):
            for (a, wa), (b, wb) in zip(cum, cum[1:]):
                if a <= t <= b:
                    return wa + (wb - wa) * (t - a) / (b - a)
            return cum[-1][1]
        pts = [i * 60.0 for i in range(0, int(goal_s // 60) + 1)] + [goal_s]
        for t in pts:
            W = W_at(t)
            mean, var = solved_law(W, p["D"])
            sd = math.sqrt(var)
            obs = sum(1 for a in acc if a - t0 <= t + 1e-9)
            rows.append([lab, r(t / 60, 6), obs, r(mean, 6), r(max(0.0, mean - 1.96 * sd), 6),
                         r(min(1024.0, mean + 1.96 * sd), 6), r(W, 6)])
    datasets["p2_solved_t"] = {
        "note": "Groups solved against minutes since live version 0 (the goal clock) for the D=56 runs "
                "D2, D4, D5. Observed: referee acceptances read from each run's live/log.jsonl (call "
                "lines, verdict accepted). Expected: E S(W) = sum_g (1 - exp(-W m_g / 2^56)) at the "
                "fleet's cumulative tries searched W(t) (facts/perf/data/fleet_per_minute.csv, minute "
                "bins, linear in between; 17-27% of these tries are estimated for attempts without a "
                "result, uncalibrated), with the drawn group sizes m_g (key_seed 1). Band: E S +- 1.96 "
                "sqrt(Var S), Var S = sum p_g (1 - p_g), clipped to [0, 1,024]: the spread of the count "
                "given the tries, not of the tries. Last row of each run = the 1,024th acceptance.",
        "columns": ["run", "minute", "observed", "expected", "band_lo", "band_hi", "tries_searched"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- fleet rate per minute
    rows = []
    for lab in ["D2", "D4", "D5"]:
        goal_s = fnum(perf_runs[lab]["goal_clock_s"])
        for x in fpm:
            if x["run"] != lab or x["after_goal"] == "True":
                continue
            if (int(x["minute"]) + 1) * 60 > goal_s:  # the minute the goal fell in is partial
                continue
            g = float(x["agg_rate_G_tries_per_s"])
            if g <= 0:
                continue
            rows.append([lab, int(x["minute"]), r(l2(g * 1e9), 6), r(g, 5),
                         r(float(x["machines_searching"]), 4)])
    datasets["p2_fleet_rate"] = {
        "note": "Fleet try rate per minute of the goal clock (tries searched in the minute / 60 s), "
                "log2 tries/s, D2/D4/D5, whole minutes before the goal with a non-zero rate (the partial "
                "minute the goal fell in is left out). Searched tries "
                "include the estimate for attempts without a result. Source: "
                "facts/perf/data/fleet_per_minute.csv.",
        "columns": ["run", "minute", "log2_rate", "rate_G", "machines_searching"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- run time vs simulated
    lq = {x["run"]: x for x in read_csv(STATS + "/luck_runtime_quantiles.csv")}
    rows = []
    for lab in ["D2", "D4", "D5"]:
        x = lq[lab]
        rows.append([lab, "simulated for the fleet as run (mean, 5–95%)", r(fnum(x["expected_min"]), 5),
                     r(fnum(x["q05_min"]), 5), r(fnum(x["q95_min"]), 5)])
        o = fnum(x["observed_min"])
        rows.append([lab, "observed (goal clock)", o, o, o])
    datasets["p2_time_expected"] = {
        "note": "Goal-clock run time (version 0 to the 1,024th acceptance) against the time simulated "
                "for each run's own reconstructed fleet (ramp included, calibrated per run, 50,000 "
                "draws). No completion time was projected before any of D1-D5. Source: "
                "facts/stats/data/luck_runtime_quantiles.csv (stats/scripts/luck.py).",
        "columns": ["run", "kind", "minutes", "lo", "hi"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- costs
    ms = read_csv(BUILD + "/money_split.out")
    tsplit = {x["run_id"]: x for x in read_csv(BUILD + "/tail_split.out")}
    rows = []
    ws_names = [("A hardware probes", "A probes"), ("B vendor validation runs", "B vendor checks"),
                ("C kernel probes: shoup round (incl. 1 tiny live)", "C shoup round"),
                ("C kernel probes: lookup round", "C lookup round")]
    for full, lab in ws_names:
        x = [y for y in ms if y["phase"] == "2" and y["workstream"] == full][0]
        rows.append([lab, "machine time", r(fnum(x["machine_usd"]), 6)])
        rows.append([lab, "Salad tail (assumed)", r(fnum(x["tail_salad_usd"]), 6)])
        rows.append([lab, "Vast and RunPod tails (assumed)",
                     r(fnum(x["tail_vast_usd"]) + fnum(x["tail_runpod_usd"]), 6)])
    for lab in ["D1", "D2", "D3", "D4", "D5"]:
        x = tsplit[D_RUNS[lab]]
        rows.append([lab, "machine time", r(fnum(x["machine_usd"]), 6)])
        rows.append([lab, "Salad tail (assumed)", r(fnum(x["tail_salad"]), 6)])
        rows.append([lab, "Vast and RunPod tails (assumed)", r(fnum(x["tail_vast"]) + fnum(x["tail_runpod"]), 6)])
    datasets["p2_costs"] = {
        "note": "Accounted $ of phase 2 by workstream and run, split into machine time (billed $/h x "
                "rental time; Salad price assumed = batch list) and the assumed billing tails (Salad "
                "1,860 s, Vast 600 s, RunPod 300 s per machine). Source: "
                "facts/build/scripts/money_split.out and tail_split.out (re-derived from every "
                "fleet_state.json; equal to the manifests' spent_usd).",
        "columns": ["label", "component", "usd"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- lost hits (table)
    lhs = {x["run"]: x for x in read_csv(STATS + "/lost_hits_summary.csv")}
    lsim = read_csv(STATS + "/lost_hits_delay_sim.csv")
    bl = read_csv(BUILD + "/lost_hits.out")
    rows = []
    for lab, rid in [("P1", "20261221-175959-dcc264"), ("D2", D_RUNS["D2"]), ("D4", D_RUNS["D4"]),
                     ("D5", D_RUNS["D5"])]:
        x = lhs[lab]
        lo = [y for y in lsim if y["run"] == lab and y["window"] == "low"][0]
        hi = [y for y in lsim if y["run"] == lab and y["window"] == "high"][0]
        b30 = [y for y in bl if y["run_id"] == rid and y["margin_s"] == "30"][0]
        rows.append([lab, int(x["lost_on_open_groups"]), int(b30["lost_hits"]), int(x["reruns_with_losses"]),
                     int(x["max_lost_in_one_task"]), int(x["last_group"]), 0.0,
                     r(fnum(lo["expected_delay_mean_s"]), 4), r(fnum(hi["expected_delay_mean_s"]), 4),
                     r(fnum(lo["delay_pct_of_run_time"]), 3), r(fnum(hi["delay_pct_of_run_time"]), 3)])
    datasets["p2_lost_hits"] = {
        "note": "Hits lost to the re-run seq-reuse bug in the four D=56 rotate runs (P1 is phase 1). "
                "lost_exact = twin-line count (stats: each verified task's local live_out line against "
                "the delivered message of the same seq; a twin naming another group is a lost hit); "
                "lost_coarse = build analyst's count (local hits vs final solve times, 30 s margin). Both "
                "see verified tasks only: lower bounds. realised_cost_s = run time the hits would have "
                "saved if delivered (none was on the run's last group). Expected cost: simulation with "
                "the dropped windows' tries removed, low and high end of the unknown window. Sources: "
                "facts/stats/data/lost_hits_summary.csv, lost_hits_delay_sim.csv, "
                "facts/build/scripts/lost_hits.out.",
        "columns": ["run", "lost_exact", "lost_coarse", "reruns_with_losses", "max_in_one_task",
                    "last_group", "realised_cost_s", "expected_cost_low_s", "expected_cost_high_s",
                    "expected_cost_low_pct", "expected_cost_high_pct"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- D=64 options (table)
    de = read_csv(PERF + "/d64_estimate.csv")
    dm = read_csv(PERF + "/d64_mix.csv")
    rows = []
    for opt in ["Salad RTX 3090, shoup+pipe_csb_fence (D5)", "Salad RTX 5080, shoup+pipe (D5)",
                "Salad RTX 5090, shoup+plain (D4)", "Vast RTX 5080, shoup+plain (D2)"]:
        t = {x["tail_multiplier"]: x for x in de if x["option"] == opt}
        rows.append([opt, r(fnum(t["0"]["usd_per_1e12_in_task"]) * TO40, 5),
                     r(fnum(t["0"]["usd_per_1e12"]) * TO40, 5), r(fnum(t["1"]["usd_per_1e12"]) * TO40, 5),
                     r(fnum(t["2"]["usd_per_1e12"]) * TO40, 5), r(fnum(t["1"]["usd_at_EW"]), 6),
                     r(fnum(t["1"]["usd_at_EW_lo95"]), 6), r(fnum(t["1"]["usd_at_EW_hi95"]), 6),
                     r(fnum(t["1"]["usd_at_W_p99"]), 6), 48, r(fnum(t["1"]["days_48_slots_at_EW"]), 4),
                     r(fnum(t["1"]["days_48_slots_p05"]), 4), r(fnum(t["1"]["days_48_slots_p95"]), 4)])
    t = {x["tail_multiplier"]: x for x in dm}
    rows.append(["Salad mix 50 x 3090 + 200 x 5080 (needs a quota raise)", None,
                 r(fnum(t["0"]["usd_per_1e12"]) * TO40, 5), r(fnum(t["1"]["usd_per_1e12"]) * TO40, 5),
                 r(fnum(t["2"]["usd_per_1e12"]) * TO40, 5), r(fnum(t["1"]["usd_at_EW"]), 6), None, None,
                 r(fnum(t["1"]["usd_at_W_p99"]), 6), 250, r(fnum(t["1"]["days_at_EW"]), 4),
                 r(fnum(t["1"]["days_p05"]), 4), r(fnum(t["1"]["days_p95"]), 4)])
    datasets["p2_d64"] = {
        "note": "D=64 options from phase-2 measurements (audited estimate, perf/scripts/d64.py): $ per "
                "2^40 tries in-task and with all rented time at 0, 1, 2 x the assumed tail (converted from "
                "$ per 1e12 by x 1.0995); machine $ at E[W] = 3.663e16 tries with tail x1 [95% interval "
                "over rate and churn]; at the 99th percentile of tries (1.585 E[W]); days on the slots at "
                "E[W] (5th-95th percentile of tries). Renewal model with exponential machine lives "
                "measured in D4/D5 (D2 for Vast). Sources: facts/perf/data/d64_estimate.csv, "
                "d64_mix.csv.",
        "columns": ["option", "usd_per_2p40_in_task", "usd_per_2p40_tail0", "usd_per_2p40_tail1",
                    "usd_per_2p40_tail2", "usd_at_EW_tail1", "lo95", "hi95", "usd_at_p99_tail1", "slots",
                    "days_at_EW", "days_p05", "days_p95"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- expected vs observed per run
    lsd = {x["run"]: x for x in read_csv(PERF + "/luck_d56.csv") if x["basis"] == "tries_searched_mid"}
    cvd = {(x["run"], x["provider"], x["card"]): x for x in cv}
    rows = []
    for lab in ["D1", "D2", "D3", "D4", "D5"]:
        rs = perf_runs[lab]
        p = params[lab]
        lqx = lq.get(lab)
        rows.append([
            lab, p["D"], r(fnum(rs["tries_over_EW"]), 4), r(fnum(rs["pow_cdf_at_W"]), 4),
            r(fnum(lqx["tries_used_over_mean_need"]), 4) if lqx else None,
            r(fnum(lqx["observed_percentile"]), 4) if lqx else None,
            r(fnum(rs["goal_clock_min"]), 5), r(fnum(rs["loop_clock_min"]), 5),
            r(fnum(lqx["expected_min"]), 5) if lqx else None, r(fnum(lqx["q05_min"]), 5) if lqx else None,
            r(fnum(lqx["q95_min"]), 5) if lqx else None,
            r(fnum(rs["tries_estimated_share"]), 4), p["budget"], r(fnum(rs["accounted_usd"]), 6),
            r(fnum(rs["machine_usd"]), 6),
        ])
    datasets["p2_expected_observed"] = {
        "note": "D1-D5 expected against observed. tries/E[W]: tries searched (mid estimate) over the "
                "model mean E[W] = 1.9858e-3 x 2^D, with the model's CDF at that value (perf; D1 and D3 "
                "estimated from borrowed rates: no task finished). effective/mean need: stats' calibrated "
                "effective tries over the mean need and its percentile. Goal clock = version 0 to the "
                "1,024th acceptance; loop clock = manifest start to end. Simulated = expected run time for "
                "the fleet as run, 5-95%. Sources: facts/perf/data/run_summary.csv, luck_d56.csv, "
                "facts/stats/data/luck_runtime_quantiles.csv; budgets from fleet_spec.json.",
        "columns": ["run", "D", "tries_over_EW", "model_cdf", "effective_over_mean_need",
                    "percentile", "goal_clock_min", "loop_clock_min", "simulated_min", "sim_q05",
                    "sim_q95", "estimated_share", "budget_usd", "accounted_usd", "machine_usd"],
        "rows": rows,
    }

    # ---------------------------------------------------------------- facts
    # built before the figures: every number a figure draws as text is read from a fact
    build_facts(params, perf_runs, lq, obs_check, datasets)
    for fid in list(FACTS):
        f_ = FACTS[fid]
        if f_["unit"] == "fraction" and isinstance(f_["value"], (int, float)) and fid + "_pct" not in FACTS:
            fact(fid + "_pct", f_["value"] * 100, "%", f_["basis"], f_["source"] + " (x 100)")

    def fv(fid):
        return FACTS[fid]["value"]

    # fix round 2c (R6): P2-F4's lead annotations must be the lead between the dots it draws
    for b, fid_b in (("intask", "d5_intask"), ("tail1", "d5_tail1")):
        a3090, a5080 = fv(f"p2.cp.d5_3090_salad.{b}"), fv(f"p2.cp.d5_5080_salad.{b}")
        fact(f"p2.lead3090.{fid_b}", 100 * (1 - a3090 / a5080), "%", "derived",
             f"1 - p2.cp.d5_3090_salad.{b} / p2.cp.d5_5080_salad.{b} (D5 as run, card_value.csv)")

    def f3(fid):
        return f"{fv(fid):.3f}"

    def f2(fid):
        return f"{fv(fid):.2f}"

    def pct(fid):
        return f"{fv(fid):g}%"

    # ---------------------------------------------------------------- figures
    # review/figures-plan.md sections 5.5 and 5.6; P2-F1, F3, F5-F10 were cut (their numbers are in
    # P2-T4, P2-T7, P2-T9, P2-T10, P2-T15 and the new P2-T17).
    g3090 = LIVE_VIEW[0][0]
    gctl = LIVE_VIEW[4][0]
    for (change, _, _), key, ratio_fid in zip(LIVE_VIEW, (
            "salad3090_new", "salad5080_shoup", "vast5080_shoup", "salad5080_pipe", "salad5080_same"), (
            "p2.kg.auto_3090_ratio", "p2.kg.shoup_eo_5080_ratio", "p2.kg.shoup_eo_5080_ratio",
            "p2.kg.pipe_5080_ratio", None)):
        lr = [x for x in lv_rows if x[0] == change and x[1] == "in real runs"][0]
        br = [x for x in lv_rows if x[0] == change and x[1] != "in real runs"]
        if abs(lr[2] - fv(f"p2.live.{key}")) > 5e-4 or (ratio_fid and abs(br[0][2] - fv(ratio_fid)) > 5e-4):
            raise SystemExit(f"p2_kernel_live does not match the facts for {key}")
    cp3090 = "RTX 3090, Salad, kernel 4 (D5)"
    figures = [
        {"id": "P2-F2", "type": "interval_dots", "dataset": "p2_kernel_live",
         "title": "Speed gained by each kernel change, live and benchmarked",
         "headline": f"In real runs kernel 4 made the Salad RTX 3090 {f2('p2.live.salad3090_new')} times faster",
         "reads": "Each group is one card's speed while searching after a kernel change ÷ before it, from one "
                  "D=56 run to the next (phase 1, then phase 2's D2, D4 and D5), in real runs with a 95% "
                  "range and as the short one-box benchmark predicted it.",
         "why": "Conclusion 6: the 3090's cheap tries rest on this real gain, larger than the benchmark "
                "predicted and possibly helped by a change of hosts, while the Salad RTX 5080 control did not "
                "move.",
         "caption": f"Kernel 1 = mont32, 2 = eo, 3 = shoup, 4 = shoup + lookup (pipe, pipe_csb_fence); the "
                    f"Salad RTX 3090 had {fv('p2.live.salad3090_new_n_from')} machines with a rate in D4 and "
                    f"{fv('p2.live.salad3090_new_n_to')} in D5.",
         "source": "Data: phase-1 and phase-2 D=56 runs, each card's median rate over its machines while "
                   "searching (bootstrap 95% over machines); kernel probes, paired on one box",
         "x": {"col": "ratio", "label": "Speed after ÷ speed before, same card and provider",
               "scale": "linear", "min": 0.9, "max": 1.8},
         "y": {"label": "Card, provider and kernel change"},
         "roles": {"label": "series", "value": "ratio", "lo": "lo", "hi": "hi", "series": "series",
                   "group": "change"},
         "colors": {"in real runs": 4, "short benchmark on one box": 6},
         "highlight": {"groups": [g3090], "label": "the RTX 3090's change", "others": "other changes"},
         "reference": [{"kind": "value", "value": 1, "label": "no change"}],
         "callouts": [
             {"label": "in real runs", "group": g3090,
              "text": f"{f2('p2.live.salad3090_new')} ({f2('p2.live.salad3090_new_lo')}–"
                      f"{f2('p2.live.salad3090_new_hi')}); benchmark predicted {f2('p2.kg.auto_3090_ratio')}"},
             {"label": "in real runs", "group": gctl,
              "text": f"control: {f2('p2.live.salad5080_same')} ({f2('p2.live.salad5080_same_lo')}–"
                      f"{f2('p2.live.salad5080_same_hi')})"},
         ],
         "table_columns": ["machines_from", "machines_to", "boxes"],
         "column_labels": {"change": "Card, provider, kernel change", "series": "Measured",
                           "ratio": "Speed after ÷ before", "lo": "95% low", "hi": "95% high",
                           "machines_from": "Machines before", "machines_to": "Machines after",
                           "boxes": "Boxes (benchmark)"},
         "filter": []},
        {"id": "P2-F4", "type": "interval_dots", "dataset": "p2_card_price_two_bases",
         "title": "Cost per try by card, provider and kernel, phase 2",
         "headline": f"At 2^22 keys the Salad RTX 3090 gave the cheapest tries: ${f3('p2.cp.d5_3090_salad.intask')} "
                     f"per 2^40",
         "reads": "Each group is one card, provider and kernel in one phase-2 D=56 run (D2, D4 or D5): its "
                  "first row is the cost per 2^40 tries while searching, with its 95% range, and its second "
                  "is the cost on machine time + one assumed billing tail per machine.",
         "why": "Conclusion 6: the 3090's lead held in D5, but a model of multi-day runs shrinks it and "
                "Salad's quota counts machines, so the D=64 solve fills it with RTX 5080s, which do more per "
                "slot.",
         "caption": f"Bootstrap 95% over machines; tail = {fv('p2.salad_tail_s'):,} s per Salad and "
                    f"{fv('p2.vast_tail_s'):,} s per Vast machine after its delete, and Salad's $/h its "
                    f"list price (both assumed).",
         "source": "Data: phase-2 runs D2, D4 and D5, billed $/h over each machine's rate while searching "
                   "or over its tries searched (audited fact base); converted from $ per 10^12 tries by × 1.0995",
         "x": {"col": "usd_per_2p40", "label": "Cost per 2^40 tries", "unit": "$", "scale": "linear", "min": 0},
         "y": {"label": "Card, provider and kernel"},
         "roles": {"label": "basis", "value": "usd_per_2p40", "lo": "lo", "hi": "hi", "series": "basis",
                   "group": "config"},
         "colors": {"while searching": 4, "machine time + one assumed tail": 6},
         "highlight": {"groups": [cp3090], "label": "RTX 3090, kernel 4 (D5)",
                       "others": "other cards and kernels"},
         "reference": None,
         "callouts": [
             {"label": "while searching", "group": cp3090,
              "text": f"${f3('p2.cp.d5_3090_salad.intask')} ({f3('p2.cp.d5_3090_salad.intask_lo')}–"
                      f"{f3('p2.cp.d5_3090_salad.intask_hi')}): {fv('p2.lead3090.d5_intask'):.0f}% below "
                      f"the RTX 5080 in D5"},
             {"label": "machine time + one assumed tail", "group": cp3090,
              "text": f"${f3('p2.cp.d5_3090_salad.tail1')}: {fv('p2.lead3090.d5_tail1'):.0f}% below the "
                      f"RTX 5080's ${f3('p2.cp.d5_5080_salad.tail1')}"},
             {"label": "while searching", "group": "RTX 3090, Salad, kernel 2 (D4)",
              "text": f"${f3('p2.cp.d4_3090_salad.intask')} on kernel 2"},
         ],
         "table_columns": ["machines_rented", "machines_with_rate"],
         "column_labels": {"config": "Card, provider, kernel (run)", "basis": "Basis",
                           "usd_per_2p40": "$ per 2^40 tries", "lo": "95% low", "hi": "95% high",
                           "machines_rented": "Machines rented", "machines_with_rate": "Machines with a rate"},
         "filter": []},
    ]

    FIG_FACTS = {
        "P2-F2": ["p2.live.salad3090_new", "p2.live.salad3090_new_lo", "p2.live.salad3090_new_hi",
                  "p2.live.salad3090_new_n_from", "p2.live.salad3090_new_n_to", "p2.kg.auto_3090_ratio",
                  "p2.live.salad5080_shoup", "p2.live.salad5080_shoup_lo", "p2.live.salad5080_shoup_hi",
                  "p2.kg.shoup_eo_5080_ratio", "p2.live.vast5080_shoup", "p2.live.vast5080_shoup_lo",
                  "p2.live.vast5080_shoup_hi", "p2.live.salad5080_pipe", "p2.live.salad5080_pipe_lo",
                  "p2.live.salad5080_pipe_hi", "p2.kg.pipe_5080_ratio", "p2.live.salad5080_same",
                  "p2.live.salad5080_same_lo", "p2.live.salad5080_same_hi"],
        "P2-F4": ["p2.cp.d5_3090_salad.intask", "p2.cp.d5_3090_salad.intask_lo", "p2.cp.d5_3090_salad.intask_hi",
                  "p2.cp.d5_3090_salad.machines_rate", "p2.cp.d5_3090_salad.tail1", "p2.lead3090.d5_intask",
                  "p2.lead3090.d5_tail1", "p2.cp.d5_5080_salad.intask", "p2.cp.d5_5080_salad.tail1",
                  "p2.lead3090.tail0", "p2.lead3090.tail1", "p2.lead3090.tail2", "p2.churn.ratio",
                  "p2.cp.d4_3090_salad.intask", "p2.salad_tail_s",
                  "p2.vast_tail_s", "p2.to40", "p2.law.log2_K"],
    }
    # the cut figures' facts stay published: other parts and the text may cite them
    RETIRED_FIG_FACTS = [
        "p2.kr.3090_v2_log2", "p2.kr.3090_v4_log2", "p2.kr.5080_v2_log2", "p2.kr.5080_v4_log2",
        "p2.kg.probe_above_lo", "p2.kg.probe_above_hi", "p2.probe.D", "p2.modulus_bits",
        "p2.pp.5080_salad_usd40", "p2.pp.5090_salad_usd40", "p2.pp.4070ti_vast_usd40", "p2.pp.5070ti_vast_usd40",
        "p2.cp.d5_3090_salad.rented", "p2.rate.machine_cv_lo", "p2.rate.machine_cv_hi", "p2.rate.task_cv_max",
        "p2.boot.d1_salad_med", "p2.boot.d2_salad_med", "p2.boot.d3_vast_med", "p2.boot.d2_vast_med",
        "p2.boot.d5_salad_max", "p2.d1.never_ready", "p2.d2.never_ready", "p2.d3.never_ready",
        "p2.d4.never_ready", "p2.d5.never_ready", "p2.d4.tries_over_EW", "p2.d5.tries_over_EW",
        "p2.d4.est_share_pct", "p2.d2.est_share_pct", "p2.law.N", "p2.z95", "p2.d4.log2_rate_after_ramp",
        "p2.d5.log2_rate_after_ramp", "p2.d2.sim_pct", "p2.d4.sim_pct", "p2.d5.sim_pct", "p2.sim_draws",
        "p2.ws.d.accounted", "p2.spend.accounted", "p2.spend.tail_salad", "p2.runpod_tail_s",
    ]
    for f in figures:
        f["facts"] = FIG_FACTS[f["id"]]

    # ---------------------------------------------------------------- write
    def dump(name, obj):
        with open(os.path.join(HERE, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=1, ensure_ascii=False, sort_keys=False)
            f.write("\n")
    dump("p2.json", datasets)
    dump("p2-figures.json", figures)
    dump("p2-runs.json", runs_json)
    # keep the facts the phase-2 text and figures cite (all of them if the text is absent)
    # (any content file may cite a p2 fact, and build_cmp.py reads some by name)
    used = {x for f in figures for x in f["facts"]} | set(RETIRED_FIG_FACTS)
    prev_path = os.path.join(HERE, "p2-facts.json")
    if os.path.exists(prev_path):  # never drop a published fact id: other parts cite them by name
        with open(prev_path, encoding="utf-8") as f:
            used |= set(json.load(f))
    cpath = os.path.join(HERE, "..", "content", "30-phase2.md")
    if os.path.exists(cpath):
        import glob
        import re
        for path in sorted(glob.glob(os.path.join(HERE, "..", "content", "*.md"))):
            with open(path, encoding="utf-8") as f:
                for m in re.finditer(r"<!-- facts: (.*?) -->", f.read(), re.S):
                    ids = {x.strip() for x in re.split(r"[,\s]+", m.group(1)) if x.strip()}
                    # only p2 ids: the phase-2 text also cites other parts' facts
                    used |= {x for x in ids if x.startswith("p2.")}
        cmp_path = os.path.join(HERE, "build_cmp.py")
        if os.path.exists(cmp_path):
            with open(cmp_path, encoding="utf-8") as f:
                used |= {x for x in re.findall(r'"(p2\.[A-Za-z0-9_.]+)"', f.read())
                         if not x.endswith(".json")}  # file names are not fact ids
        missing = sorted(used - set(FACTS))
        if missing:
            raise SystemExit(f"cited facts not built: {missing}")
        keep = {k: v for k, v in FACTS.items() if k in used}
    else:
        keep = FACTS
    dump("p2-facts.json", dict(sorted(keep.items())))
    print(f"datasets {len(datasets)}, figures {len(figures)}, facts {len(keep)} of {len(FACTS)} built, "
          f"runs {len(runs_json['p2_runs']['rows'])}", file=sys.stderr)


# ============================================================================================
def build_facts(params, perf_runs, lq, obs_check, datasets) -> None:  # noqa: C901
    PR = R20 + "/phase2-report.md"
    PL = R20 + "/phase2-plan.md"
    SP = R20 + "/spend.md"
    HWP = R20 + "/hardware-probes.md"
    HWR = R20 + "/hardware-research.md"
    PA = R20 + "/probe-analysis.md"
    VR = R20 + "/vendor-research.md"
    PG = LEDGER + "/progress.md"
    VS = LEDGER + "/vendor-salad-report.md"
    VV = LEDGER + "/vendor-vast-report.md"
    KR = LEDGER + "/kernel-report.md"
    TR = LEDGER + "/tensor-research.md"
    SYN = FB + "/SYNTHESIS.md"
    PF = FB + "/perf/findings.md"
    SF = FB + "/stats/findings.md"
    BF = FB + "/build/findings.md"

    # ---- conversion and units
    fact("p2.to40", TO40, "x", "derived", "2^40 / 10^12 (definition)")
    fact("p2.log2_work_task", 40, "log2 tries", "assumed", "fleet_spec.json tasks overrides work=1099511627776 (D2, D3, D4, D5)")
    fact("p2.log2_work_d1", 39, "log2 tries", "assumed", "worktrees/d-run fleet_spec.json work=549755813888")

    # ---- money: phase totals
    ms = read_csv(BUILD + "/money_split.out")
    tot = [y for y in ms if y["phase"] == "2" and y["workstream"] == "PHASE TOTAL"][0]
    src = csrc(BUILD + "/money_split.out", phase="2", workstream="PHASE TOTAL")
    fact("p2.spend.accounted", fnum(tot["manifest_usd"]), "$", "derived", src + " (manifest_usd)")
    fact("p2.spend.ledger", fnum(tot["ledger_usd"]), "$", "measured", src + " (ledger_usd; spend.md)")
    fact("p2.spend.machine", fnum(tot["machine_usd"]), "$", "derived", src + " (machine_usd)")
    fact("p2.spend.tail_salad", fnum(tot["tail_salad_usd"]), "$", "assumed", src + " (tail_salad_usd; 1,860 s per Salad machine)")
    fact("p2.spend.tail_vast", fnum(tot["tail_vast_usd"]), "$", "assumed", src + " (tail_vast_usd; 600 s per Vast machine)")
    fact("p2.spend.tail_runpod", fnum(tot["tail_runpod_usd"]), "$", "assumed", src + " (tail_runpod_usd; 300 s)")
    fact("p2.spend.tail_vast_runpod", fnum(tot["tail_vast_usd"]) + fnum(tot["tail_runpod_usd"]), "$", "assumed", src)
    fact("p2.spend.tail_all", fnum(tot["tail_salad_usd"]) + fnum(tot["tail_vast_usd"]) + fnum(tot["tail_runpod_usd"]), "$", "assumed", src)
    fact("p2.spend.salad_tail_share", fnum(tot["salad_tail_share_of_manifest"]), "fraction", "derived", src)
    fact("p2.cap", 100, "$", "assumed", at(PL, "a **second $100 budget**"))
    fact("p2.spend.left", 100 - fnum(tot["manifest_usd"]), "$", "derived", "100 - p2.spend.accounted")
    for full, key in [("A hardware probes", "a"), ("B vendor validation runs", "b"),
                      ("C kernel probes: shoup round (incl. 1 tiny live)", "c1"),
                      ("C kernel probes: lookup round", "c2"), ("D end-to-end D1-D5", "d")]:
        x = [y for y in ms if y["phase"] == "2" and y["workstream"] == full][0]
        s_ = csrc(BUILD + "/money_split.out", phase="2", workstream=full)
        fact(f"p2.ws.{key}.runs", int(x["runs"]), "runs", "measured", s_)
        fact(f"p2.ws.{key}.accounted", fnum(x["manifest_usd"]), "$", "derived", s_)
        fact(f"p2.ws.{key}.machine", fnum(x["machine_usd"]), "$", "derived", s_)
        fact(f"p2.ws.{key}.tail_salad", fnum(x["tail_salad_usd"]), "$", "assumed", s_)
        fact(f"p2.ws.{key}.tail_other", fnum(x["tail_vast_usd"]) + fnum(x["tail_runpod_usd"]), "$", "assumed", s_)
    fact("p2.ws.c.accounted", fnum([y for y in ms if y["workstream"] == "C kernel probes: shoup round (incl. 1 tiny live)"][0]["manifest_usd"])
         + fnum([y for y in ms if y["workstream"] == "C kernel probes: lookup round"][0]["manifest_usd"]), "$", "derived",
         short(BUILD + "/money_split.out") + " rows C (sum)")
    c1 = [y for y in ms if y["workstream"] == "C kernel probes: shoup round (incl. 1 tiny live)"][0]
    c2 = [y for y in ms if y["workstream"] == "C kernel probes: lookup round"][0]
    s_ = short(BUILD + "/money_split.out") + " rows C (shoup round + lookup round)"
    fact("p2.ws.c.machine", fnum(c1["machine_usd"]) + fnum(c2["machine_usd"]), "$", "derived", s_)
    fact("p2.ws.c.tail_salad", fnum(c1["tail_salad_usd"]) + fnum(c2["tail_salad_usd"]), "$", "assumed", s_)
    fact("p2.ws.c.tail_other", fnum(c1["tail_vast_usd"]) + fnum(c2["tail_vast_usd"]) + fnum(c1["tail_runpod_usd"])
         + fnum(c2["tail_runpod_usd"]), "$", "assumed", s_)
    fact("p2.ws.c.runs", int(c1["runs"]) + int(c2["runs"]), "runs", "measured", s_)
    # plan budgets per workstream (expected)
    fact("p2.plan.a", 15, "$", "projected", at(PL, "3. Budget about $15."))
    fact("p2.plan.b", 20, "$", "projected", at(PL, "~$20 including validation runs"))
    fact("p2.plan.c", 15, "$", "projected", at(PL, "6. Budget about $15."))
    fact("p2.plan.d", 35, "$", "projected", at(PL, "4. Budget about $35 for end-to-end runs"))
    fact("p2.plan.reserve", 15, "$", "projected", at(PL, "**Reserve:** about $15."))
    fact("p2.plan.d64_card_hours", 16000, "card-hours", "projected", at(PL, "about 16,000"))
    fact("p2.plan.d64_usd", 2400, "$", "projected", at(PL, "about $2,400 on Salad"))
    fact("p2.plan.d64_days", 7, "days", "projected", at(PL, "about 7 days on 100 cards"))
    fact("p2.plan.d64_cards", 100, "cards", "projected", at(PL, "about 7 days on 100 cards"))
    fact("p2.agents_max", 5, "agents", "assumed", at(PL, "at most 5 concurrent agents"))
    fact("p2.hours_unattended", 12, "h", "assumed", at(PG, "you have 12 hours to run uninterrupted"))
    fact("p2.salad_tail_s", 1860, "s", "assumed", at(PF, "1,860 s on Salad and 600 s on Vast"))
    fact("p2.vast_tail_s", 600, "s", "assumed", at(PF, "1,860 s on Salad and 600 s on Vast"))
    fact("p2.runpod_tail_s", 300, "s", "assumed", at(BF, "Vast: 600 s, and RunPod: 300 s"))
    fact("p2.vast_tail_measured_lo", 64, "s", "measured", at(PF, "64-366 s measured"))
    fact("p2.vast_tail_measured_hi", 366, "s", "measured", at(PF, "64-366 s measured"))
    fact("p2.campaign.accounted_ledger", 109.84, "$", "measured", at(SYN, "$109.84 accounted"))
    fact("p2.p1_accounted_manifest", 42.58, "$", "derived", at(BF, "So phase 1 by the lab's own accounting is $42.58"))

    # ---- run list counts
    fact("p2.runs.total", len(P2_RUNS), "runs", "measured", "research/20-live-tasks/spend.md Phase 2 rows (data/build_p2.py P2_RUNS)")
    fact("p2.runs.probes_launched", sum(1 for (rid, wt, lab, ws) in P2_RUNS if ws == "A" and params[lab]["rented"] > 0),
         "runs", "measured", "manifest/fleet_state of the hw-probe runs")

    # ---- D-run parameters and outcomes
    tsplit = {x["run_id"]: x for x in read_csv(BUILD + "/tail_split.out")}
    rc = {x["run_id"]: x for x in read_csv(BUILD + "/rent_counts.out")}
    nr = {x["run_id"]: x for x in read_csv(BUILD + "/never_ready_cost.out")}
    lm = {x["label"].split()[0]: x for x in read_csv(BUILD + "/live_metrics.out")
          if x.get("label") and (x.get("run_id") or "").startswith("2026")}
    for lab in ["D1", "D2", "D3", "D4", "D5"]:
        p = params[lab]
        rid = p["run_id"]
        rs = perf_runs[lab]
        rsrc = csrc(PERF + "/run_summary.csv", run=lab)
        k = lab.lower()
        fact(f"p2.{k}.D", p["D"], "bits", "assumed", f"worktrees/{p['worktree']}/runs/{rid}/fleet_spec.json")
        fact(f"p2.{k}.budget", p["budget"], "$", "assumed", f"worktrees/{p['worktree']}/runs/{rid}/fleet_spec.json budget_usd")
        fact(f"p2.{k}.tasks", p["n_tasks"], "tasks", "assumed", f"fleet_spec.json tasks ({rid})")
        fact(f"p2.{k}.asked", p["machines_asked"] if p["machines_asked"] else p["max_machines"], "machines", "assumed",
             f"fleet_spec.json machines / max_machines ({rid})")
        fact(f"p2.{k}.rented", p["rented"], "machines", "measured", f"fleet_state.json machines ({rid})")
        fact(f"p2.{k}.peak", p["peak"], "machines", "measured", f"fleet_state.json rented_at/ended_at ({rid})")
        fact(f"p2.{k}.goal_min", fnum(rs["goal_clock_min"]), "min", "measured", rsrc + " goal_clock_min")
        fact(f"p2.{k}.goal_s", fnum(rs["goal_clock_s"]), "s", "measured", rsrc + " goal_clock_s")
        fact(f"p2.{k}.loop_min", fnum(rs["loop_clock_min"]), "min", "measured", rsrc + " loop_clock_min")
        fact(f"p2.{k}.accounted", fnum(rs["accounted_usd"]), "$", "derived", rsrc + " accounted_usd (= manifest spent_usd)")
        fact(f"p2.{k}.machine", fnum(rs["machine_usd"]), "$", "derived", rsrc + " machine_usd")
        fact(f"p2.{k}.tail", fnum(rs["tail_usd"]), "$", "assumed", rsrc + " tail_usd")
        fact(f"p2.{k}.tail_salad", fnum(tsplit[rid]["tail_salad"]), "$", "assumed", csrc(BUILD + "/tail_split.out", run_id=rid))
        fact(f"p2.{k}.tail_vast", fnum(tsplit[rid]["tail_vast"]), "$", "assumed", csrc(BUILD + "/tail_split.out", run_id=rid))
        fact(f"p2.{k}.tail_share", fnum(rs["tail_usd"]) / fnum(rs["accounted_usd"]), "fraction", "derived", rsrc + " tail_usd / accounted_usd")
        fact(f"p2.{k}.salad_tail_share", fnum(tsplit[rid]["tail_salad"]) / fnum(rs["accounted_usd"]), "fraction", "derived",
             csrc(BUILD + "/tail_split.out", run_id=rid) + " / accounted")
        fact(f"p2.{k}.spend_over_budget", fnum(rs["accounted_usd"]) / p["budget"], "fraction", "derived", "accounted / budget")
        fact(f"p2.{k}.tries_over_EW", fnum(rs["tries_over_EW"]), "x E[W]", "estimated" if lab in ("D1", "D3") else "derived",
             rsrc + " tries_over_EW")
        fact(f"p2.{k}.model_cdf", fnum(rs["pow_cdf_at_W"]), "fraction", "derived", rsrc + " pow_cdf_at_W")
        fact(f"p2.{k}.est_share", fnum(rs["tries_estimated_share"]), "fraction", "estimated", rsrc + " tries_estimated_share")
        fact(f"p2.{k}.tries_searched", fnum(rs["tries_searched_mid"]), "tries", "estimated" if lab in ("D1", "D3") else "derived",
             rsrc + " tries_searched_mid")
        fact(f"p2.{k}.log2_tries_searched", l2(fnum(rs["tries_searched_mid"])), "log2 tries", "derived", rsrc + " log2(tries_searched_mid)")
        fact(f"p2.{k}.agg_rate_G", fnum(rs["agg_rate_G_per_s_goal_clock"]), "G tries/s", "derived", rsrc)
        fact(f"p2.{k}.log2_agg_rate", l2(fnum(rs["agg_rate_G_per_s_goal_clock"]) * 1e9), "log2 tries/s", "derived", rsrc)
        fact(f"p2.{k}.mean_alive", fnum(rs["mean_alive_goal_clock"]), "machines", "derived", rsrc)
        fact(f"p2.{k}.machine_h", fnum(rs["machine_h_total"]), "h", "derived", rsrc)
        fact(f"p2.{k}.searching_share", fnum(rs["machine_h_searching_pre_goal"]) / fnum(rs["machine_h_total"]), "fraction", "derived", rsrc)
        fact(f"p2.{k}.usd40_machine", fnum(rs["usd_machine_per_1e12_searched"]) * TO40, "$ per 2^40", "derived", rsrc + " x 1.0995")
        fact(f"p2.{k}.usd40_accounted", fnum(rs["usd_accounted_per_1e12_searched"]) * TO40, "$ per 2^40", "derived", rsrc + " x 1.0995")
        fact(f"p2.{k}.never_ready", int(nr[rid]["never_ready"]), "machines", "measured", csrc(BUILD + "/never_ready_cost.out", run_id=rid))
        fact(f"p2.{k}.dead_launch", int(nr[rid]["dead_launch_n"]), "machines", "measured", csrc(BUILD + "/never_ready_cost.out", run_id=rid))
        fact(f"p2.{k}.dead_usd", fnum(nr[rid]["dead_launch_usd"]), "$", "derived", csrc(BUILD + "/never_ready_cost.out", run_id=rid))
        fact(f"p2.{k}.cut_short", int(nr[rid]["cut_short_n"]), "machines", "measured", csrc(BUILD + "/never_ready_cost.out", run_id=rid))
        fact(f"p2.{k}.cut_short_usd", fnum(nr[rid]["cut_short_usd"]), "$", "derived", csrc(BUILD + "/never_ready_cost.out", run_id=rid))
        fact(f"p2.{k}.rent_decisions", int(rc[rid]["rent_decisions"]), "decisions", "measured", csrc(BUILD + "/rent_counts.out", run_id=rid))
        fact(f"p2.{k}.refused", int(rc[rid]["refused_nothing_created"]), "creates", "measured", csrc(BUILD + "/rent_counts.out", run_id=rid))
        fact(f"p2.{k}.preempted", int(rc[rid]["preempted"]), "machines", "measured", csrc(BUILD + "/rent_counts.out", run_id=rid))
        fact(f"p2.{k}.bids", int(rc[rid]["interruptible"]), "machines", "measured", csrc(BUILD + "/rent_counts.out", run_id=rid))
        for prov, n_ in p["by_prov"].items():
            fact(f"p2.{k}.rented_{prov}", n_, "machines", "measured", f"fleet_state.json machines by provider ({rid})")
        for card, n_ in p["cards"].items():
            fact(f"p2.{k}.rented_{card.replace('RTX ', '').replace(' ', '').lower()}", n_, "machines", "measured",
                 f"fleet_state.json gpu_name ({rid})")
        L = lm[lab]
        lsrc = csrc(BUILD + "/live_metrics.out", label=L["label"])
        fact(f"p2.{k}.msgs_per_solution", fnum(L["msgs_per_accepted"]), "messages", "measured", lsrc)
        fact(f"p2.{k}.messages", int(L["messages"]), "messages", "measured", lsrc)
        fact(f"p2.{k}.already_solved", int(L["already_solved"]), "messages", "measured", lsrc)
        fact(f"p2.{k}.up_med", fnum(L["up_med"]), "s", "measured", lsrc + " (from the worker's read)")
        fact(f"p2.{k}.down_med", fnum(L["down_med"]), "s", "measured", lsrc)
        if lab in obs_check:
            n_, g_ = obs_check[lab]
            fact(f"p2.{k}.log_goal_min", g_ / 60, "min", "measured", f"worktrees/{p['worktree']}/runs/{rid}/live/log.jsonl (version 0 to the {n_}th acceptance)")
        x = lq.get(lab)
        if x:
            lsrc2 = csrc(STATS + "/luck_runtime_quantiles.csv", run=lab)
            fact(f"p2.{k}.sim_min", fnum(x["expected_min"]), "min", "estimated", lsrc2)
            fact(f"p2.{k}.sim_q05", fnum(x["q05_min"]), "min", "estimated", lsrc2)
            fact(f"p2.{k}.sim_q95", fnum(x["q95_min"]), "min", "estimated", lsrc2)
            fact(f"p2.{k}.sim_pct", fnum(x["observed_percentile"]) * 100, "percentile", "estimated", lsrc2)
            fact(f"p2.{k}.eff_over_need", fnum(x["tries_used_over_mean_need"]), "x mean need", "estimated", lsrc2)
            fact(f"p2.{k}.c_bulk", fnum(x["c_bulk"]), "ratio", "estimated", lsrc2)
    for lab in ["D1", "D2", "D3", "D4", "D5"]:
        p = params[lab]
        k = lab.lower()
        fl = p["manifest"].get("fleet") or {}
        msrc = f"worktrees/{p['worktree']}/runs/{p['run_id']}/manifest.json"
        fact(f"p2.{k}.tasks_verified", int(fl.get("tasks_verified", 0)), "tasks", "measured", msrc + " fleet.tasks_verified")
        fact(f"p2.{k}.start_utc", iso(p["started"])[11:16], "UTC", "measured", msrc + " started_at")
        fact(f"p2.{k}.end_utc", iso(p["ended"])[11:16], "UTC", "measured", msrc + " ended_at")
    fact("p2.scale.goal_min", 15.8, "min", "measured", at(PF, "On the goal clock the figures are 78.0, 9.2, 11.2, 15.8"))
    fact("p2.scale.loop_min", 18.0, "min", "measured", at(PF, "D1 11.9, D3 12.8, scale 18.0"))
    fact("p2.d1.model_at_128", 0.65, "x model", "estimated", at(PF, "D1 sits at 0.65 of it at the 128th solution"))
    row, s_ = claim(STATS_CLAIMS, "E10-D4")
    fact("p2.d4.last_group_obs_min", fnum(row["value"]), "min", "estimated", s_)
    fact("p2.d4.last_group_exp_min", fnum(row["low"]), "min", "estimated", s_)
    fact("p2.d4.last_group_p", 0.0623, "p", "estimated", s_)
    fact("p2.d4.first_hour_G", 19.6, "G tries/s", "derived", at(PF, "D4 19.6 G/s over the first hour"))
    fact("p2.d2.first_hour_G", 29.2, "G tries/s", "derived", at(PF, "D2 29.2 G/s over the first hour"))
    fact("p2.d2.peak_minute_G", 33.9, "G tries/s", "derived", at(PF, "with a 33.9 G/s peak minute"))
    fact("p2.d2.log2_peak_minute", l2(33.9e9), "log2 tries/s", "derived", at(PF, "with a 33.9 G/s peak minute"))
    fact("p2.d2.searching_share_report", 87, "%", "derived", at(PR, "About 87% of"))
    fact("p2.d2.already_solved_exp", 10.6, "messages", "estimated", at(SF, "D2 had 17 against 10.6"))
    fact("p2.t.p2_first_probe", "18:32", "UTC", "measured", "worktrees/hw-probe/runs/20261221-183219-0d130f/manifest.json created_at")
    fact("p2.t.p2_start_ruling", "18:35", "UTC", "measured", at(SP, "## Phase 2 ($100 cap, started 2026-12-21 18:35 UTC; R-L22)"))
    fact("p2.t.budget_granted", "18:15", "UTC", "measured", at(PG, "USER 2026-12-21 ~18:15 UTC"))
    fact("p2.t.unattended", "18:30", "UTC", "measured", at(PG, "USER 18:30 UTC"))
    fact("p2.t.vast_approval", "18:55", "UTC", "measured", at(PG, "USER ~18:55 UTC"))
    fact("p2.t.deadline", "06:30", "UTC", "assumed", at(PG, "Deadline ~06:30 UTC 2026-12-22"))
    fact("p2.d1.salad_ramp_min", 5, "min", "measured", at(PG, "44 rents within 5 min"))
    fact("p2.d2.rent48_min", 3, "min", "derived", at(PF, "D2 had all 48 machines rented within 3 minutes"))
    fact("p2.d2.searching_min10", 44, "machines", "derived", at(PF, "44 searching by minute 10"))
    fact("p2.d2.dead_slot_min", 21, "min", "derived", at(PF, "held four slots for about 21 minutes each"))
    fact("p2.d4.rent48_min", 5, "min", "derived", at(PF, "D4 and D5 had 48 rented by minutes 5 and 7"))
    fact("p2.d5.rent48_min", 7, "min", "derived", at(PF, "D4 and D5 had 48 rented by minutes 5 and 7"))
    fact("p2.d4.searching_min10", 44, "machines", "derived", at(PF, "44 and 39 searching by minute 10"))
    fact("p2.d5.searching_min10", 39, "machines", "derived", at(PF, "44 and 39 searching by minute 10"))
    fact("p2.d2.rate_after_ramp", 31.5, "G tries/s", "derived", at(PF, "After the ramp D2 ran at 31.5 G/s"))
    fact("p2.d2.log2_rate_after_ramp", l2(31.5e9), "log2 tries/s", "derived", at(PF, "After the ramp D2 ran at 31.5 G/s"))
    fact("p2.d4.rate_after_ramp", 21.4, "G tries/s", "derived", at(PF, "D4 ran at 21.4 G/s over the same window"))
    fact("p2.d4.log2_rate_after_ramp", l2(21.4e9), "log2 tries/s", "derived", at(PF, "D4 ran at 21.4 G/s over the same window"))
    fact("p2.d4.rate_last30", 33.1, "G tries/s", "derived", at(PF, "D4 ran at 33.1 G/s"))
    fact("p2.d4.log2_rate_last30", l2(33.1e9), "log2 tries/s", "derived", at(PF, "D4 ran at 33.1 G/s"))
    fact("p2.d5.rate_after_ramp", 26.9, "G tries/s", "derived", at(PF, "D5 ran at 26.9 G/s, then 30.6 G/s"))
    fact("p2.d5.log2_rate_after_ramp", l2(26.9e9), "log2 tries/s", "derived", at(PF, "D5 ran at 26.9 G/s, then 30.6 G/s"))
    fact("p2.d5.rate_last30", 30.6, "G tries/s", "derived", at(PF, "D5 ran at 26.9 G/s, then 30.6 G/s"))
    fact("p2.d5.log2_rate_last30", l2(30.6e9), "log2 tries/s", "derived", at(PF, "D5 ran at 26.9 G/s, then 30.6 G/s"))
    fact("p2.d2.report_fleet_rate", 33.7, "G tries/s", "derived", at(PR, "The fleet ran at 33.7 G/s"))
    fact("p2.d4.report_fleet_rate", 44.6, "G tries/s", "derived", at(PF, "\"44.6 G/s\" (d4-report)"))
    fact("p2.d2.report_search_alone_s", 3922, "s", "derived", at(PR, "against 3,922 s predicted from search alone"))
    fact("p2.d2.search_alone_corrected_s", 4249, "s", "derived", at(SF, "D2's 3,922 s should be 4,249 s"))
    fact("p2.d2.EW_over_rate_s", 4764, "s", "derived", at(PF, "E[W] over the measured mean rate: 12,591 s, 4,764 s, 5,648 s"))
    fact("p2.search_alone_bias", -0.0769, "relative", "derived", claim(STATS_CLAIMS, "M7")[1])
    fact("p2.d4.optimiser_swapped", 14, "machines", "measured", at(PR, "it swapped 14 idle 3090s"))
    fact("p2.d4.optimiser_pred_lo", 1.8, "x", "projected", at(PR, "predicted 1.8-2.6x faster for the slot"))
    fact("p2.d4.optimiser_pred_hi", 2.6, "x", "projected", at(PR, "predicted 1.8-2.6x faster for the slot"))
    fact("p2.d4.task_min_3090", 55, "min", "derived", at(PR, "a 2^40-try task takes a 3090 about 55 min"))
    fact("p2.d4.opening_3090", 24, "machines", "measured", at(PG, "warm start rented 24 x RTX 3090"))
    fact("p2.d4.opening_3090_max", 34, "machines", "measured", at(PR, "the cheapest per hour: 34 RTX 3090s"))
    fact("p2.d4.share_3090_search", 0.51, "fraction", "derived", at(PF, "51% of D4's searching ran on 3090s"))
    fact("p2.d4.last_group_s", 2034, "s", "measured", at(SP, "last group alone 2,034 s"))
    fact("p2.d5.swapped", 3, "machines", "measured", at(PR, "only 3 slow 3090s, where D4 swapped 14"))
    fact("p2.d5.3090_self_ended", 20, "machines", "measured", at(PR, "20 of the 31 Salad 3090s ended early"))
    fact("p2.d5.3090_rented", 31, "machines", "measured", at(PR, "20 of the 31 Salad 3090s ended early"))
    fact("p2.d5.min_to_1022", 72.8, "min", "measured", at(PR, "72.8 to the 1,022nd"))
    fact("p2.d4.min_to_1022", 109.6, "min", "measured", at(PR, "| 1,022 | 71.3 min | 109.6 min | 72.8 min |"))
    fact("p2.d2.min_to_1022", 71.3, "min", "measured", at(PR, "| 1,022 | 71.3 min | 109.6 min | 72.8 min |"))
    fact("p2.d5.last_two_min", 75, "min", "measured", at(PR, "The last two groups then took 75 min"))
    fact("p2.d5.report_faster_pct", 33, "%", "derived", at(PR, "it ran 33% faster than D4"))
    fact("p2.d4d5.luckfree_pct", 13, "%", "derived", at(PF, "Luck-free, D4's fleet needed 13% longer than D5's"))
    fact("p2.d4.EW_fleet_min", 106, "min", "derived", at(PF, "(106 against 94 minutes)"))
    fact("p2.d5.EW_fleet_min", 94, "min", "derived", at(PF, "(106 against 94 minutes)"))
    fact("p2.d2.EW_fleet_min", 80, "min", "derived", at(PF, "D2's 80 (62-106)"))
    fact("p2.p1.EW_fleet_min", 210, "min", "derived", at(PF, "Phase 1's took 210 minutes"))
    fact("p2.p1d2.speedup_goal", 4.0, "x", "derived", at(SYN, "4.0x observed on the goal clock"))
    fact("p2.p1d2.speedup_luckfree_lo", 2.6, "x", "derived", at(SYN, "the fleets explain about 2.6-2.8x"))
    fact("p2.p1d2.speedup_luckfree_hi", 2.8, "x", "derived", at(SYN, "the fleets explain about 2.6-2.8x"))
    fact("p2.p1d2.p_luck", 0.06, "p", "estimated", at(SYN, "P ~ 0.06 of 4.0x or more by luck alone"))
    fact("p2.p1d2.report_speedup", 3.9, "x", "derived", at(PR, "3.9x faster (81 vs 313 min)"))
    fact("p2.p1.goal_min", 312.6, "min", "measured", at(SYN, "P1 (phase-1 D=56) 312.6 min"))
    fact("p2.p1d2.share_machines", 63, "%", "derived", at(SYN, "machine count 63%"))
    fact("p2.p1d2.share_luck", 30, "%", "derived", at(SYN, "tries needed (luck) 30%"))
    fact("p2.p1d2.share_kernel", 12, "%", "derived", at(SYN, "per-card speed (kernel) 12%"))
    fact("p2.p1d2.share_searching", -6, "%", "derived", at(SYN, "searching share -6%"))
    fact("p2.p1d2.salad_share_d2", 77, "%", "derived", at(SYN, "(77% Salad vs 25%)"))
    fact("p2.p1d2.salad_share_p1", 25, "%", "derived", at(SYN, "(77% Salad vs 25%)"))
    fact("p2.p1.asked", 26, "machines", "assumed", at(PF, "Phase 1 asked for 26 machines"))
    fact("p2.p1.cap", 20, "machines", "measured", at(PF, "the cap bug held it at 20"))
    fact("p2.d5d2.pred_ratio", 1.30, "x", "estimated", at(SF, "observed 1.90x against 1.30x predicted"))
    fact("p2.d5d2.obs_ratio", 1.90, "x", "measured", at(SF, "observed 1.90x against 1.30x predicted"))
    fact("p2.d5d2.p", 0.045, "p", "estimated", at(SF, "observed 1.90x against 1.30x predicted (P = 0.045)"))
    fact("p2.d4d5.pred_pct", 6, "%", "estimated", at(SF, "Their fleets predict D4 6% slower"))
    fact("p2.d4d5.obs_pct", 2, "%", "measured", at(SF, "it was 2% slower"))

    # ---- law
    M = claim(STATS_CLAIMS, "M2")
    fact("p2.law.EW_coef", 1.985809e-3, "x 2^D", "derived", short(STATS + "/model_summary.csv") + " E_tries_to_finish_over_2^D")
    fact("p2.law.EW56", 1.4309e14, "tries", "derived", claim(STATS_CLAIMS, "M3")[1])
    fact("p2.law.log2_EW56", l2(1.4309e14), "log2 tries", "derived", claim(STATS_CLAIMS, "M3")[1])
    fact("p2.law.EW52", 8.9433e12, "tries", "derived", short(STATS + "/model_summary.csv") + " E_tries_D52")
    fact("p2.law.log2_EW52", l2(8.9433e12), "log2 tries", "derived", short(STATS + "/model_summary.csv") + " E_tries_D52")
    fact("p2.law.EW64", 3.6632e16, "tries", "derived", claim(STATS_CLAIMS, "M4")[1])
    fact("p2.law.log2_EW64", l2(3.6632e16), "log2 tries", "derived", claim(STATS_CLAIMS, "M4")[1])
    fact("p2.law.cv", 0.184, "fraction", "derived", claim(STATS_CLAIMS, "M5")[1])
    fact("p2.law.p05", 0.7634, "x mean", "derived", short(STATS + "/model_summary.csv") + " q05_over_mean")
    fact("p2.law.p95", 1.3443, "x mean", "derived", short(STATS + "/model_summary.csv") + " q95_over_mean")
    fact("p2.law.p99", 1.5852, "x mean", "derived", claim(STATS_CLAIMS, "M6")[1])
    fact("p2.law.K", 4194813, "keys", "derived", claim(STATS_CLAIMS, "M1")[1])
    fact("p2.law.log2_K", l2(4194813), "log2 keys", "derived", claim(STATS_CLAIMS, "M1")[1])
    fact("p2.law.N", 1024, "groups", "assumed", "fleet_spec.json task overrides groups=1024")
    fact("p2.law.log2_N", 10, "log2 groups", "assumed", "fleet_spec.json task overrides groups=1024")
    fact("p2.law.M_lo", 3072, "keys", "assumed", "fleet_spec.json task overrides group_size=3072-5120")
    fact("p2.law.M_hi", 5120, "keys", "assumed", "fleet_spec.json task overrides group_size=3072-5120")
    fact("p2.law.M_mean", 4096.5, "keys", "derived", short(STATS + "/model_summary.csv") + " mean_group_size")
    fact("p2.law.last_group_mean_size", 3593, "keys", "derived", at(SF, "the last group averages 3,593 keys"))
    fact("p2.law.share_last24", 0.523, "fraction", "derived", claim(STATS_CLAIMS, "M8")[1])
    fact("p2.law.share_last2", 0.212, "fraction", "derived", claim(STATS_CLAIMS, "M8")[1])
    fact("p2.probe.table_entries", 4202475, "keys", "measured", "worktrees/hw-probe/runs/20261221-191707-8fb2e4/tasks/44136fa3-s0/probe.json check3.table.entries")
    fact("p2.law.combined_p", 8.6e-4, "p", "estimated", claim(STATS_CLAIMS, "L2")[1])
    fact("p2.law.combined_p_uncal_lo", 2.6e-4, "p", "estimated", at(SYN, "perf 2.6e-4 to 3e-4 uncalibrated"))
    fact("p2.endphase.ratio", 0.854, "ratio", "estimated", claim(STATS_CLAIMS, "E1-D56_all")[1])
    fact("p2.endphase.lo", 0.74, "ratio", "estimated", claim(STATS_CLAIMS, "E1-D56_all")[1])
    fact("p2.endphase.hi", 0.977, "ratio", "estimated", claim(STATS_CLAIMS, "E1-D56_all")[1])
    fact("p2.endphase.p", 0.010, "p", "estimated", at(SF, "0.854 (95% CI 0.74–0.98, P = 0.010)"))
    fact("p2.endphase.open", 50, "groups", "assumed", claim(STATS_CLAIMS, "E1-D56_all")[1])
    fact("p2.excess_factor", 1.44, "x", "estimated", at(SYN, "possibly 1.44x larger"))
    fact("p2.excess_factor_cal", 1.383, "x", "estimated", at(CHECK, "calibrated it is 1.383"))
    fact("p2.d5.gap_expected_hits", 8.43, "expected hits", "estimated", at(SYN, "8.43 expected hits' worth"))
    fact("p2.d5.gap_p", 2.2e-4, "p", "estimated", at(SYN, "none found: P = 2.2e-4"))
    fact("p2.d5.gap_p_family", 0.01, "p", "estimated", at(SYN, "~0.01 is fair"))
    fact("p2.d5.gap_min", 50, "min", "measured", at(SF, "D5's 50-minute gap reproduces exactly"))
    for cid, key in [("H2-D2-5080", "d2_5080"), ("H2-D5-5080", "d5_5080"), ("H2-D5-3090", "d5_3090"),
                     ("H2-D4-3090", "d4_3090")]:
        row, s_ = claim(STATS_CLAIMS, cid)
        fact(f"p2.detect.{key}", fnum(row["value"]), "observed/expected", "derived", s_)
        fact(f"p2.detect.{key}_lo", fnum(row["low"]), "observed/expected", "derived", s_)
        fact(f"p2.detect.{key}_hi", fnum(row["high"]), "observed/expected", "derived", s_)
        fact(f"p2.detect.{key}_n", int(row["n"].split()[0]), "matches", "measured", s_)
    for key, v, lo, hi, n_, exp_ in [("d4_5080", 0.994, 0.892, 1.104, 345, 347.2),
                                     ("d4_5090", 0.973, 0.814, 1.154, 132, 135.6)]:
        s_ = at(SF, f"| D4 | RTX {key[-4:]} | shoup, plain | {n_} |")
        fact(f"p2.detect.{key}", v, "observed/expected", "derived", s_)
        fact(f"p2.detect.{key}_lo", lo, "observed/expected", "derived", s_)
        fact(f"p2.detect.{key}_hi", hi, "observed/expected", "derived", s_)
        fact(f"p2.detect.{key}_n", n_, "matches", "measured", s_)
        fact(f"p2.detect.{key}_exp", exp_, "matches", "derived", s_)
    for key, exp_ in [("d2_5080", 919.9), ("d4_3090", 456.5), ("d5_3090", 468.8), ("d5_5080", 443.8)]:
        fact(f"p2.detect.{key}_exp", exp_, "matches", "derived", at(SF, f"| {exp_} |"))
    row, s_ = claim(STATS_CLAIMS, "H1")
    fact("p2.detect.pooled", fnum(row["value"]), "observed/expected", "derived", s_)
    fact("p2.detect.pooled_lo", fnum(row["low"]), "observed/expected", "derived", s_)
    fact("p2.detect.pooled_hi", fnum(row["high"]), "observed/expected", "derived", s_)

    # ---- vendors: Salad
    fact("p2.salad.offers_per_search_old", 4, "offers", "measured", at(VS, "`MAX_OFFERS_PER_CLASS = 4`"))
    fact("p2.salad.search_interval_s", 120, "s", "assumed", at(VS, "`OFFER_REFRESH_S = 120`"))
    fact("p2.salad.scale_rent_min", 14.5, "min", "measured", at(VS, "So 32 machines took 8 searches, about 14.5 minutes."))
    fact("p2.salad.scale_machines", 32, "machines", "measured", at(VS, "So 32 machines took 8 searches, about 14.5 minutes."))
    fact("p2.salad.estimate_share", 0.5, "fraction", "assumed", at(VS, "`ESTIMATE_SHARE = 0.5`"))
    fact("p2.salad.max_offers", 32, "offers", "assumed", at(VS, "This is capped at `MAX_OFFERS_PER_CLASS = 32`"))
    fact("p2.salad.stall_s", 180, "s", "assumed", at(VS, "`ALLOCATE_STALL_S = 180`"))
    fact("p2.salad.hold_s", 600, "s", "assumed", at(VS, "`CLASS_HOLD_S = 600`"))
    fact("p2.salad.spacing_s", 0.30, "s", "assumed", at(VS, "`SALAD_TRAITS.min_interval_s` is now 0.30"))
    fact("p2.salad.spacing_old_s", 0.25, "s", "assumed", at(VS, "`SALAD_TRAITS.min_interval_s` is now 0.30"))
    fact("p2.salad.rate_limit", 240, "requests/min", "assumed", at(VS, "0.25 s is exactly Salad's 240 requests/min"))
    fact("p2.salad.uv_version", "0.11.8", "version", "assumed", at(VS, "`UV_VERSION = \"0.11.8\"`"))
    fact("p2.salad.first_assign_tick_s", 30, "s", "assumed", at(VS, "a scheduled 30 s tick"))
    fact("p2.salad.handoff_poll_s", 5, "s", "assumed", at(VS, "The 5 s result poll now also reads"))
    fact("p2.salad.first_assign_all_tick", 110, "assignments", "measured", at(VS, "All 110 first assignments"))
    fact("p2.salad.check_available", 67, "machines", "measured", at(VS, "first search read 67 RTX 5080 available"))
    fact("p2.salad.check_quota_left", 43, "replicas", "measured", at(VS, "with 43 quota"))
    fact("p2.salad.check_offers", 32, "offers", "measured", at(VS, "left, giving 32 offers"))
    fact("p2.salad.check_rented", 8, "machines", "measured", at(VS, "all **8 rents were decided in the first tick**"))
    fact("p2.salad.check_ready_lo", 60, "s", "measured", at(VS, "seven were ready 60-103 s after the rent"))
    fact("p2.salad.check_ready_hi", 103, "s", "measured", at(VS, "seven were ready 60-103 s after the rent"))
    fact("p2.salad.boot_container", 32, "s", "measured", at(VS, "| rent -> container start (provider: place, pull, start) | 35 | 7 | 32 (28-62) |"))
    fact("p2.salad.boot_container_lo", 28, "s", "measured", at(VS, "| 32 (28-62) |"))
    fact("p2.salad.boot_container_hi", 62, "s", "measured", at(VS, "| 32 (28-62) |"))
    fact("p2.salad.boot_worker", 13, "s", "measured", at(VS, "| +13 (12-17) |"))
    fact("p2.salad.boot_uv_old", 9, "s", "measured", at(VS, "| +9 (8-11); now about 3 |"))
    fact("p2.salad.boot_uv_new", 3, "s", "measured", at(VS, "| +9 (8-11); now about 3 |"))
    fact("p2.salad.boot_sync", 5, "s", "measured", at(VS, "| +5 (3-21) |"))
    fact("p2.salad.boot_ready", 78, "s", "measured", at(VS, "| rent -> seen ready by the loop | 70 | 51 | 78 (60-103) |"))
    fact("p2.vast.boot_ready_check", 70, "s", "measured", at(VS, "| rent -> seen ready by the loop | 70 | 51 | 78 (60-103) |"))
    fact("p2.runpod.boot_ready_check", 51, "s", "measured", at(VS, "| rent -> seen ready by the loop | 70 | 51 | 78 (60-103) |"))
    fact("p2.salad.boot_ready_before", 90, "s", "measured", at(VS, "| 101 (80-161; 30-852) | 60, 150 | 90 (62-101; 60-330) |"))
    fact("p2.vast.boot_ready_before", 101, "s", "measured", at(VS, "| 101 (80-161; 30-852) | 60, 150 | 90 (62-101; 60-330) |"))
    fact("p2.salad.boot_create_running", 15, "s", "measured", at(VS, "- create -> instance `running`: 15 s;"))
    fact("p2.salad.fix_check_handoff_s", 110, "s", "measured", at(VS, "The first task came by hand-off at 110 s."))
    fact("p2.salad.uv_fix_check_s", 6, "s", "measured", at(VS, "uv +66 s (6 s,"))
    fact("p2.salad.bootfix_retry_min", 16, "min", "measured", at(WT + "/measure/CLAUDE.md", "retried its fetch for 16 min"))
    fact("p2.salad.checkrun_boot_min", 18.6, "min", "measured", at(BF, "after an 18.6-minute check run"))
    fact("p2.salad.cmd_limit_bytes", 1000, "bytes", "assumed", at(BF, "It fits Salad's 1,000-byte argument limit"))
    fact("p2.salad.apt_timeout_s", 300, "s", "assumed", at(BF, "under a 300 s timeout"))
    fact("p2.salad.supply_5080", 73, "machines", "measured", at(PG, "5080 73 @ $0.15"))
    fact("p2.salad.supply_3090", 52, "machines", "measured", at(PG, "3090 52 @ $0.09"))
    fact("p2.salad.supply_5090", 6, "machines", "measured", at(PG, "5090 6 @ $0.25"))
    fact("p2.salad.supply_4090", 1, "machines", "measured", at(PG, "4090 1 @ $0.16"))
    fact("p2.salad.quota_left", 45, "replicas", "measured", at(PG, "quota 45 left"))
    fact("p2.salad.price_5080", 0.15, "$/h", "assumed", at(PG, "5080 73 @ $0.15"))
    fact("p2.salad.price_3090", 0.09, "$/h", "assumed", at(PG, "3090 52 @ $0.09"))
    fact("p2.salad.price_5090", 0.25, "$/h", "assumed", at(PG, "5090 6 @ $0.25"))
    fact("p2.salad.price_4090", 0.16, "$/h", "assumed", at(PG, "4090 1 @ $0.16"))
    fact("p2.salad.probe_unplaced", 2, "launches", "measured", at(HWP, "2 of 8 Salad launches never got a host"))
    fact("p2.salad.probe_launches", 8, "launches", "measured", at(HWP, "2 of 8 Salad launches never got a host"))
    fact("p2.salad.probe_unplaced_min", 21, "min", "measured", at(HWP, "sat in `booting` for 21 min"))
    fact("p2.salad.3090_unstable", 3, "boxes", "measured", at(PR, "All three Salad 3090 probe boxes had slow"))
    fact("p2.salad.3090_slow_lo", 3, "x", "measured", at(PR, "All three Salad 3090 probe boxes had slow"))
    fact("p2.salad.3090_slow_hi", 10, "x", "measured", at(PR, "All three Salad 3090 probe boxes had slow"))
    fact("p2.salad.restarts_d5_in", 5, "re-runs", "measured", at(BF, "five of D5's seven re-runs began within 02:37–02:39 UTC"))
    fact("p2.salad.restarts_d5_of", 7, "re-runs", "measured", at(BF, "five of D5's seven re-runs began within 02:37–02:39 UTC"))
    d64i = {x["option"]: x for x in read_csv(PERF + "/d64_inputs.csv")}
    x3 = d64i["Salad RTX 3090, shoup+pipe_csb_fence (D5)"]
    x5 = d64i["Salad RTX 5080, shoup+pipe (D5)"]
    xv = d64i["Vast RTX 5080, shoup+plain (D2)"]
    s3 = csrc(PERF + "/d64_inputs.csv", option="Salad RTX 3090, shoup+pipe_csb_fence (D5)")
    s5 = csrc(PERF + "/d64_inputs.csv", option="Salad RTX 5080, shoup+pipe (D5)")
    sv = csrc(PERF + "/d64_inputs.csv", option="Vast RTX 5080, shoup+plain (D2)")
    fact("p2.churn.3090_rate", fnum(x3["end_rate_per_h"]), "ends per machine-hour", "estimated", s3)
    fact("p2.churn.3090_lo", fnum(x3["end_rate_lo95"]), "ends per machine-hour", "estimated", s3)
    fact("p2.churn.3090_hi", fnum(x3["end_rate_hi95"]), "ends per machine-hour", "estimated", s3)
    fact("p2.churn.3090_n", int(x3["involuntary_ends"]), "ends", "measured", s3)
    fact("p2.churn.3090_h", fnum(x3["exposure_machine_h"]), "machine-h", "measured", s3)
    fact("p2.churn.3090_life_h", fnum(x3["mean_life_h"]), "h", "estimated", s3)
    fact("p2.churn.5080_rate", fnum(x5["end_rate_per_h"]), "ends per machine-hour", "estimated", s5)
    fact("p2.churn.5080_lo", fnum(x5["end_rate_lo95"]), "ends per machine-hour", "estimated", s5)
    fact("p2.churn.5080_hi", fnum(x5["end_rate_hi95"]), "ends per machine-hour", "estimated", s5)
    fact("p2.churn.5080_n", int(x5["involuntary_ends"]), "ends", "measured", s5)
    fact("p2.churn.5080_h", fnum(x5["exposure_machine_h"]), "machine-h", "measured", s5)
    fact("p2.churn.5080_life_h", fnum(x5["mean_life_h"]), "h", "estimated", s5)
    fact("p2.churn.ratio", fnum(x3["end_rate_per_h"]) / fnum(x5["end_rate_per_h"]), "x", "derived", s3 + "; " + s5)
    fact("p2.vast.d2_p_dead", fnum(xv["p_dead"]), "fraction", "measured", sv)
    fact("p2.vast.d2_rents", int(xv["rents"]), "rents", "measured", sv)
    fact("p2.vast.d2_dead", int(xv["dead_launches"]), "rents", "measured", sv)
    fact("p2.salad.dead_5080", int(x5["dead_launches"]), "rents", "measured", s5)
    fact("p2.salad.rents_5080", int(x5["rents"]), "rents", "measured", s5)
    fact("p2.salad.rents_3090", int(x3["rents"]), "rents", "measured", s3)
    fact("p2.boot.allowance_s", 1200, "s", "assumed", "fleet_spec.json boot_allowance_s (D1-D5)")

    # boot medians from machines.csv
    mc = read_csv(PERF + "/machines.csv")
    for lab in ["D1", "D2", "D3", "D4", "D5"]:
        for prov in ["salad", "vast"]:
            b = sorted(fnum(x["boot_s"]) for x in mc if x["run"] == lab and x["provider"] == prov and x["ready_utc"])
            if not b:
                continue
            med = b[len(b) // 2] if len(b) % 2 else (b[len(b) // 2 - 1] + b[len(b) // 2]) / 2
            s_ = short(PERF + "/machines.csv") + f" run={lab} provider={prov}, ready machines"
            fact(f"p2.boot.{lab.lower()}_{prov}_med", med, "s", "measured", s_)
            fact(f"p2.boot.{lab.lower()}_{prov}_max", b[-1], "s", "measured", s_)
            fact(f"p2.boot.{lab.lower()}_{prov}_min", b[0], "s", "measured", s_)
            fact(f"p2.boot.{lab.lower()}_{prov}_n", len(b), "machines", "measured", s_)

    # ---- vendors: Vast
    fact("p2.vast.unverified_extra", 104, "offers", "measured", at(VV, "+104 offers (+62 %)"))
    fact("p2.vast.unverified_pct", 62, "%", "measured", at(VV, "+104 offers (+62 %)"))
    fact("p2.vast.offers_base", 169, "offers", "measured", at(VV, "| baseline (fleet query) |"))
    fact("p2.vast.offers_unverified", 273, "offers", "measured", at(VV, "**273 (+62 %)**"))
    fact("p2.vast.5080_verified", 18, "offers", "measured", at(VV, "5080 18 -> 32"))
    fact("p2.vast.5080_any", 32, "offers", "measured", at(VV, "5080 18 -> 32"))
    fact("p2.vast.5090_verified", 50, "offers", "measured", at(VV, "5090 50 -> 85"))
    fact("p2.vast.5090_any", 85, "offers", "measured", at(VV, "5090 50 -> 85"))
    fact("p2.vast.3090_verified", 38, "offers", "measured", at(VV, "3090 38 -> 65"))
    fact("p2.vast.3090_any", 65, "offers", "measured", at(VV, "3090 38 -> 65"))
    fact("p2.vast.4090_verified", 48, "offers", "measured", at(VV, "4090 48 -> 72"))
    fact("p2.vast.4090_any", 72, "offers", "measured", at(VV, "4090 48 -> 72"))
    fact("p2.vast.bandwidth_extra_pct", 14, "%", "measured", at(VV, "Bandwidth cap: +23 (+14 %)"))
    fact("p2.vast.bid_saving_lo", 10, "%", "measured", at(VV, "So bids save 10-50 % (median ~28 %)"))
    fact("p2.vast.bid_saving_hi", 50, "%", "measured", at(VV, "So bids save 10-50 % (median ~28 %)"))
    fact("p2.vast.bid_saving_med", 28, "%", "measured", at(VV, "So bids save 10-50 % (median ~28 %)"))
    fact("p2.vast.bid_advert_lo", 50, "%", "assumed", at(VV, "not Vast's advertised 50-80 %"))
    fact("p2.vast.bid_advert_hi", 80, "%", "assumed", at(VV, "not Vast's advertised 50-80 %"))
    fact("p2.vast.bid_extra_supply", 78, "offers", "measured", at(VV, "78 of the 149 bid offers"))
    fact("p2.vast.bid_offers", 149, "offers", "measured", at(VV, "78 of the 149 bid offers"))
    fact("p2.vast.bid_margin", 1.10, "x min_bid", "assumed", at(VV, "bid = `min_bid x 1.10`"))
    fact("p2.vast.bid_max_frac", 0.85, "x on-demand", "assumed", at(VV, "Taken only when that is at most **0.85x**"))
    fact("p2.vast.bid_live_lo", 18, "%", "measured", at(VV, "**18-34 % cheaper, ~25 % on average**"))
    fact("p2.vast.bid_live_hi", 34, "%", "measured", at(VV, "**18-34 % cheaper, ~25 % on average**"))
    fact("p2.vast.bid_live_n", 9, "rentals", "measured", at(PG, "9 bid rentals billed exactly bid+storage"))
    fact("p2.vast.bid_refused", 4, "creates", "measured", at(VV, "4 of 13 (31 %)"))
    fact("p2.vast.bid_creates", 13, "creates", "measured", at(VV, "4 of 13 (31 %)"))
    fact("p2.vast.bid_refused_410", 3, "creates", "measured", at(VV, "`410 Gone` (offer 54090480 twice"))
    fact("p2.vast.preempt_settle_s", 60, "s", "assumed", at(VV, "past its first 60 s"))
    fact("p2.vast.checkA_stop_s", 90, "s", "measured", at(VV, "90 s after it was rented"))
    fact("p2.vast.check_bid_minutes", 25, "bid-machine-minutes", "measured", at(VV, "There was one unprompted stop in roughly 25"))
    fact("p2.vast.d3_preempt_spend", 5, "machines", "measured", at(SP, "5 preempted within ~6 min"))
    fact("p2.vast.d3_preempt_min", 6, "min", "measured", at(SP, "5 preempted within ~6 min"))
    fact("p2.vast.d3_unverified_hosts", 12, "hosts", "measured", at(SP, "12 unverified hosts"))
    fact("p2.vast.d3_ready_lo", 55, "s", "measured", at(SP, "ready 55-231 s"))
    fact("p2.vast.d3_ready_hi", 231, "s", "measured", at(SP, "ready 55-231 s"))
    fact("p2.vast.d3_cut_short_share", 0.35, "fraction", "derived", at(BF, "which is 35% of that run"))
    fact("p2.vast.memo_boots", 262, "boots", "measured", at(VV, "262 Vast boots on 164 hosts"))
    fact("p2.vast.memo_hosts", 164, "hosts", "measured", at(VV, "262 Vast boots on 164 hosts"))
    fact("p2.vast.memo_slow_after_slow", 8, "boots", "measured", at(VV, "**8 of 18** times"))
    fact("p2.vast.memo_after_slow_n", 18, "boots", "measured", at(VV, "**8 of 18** times"))
    fact("p2.vast.memo_slow_after_fast", 1, "boots", "measured", at(VV, "after a fast boot, **1 of 80**"))
    fact("p2.vast.memo_after_fast_n", 80, "boots", "measured", at(VV, "after a fast boot, **1 of 80**"))
    fact("p2.vast.memo_threshold_s", 500, "s", "assumed", at(VV, "I chose 500 s, about 4x the median boot (122 s)"))
    fact("p2.vast.memo_median_boot_s", 122, "s", "measured", at(VV, "I chose 500 s, about 4x the median boot (122 s)"))
    fact("p2.vast.memo_marked_share", 14, "%", "measured", at(VV, "| **500 s** | **14 %** |"))
    fact("p2.vast.memo_ttl_h", 24, "h", "assumed", at(VV, "TTL 24 h, one boot is enough"))
    fact("p2.vast.memo_410_min", 30, "min", "assumed", at(VV, "TTL 30 min, recorded when a create is"))
    fact("p2.vast.floor_inet", 500, "Mb/s", "assumed", at(VV, "The best one (inet_down >="))
    fact("p2.vast.floor_slow_before", 16, "%", "measured", at(VV, "takes slow boots from 16 % to 12 %"))
    fact("p2.vast.floor_slow_after", 12, "%", "measured", at(VV, "takes slow boots from 16 % to 12 %"))
    fact("p2.vast.floor_supply_lost", 24, "%", "measured", at(VV, "| inet_down >= 500 | 24 % |"))
    fact("p2.vast.checkD_offers", 30, "offers", "measured", at(PG, "30 offers vs 18-19 verified-only"))
    fact("p2.vast.checkD_verified_lo", 18, "offers", "measured", at(PG, "30 offers vs 18-19 verified-only"))
    fact("p2.vast.checkD_verified_hi", 19, "offers", "measured", at(PG, "30 offers vs 18-19 verified-only"))
    fact("p2.vast.api_spacing_s", 2, "s", "assumed", at(PL, "Vast API calls at least 2 s apart"))
    fact("p2.vast.d2_dph_med", fnum(row_of(PERF + "/card_value.csv", run="D2", provider="vast", card="RTX 5080")["dph_median"]),
         "$/h", "measured", csrc(PERF + "/card_value.csv", run="D2", provider="vast", card="RTX 5080"))
    fact("p2.vast.d2_dph_min", fnum(row_of(PERF + "/card_value.csv", run="D2", provider="vast", card="RTX 5080")["dph_min"]),
         "$/h", "measured", csrc(PERF + "/card_value.csv", run="D2", provider="vast", card="RTX 5080"))
    fact("p2.vast.d2_dph_max", fnum(row_of(PERF + "/card_value.csv", run="D2", provider="vast", card="RTX 5080")["dph_max"]),
         "$/h", "measured", csrc(PERF + "/card_value.csv", run="D2", provider="vast", card="RTX 5080"))
    fact("p2.vast_over_salad_lo", 1.3, "x", "derived", at(SYN, "Vast is 1.3-1.7x dearer than Salad"))
    fact("p2.vast_over_salad_hi", 1.7, "x", "derived", at(SYN, "Vast is 1.3-1.7x dearer than Salad"))
    fact("p2.vast_over_salad_report_lo", 1.5, "x", "derived", at(PR, "Salad batch is 1.5-1.9x better per $"))
    fact("p2.vast_over_salad_report_hi", 1.9, "x", "derived", at(PR, "Salad batch is 1.5-1.9x better per $"))
    fact("p2.vast_over_salad_d2_intask", 1.44, "x", "derived", at(PF, "Live 5080: 1.44x (D2 in-task)"))
    fact("p2.vast_over_salad_d2_tail", 1.34, "x", "derived", at(PF, "1.34x (D2 with tails)"))

    # ---- RunPod
    fact("p2.runpod.cap_gpus", 8, "GPUs", "measured", at(VR, "**8 GPUs on the $0 tier**"))
    fact("p2.runpod.tier1_usd", 250, "$/month", "assumed", at(VR, "$250/month = 16 GPUs"))
    fact("p2.runpod.tier1_gpus", 16, "GPUs", "assumed", at(VR, "$250/month = 16 GPUs"))
    fact("p2.runpod.tier2_usd", 750, "$/month", "assumed", at(VR, "$750/month = 48 GPUs"))
    fact("p2.runpod.tier2_gpus", 48, "GPUs", "assumed", at(VR, "$750/month = 48 GPUs"))
    fact("p2.runpod.price_5080_lo", 0.38, "$/h", "measured", at(PR, "Its RTX 5080 costs $0.38-0.39/h"))
    fact("p2.runpod.price_5080_hi", 0.39, "$/h", "measured", at(PR, "Its RTX 5080 costs $0.38-0.39/h"))

    # ---- kernels
    fact("p2.k.mul_share", 87, "%", "measured", at(KR, "so the multiply is ~87%, SHA-1 ~13%"))
    fact("p2.k.sha_share", 13, "%", "measured", at(KR, "so the multiply is ~87%, SHA-1 ~13%"))
    fact("p2.k.lookup_share_hi", 2, "%", "measured", at(KR, "lookup and launch overhead ~0-2%"))
    fact("p2.k.shoup_mads", 6240, "wide multiply-adds", "derived", at(KR, "About 6,240 wide multiply-adds against eo's 8,128"))
    fact("p2.k.eo_mads", 8128, "wide multiply-adds", "derived", at(KR, "About 6,240 wide multiply-adds against eo's 8,128"))
    fact("p2.k.shoup_mads_cut", 1 - 6240 / 8128, "fraction", "derived", "1 - 6,240/8,128 (" + at(KR, "About 6,240 wide multiply-adds") + ")")
    fact("p2.k.plan_saving", 25, "%", "projected", at(PL, "this saves about 25%"))
    fact("p2.k.phase1_estimate", 0, "%", "projected", at(PA, "the saving is ~0% because it still needs ~2 n^2"))
    fact("p2.k.shoupf_5080", 0.043, "G tries/s", "measured", at(KR, "0.043 G/s on the 5080"))
    fact("p2.k.shoup_spill_5080", 0.046, "G tries/s", "measured", at(SP, "shoup correct but 0.046 G/s"))
    fact("p2.k.vote_rare", 25, "log2 (1 in 2^25)", "derived", at(KR, "(about 1 in 2^25)"))
    fact("p2.k.hang_usd", 0.23, "$", "derived", at(BF, "Two shoup probes never finished | $0.23"))
    for comp, card, key in [("eo vs mont32", "RTX 3090", "eo_mont32_3090"), ("eo vs mont32", "RTX 4080", "eo_mont32_4080"),
                            ("eo vs mont32", "RTX 4090", "eo_mont32_4090"), ("eo vs mont32", "RTX 5080", "eo_mont32_5080"),
                            ("eo vs mont32", "RTX 5090", "eo_mont32_5090"),
                            ("shoup vs eo", "RTX 3090", "shoup_eo_3090"), ("shoup vs eo", "RTX 4080", "shoup_eo_4080"),
                            ("shoup vs eo", "RTX 4090", "shoup_eo_4090"), ("shoup vs eo", "RTX 5080", "shoup_eo_5080"),
                            ("shoup vs eo", "RTX 5090", "shoup_eo_5090"),
                            ("eo16 vs eo", "RTX 3090", "eo16_eo_3090"), ("eo16 vs eo", "RTX 5080", "eo16_eo_5080"),
                            ("shoup+pipe vs shoup+plain", "RTX 3090", "pipe_3090"),
                            ("shoup+pipe vs shoup+plain", "RTX 4090", "pipe_4090"),
                            ("shoup+pipe vs shoup+plain", "RTX 5080", "pipe_5080"),
                            ("shoup+csb vs shoup+plain", "RTX 3090", "csb_3090"),
                            ("shoup+pipe_csb_fence vs shoup+plain", "RTX 3090", "pcf_3090"),
                            ("shoup+pipe_csb_fence vs shoup+plain", "RTX 4090", "pcf_4090"),
                            ("shoup+pipe_fence vs shoup+plain", "RTX 4090", "pf_4090"),
                            ("shoup+pipe_fence vs shoup+plain", "RTX 3090", "pf_3090"),
                            ("shoup+pipe_csb_fence vs eo+plain (3090 old->new auto)", "RTX 3090", "auto_3090"),
                            ("shoup+no_lookup vs shoup+plain (key-check cost)", "RTX 3090", "nolookup_shoup_3090"),
                            ("shoup+no_lookup vs shoup+plain (key-check cost)", "RTX 4090", "nolookup_shoup_4090"),
                            ("shoup+no_lookup vs shoup+plain (key-check cost)", "RTX 5080", "nolookup_shoup_5080"),
                            ("eo+no_lookup vs eo+plain (key-check cost)", "RTX 5080", "nolookup_eo_5080"),
                            ("eo+no_lookup vs eo+plain (key-check cost)", "RTX 4090", "nolookup_eo_4090"),
                            ("shoupl vs shoup", "RTX 3090", "shoupl_3090")]:
        x = row_of(PERF + "/kernel_gains.csv", comparison=comp, card=card)
        s_ = csrc(PERF + "/kernel_gains.csv", comparison=comp, card=card)
        fact(f"p2.kg.{key}", (fnum(x["ratio_median"]) - 1) * 100, "% gain", "derived", s_ + " gain_pct_median")
        fact(f"p2.kg.{key}_lo", (fnum(x["ratio_min"]) - 1) * 100, "% gain", "derived", s_ + " ratio_min")
        fact(f"p2.kg.{key}_hi", (fnum(x["ratio_max"]) - 1) * 100, "% gain", "derived", s_ + " ratio_max")
        fact(f"p2.kg.{key}_boxes", int(x["n_boxes"]), "boxes", "measured", s_)
        fact(f"p2.kg.{key}_probes", int(x["n_probes"]), "probes", "measured", s_)
        fact(f"p2.kg.{key}_ratio", fnum(x["ratio_median"]), "x", "derived", s_)
    fact("p2.kg.eo_mont32_box_lo", 25.5, "%", "derived", at(CHECK, "per box 25.5-44.7%"))
    fact("p2.kg.eo_mont32_box_hi", 44.7, "%", "derived", at(CHECK, "per box 25.5-44.7%"))
    fact("p2.kg.csb_cost_4090", 25, "%", "measured", at(PR, "costs the 4090 25%"))
    fact("p2.kg.any_pair_lo", 0.46, "G tries/s", "measured", at(PR, "gets the 3090 only to 0.46-0.48"))
    fact("p2.kg.any_pair_hi", 0.48, "G tries/s", "measured", at(PR, "gets the 3090 only to 0.46-0.48"))
    fact("p2.kg.lookup_probes", 8, "probes", "measured", at(PR, "8 probes, $0.64"))
    fact("p2.kg.fence_loads", 7, "loads", "derived", at(PR, "so about 7 loads in one 512-byte stretch"))
    fact("p2.kg.search_loads", 22, "loads", "derived", at(PR, "The exact search is 22 dependent loads"))
    fact("p2.kg.extra_instr", 1150, "instructions", "derived", at(PR, "about 1,150 extra instructions per step"))
    fact("p2.kg.bitmap_mb", 32, "MB", "derived", at(PR, "The bitmap is 32 MB, not 16"))
    fact("p2.kg.bitmap_guess_mb", 16, "MB", "assumed", at(PR, "The bitmap is 32 MB, not 16"))
    fact("p2.kg.l2_3090_mb", 6, "MB", "measured", at(PR, "On the 3090 (6 MB L2)"))
    fact("p2.kg.l2_4090_mb", 72, "MB", "measured", at(PR, "whose 72 MB L2 holds the bitmap"))
    fact("p2.kg.fence_index_kb", 256, "KB", "derived", at(PR, "a 256 KB index"))
    fact("p2.kg.keycheck_cost_3090", 44, "%", "measured", at(PR, "the key check was costing shoup 44% on the RTX 3090"))
    fact("p2.kg.keycheck_cost_new_lo", 4, "%", "measured", at(PR, "and 4-12% on newer cards"))
    fact("p2.kg.keycheck_cost_new_hi", 12, "%", "measured", at(PR, "and 4-12% on newer cards"))
    fact("p2.kg.keycheck_eo_3090", 1, "%", "measured", at(PR, "The same check costs eo only about 1%"))
    fact("p2.kg.old_3090", 0.395, "G tries/s", "measured", at(PR, "| RTX 3090 | eo 0.395 |"))
    fact("p2.kg.new_3090", 0.585, "G tries/s", "measured", at(PR, "| RTX 3090 | eo 0.395 |"))
    fact("p2.kg.nolookup_3090", 0.584, "G tries/s", "measured", at(PR, "| RTX 3090 | eo 0.395 |"))
    fact("p2.kg.old_4090", 1.156, "G tries/s", "measured", at(PR, "| RTX 4090 | shoup 1.156 |"))
    fact("p2.kg.new_4090", 1.347, "G tries/s", "measured", at(PR, "| RTX 4090 | shoup 1.156 |"))
    fact("p2.kg.old_5080", 0.807, "G tries/s", "measured", at(PR, "| RTX 5080 | shoup 0.807 |"))
    fact("p2.kg.new_5080", 0.845, "G tries/s", "measured", at(PR, "| RTX 5080 | shoup 0.807 |"))
    fact("p2.kg.gain_new_3090", 48, "%", "measured", at(PR, "**+48%**"))
    fact("p2.kg.gain_new_4090", 16.5, "%", "measured", at(PR, "**+16.5%**"))
    fact("p2.kg.gain_new_5080", 4.7, "%", "measured", at(PR, "**+4.7%**"))
    fact("p2.kg.drift_box", 17, "%", "measured", at(PF, "changed speed by 17% between two repeats"))
    fact("p2.kg.repeat_lo", 0.04, "%", "measured", at(PF, "Back-to-back repeats on one box agree to 0.04-0.9%"))
    fact("p2.kg.repeat_hi", 0.9, "%", "measured", at(PF, "Back-to-back repeats on one box agree to 0.04-0.9%"))
    fact("p2.kg.box_cv", 2.7, "%", "measured", at(PF, "by a 2.7% coefficient of variation"))
    fact("p2.kg.box_cv_4090", 6, "%", "measured", at(PF, "up to 6% (4090, 3 boxes)"))
    fact("p2.kg.box_cv_5090", 15, "%", "measured", at(PF, "For the 5090 the figure is 15%"))
    fact("p2.kg.tensor_lo", 0.8, "x", "projected", at(PR, "Expected result: somewhere between 0.8x and 1.3x"))
    fact("p2.kg.tensor_hi", 1.3, "x", "projected", at(PR, "Expected result: somewhere between 0.8x and 1.3x"))
    fact("p2.kg.tensor_work", 1.6, "x", "projected", at(PR, "needs about 1.6x more work"))
    fact("p2.kg.tensor_width", 16, "x", "derived", at(PR, "once the 16x wider operands are counted"))
    fact("p2.kg.mul_only_gap_lo", 25, "%", "measured", at(KR, "the full step is 25-30% below mul_only on shoup"))
    fact("p2.kg.mul_only_gap_hi", 30, "%", "measured", at(KR, "the full step is 25-30% below mul_only on shoup"))
    fact("p2.kg.probe_spend_shoup", 0.90, "$", "derived", at(KR, "~$0.90 in total"))
    fact("p2.kg.correct_cases", 1.8, "million", "measured", at(PG, "~1.8M random/structured"))
    fact("p2.kg.correct_worst", 20000, "cases", "measured", at(PG, "~20k constructed worst cases"))
    fact("p2.kg.gpu_cpu_comparisons", 309, "comparisons", "measured", claim(STATS_CLAIMS, "C4")[1])
    fact("p2.kg.gpu_cpu_models", 10, "card models", "measured", at(SYN, "GPU = CPU in 309 comparisons on 10 card"))
    fact("p2.kg.gpu_cpu_lookup", 117, "comparisons", "measured", at(SF, "117 comparisons under lookup schedules"))
    fact("p2.kg.check1_D", 16, "bits", "assumed", at(SF, "Every check runs at D=16 on 8 groups of 16 keys"))
    fact("p2.kg.check1_keys", 128, "keys", "assumed", at(SYN, "only on a 128-key D=16 table"))
    fact("p2.kg.check1_sm_limit", 96, "SMs", "measured", at(HWP, "up to about 96 SMs"))
    fact("p2.kg.inTask_over_autotune_lo", 0.77, "x", "measured", at(CHECK, "in-task 0.77-0.90 of the start-up benchmark"))
    fact("p2.kg.inTask_over_autotune_hi", 0.90, "x", "measured", at(CHECK, "in-task 0.77-0.90 of the start-up benchmark"))
    fact("p2.kg.probe_above_lo", 11, "%", "derived", at(CHECK, "11-31% above"))
    fact("p2.kg.probe_above_hi", 31, "%", "derived", at(CHECK, "11-31% above"))
    fact("p2.kg.task_epoch_drift", 0.2, "%", "measured", at(PF, "agree to within 0.2%"))
    for (fr, to, prov, card, key) in [("P1-D56", "D2", "salad", "RTX 5080", "salad5080_shoup"),
                                      ("P1-D56", "D2", "vast", "RTX 5080", "vast5080_shoup"),
                                      ("D2", "D4", "salad", "RTX 5080", "salad5080_same"),
                                      ("D4", "D5", "salad", "RTX 5080", "salad5080_pipe"),
                                      ("D4", "D5", "salad", "RTX 3090", "salad3090_new")]:
        x = [y for y in read_csv(PERF + "/live_rate_changes.csv") if y["from_run"] == fr and y["to_run"] == to
             and y["provider"] == prov and y["card"] == card][0]
        s_ = short(PERF + "/live_rate_changes.csv") + f" row {fr}->{to} {prov} {card}"
        fact(f"p2.live.{key}", fnum(x["ratio"]), "x", "derived", s_)
        fact(f"p2.live.{key}_lo", fnum(x["ratio_lo95"]), "x", "derived", s_)
        fact(f"p2.live.{key}_hi", fnum(x["ratio_hi95"]), "x", "derived", s_)
        fact(f"p2.live.{key}_n_from", int(x["n_from"]), "machines", "measured", s_)
        fact(f"p2.live.{key}_n_to", int(x["n_to"]), "machines", "measured", s_)
        fact(f"p2.live.{key}_from", fnum(x["median_from_G"]), "G tries/s", "measured", s_)
        fact(f"p2.live.{key}_to", fnum(x["median_to_G"]), "G tries/s", "measured", s_)
        fact(f"p2.live.{key}_log2_from", l2(fnum(x["median_from_G"]) * 1e9), "log2 tries/s", "derived", s_)
        fact(f"p2.live.{key}_log2_to", l2(fnum(x["median_to_G"]) * 1e9), "log2 tries/s", "derived", s_)
    fact("p2.live.report_5080_gain", 1.17, "x", "derived", at(PF, "a ratio of 1.17 [1.08, 1.26]"))

    # kernel rate table facts (probe medians, log2)
    for row in datasets["p2_kernel_rates"]["rows"]:
        card, ver, lab, lg, lglo, lghi, g, n_, v_ = row
        key = f"p2.kr.{card.replace('RTX ', '')}_v{ver}"
        s_ = short(PERF + "/kernel_rates_by_card.csv") + f" {card} {lab}"
        fact(key, g, "G tries/s", "measured", s_)
        fact(key + "_log2", lg, "log2 tries/s", "derived", s_)
        fact(key + "_n", n_, "boxes", "measured", s_)
        if n_ > 1:  # P2-T17's range over boxes
            fact(key + "_log2_lo", lglo, "log2 tries/s", "derived", s_ + " (min over boxes)")
            fact(key + "_log2_hi", lghi, "log2 tries/s", "derived", s_ + " (max over boxes)")
    # probe price facts
    for row in datasets["p2_probe_price"]["rows"]:
        lab, usd40, vend, card, dph, g, lg, prun = row
        key = f"p2.pp.{card.replace('RTX ', '').replace(' ', '').lower()}_{vend.lower()}"
        s_ = short(PERF + "/kernel_probe_rates.csv") + f" probe_run={prun} eo plain full"
        fact(key + "_usd40", usd40, "$ per 2^40 tries", "derived", s_ + "; dph / rate x 2^40/3600")
        fact(key + "_dph", dph, "$/h", "measured" if vend == "Vast" else "assumed", s_)
        fact(key + "_G", g, "G tries/s", "measured", s_)
        fact(key + "_log2", lg, "log2 tries/s", "derived", s_)
    # desk estimate vs probe
    for card, est, s_ in [("4090", 0.94, "| RTX 4090 | sm_89 | 128 | 2.520 | 0.94 (est.) | Ada |"),
                          ("5090", 1.30, "| RTX 5090 | sm_120 | 170 | 2.407 | 1.30 (est.) | Blackwell |"),
                          ("3090", 0.40, "| RTX 3090 | sm_86 | 82 | 1.695 | 0.40 (est.) | Ada |"),
                          ("5070ti", 0.55, "| RTX 5070 Ti | sm_120 | 70 | 2.452 | 0.55 (est.) | Blackwell |"),
                          ("4070tisuper", 0.50, "| RTX 4070 Ti Super | sm_89 | 66 | 2.610 | 0.50 (est.) | Ada |")]:
        fact(f"p2.desk.{card}", est, "G tries/s", "estimated", at(HWR, s_))
    for k_, v_ in [("4090", 1), ("4070ti", -1), ("3080", -10), ("5060ti", -10), ("4070tisuper", -16),
                   ("5090_vast", 8), ("5090_salad", -22), ("5070ti", -47)]:
        fact(f"p2.desk_err.{k_}", v_, "%", "derived", at(HWP, "Against the desk estimates (`hardware-research.md`)"))
    fact("p2.desk_err.band", 15, "%", "derived", at(HWP, "+-15% except where the host clocks differ"))
    fact("p2.desk.salad_4090_tpd", 21.0, "1e12 tries per $", "estimated", at(HWR, "**0.16 -> 21.0**"))
    fact("p2.desk.dc_worse_lo", 2, "x", "estimated", at(PR, "are 2-10x worse per $ by the desk research"))
    fact("p2.desk.dc_worse_hi", 10, "x", "estimated", at(PR, "are 2-10x worse per $ by the desk research"))
    fact("p2.hw.cards_probed", 10, "card x vendor pairs", "measured", at(PR, "Live probes covered 10 card x vendor pairs"))
    fact("p2.hw.models", 7, "card models", "measured", at(HWP, "In the 9 probe runs (7 card models)"))
    fact("p2.hw.5090_gap", 28, "%", "measured", at(HWP, "Vast 5090 gap (28%)"))
    fact("p2.hw.5090_salad_mhz", 2017, "MHz", "measured", at(HWP, "Salad's 5090: smi 2017 MHz"))
    fact("p2.hw.5090_vast_mhz", 2542, "MHz", "measured", at(HWP, "against 2542 on Vast"))

    # card price facts (per 2^40)
    for row in datasets["p2_card_price"]["rows"]:
        lab, basis, v, lo, hi, nr_, nw_, dph = row
        tag = lab.split(" (")[-1].rstrip(")").lower() + "_" + lab.split(",")[0].replace(" ", "_").lower()
        bkey = {"in-task": "intask", "all rented time": "rented", "rented + 1 x assumed tail": "tail1",
                "rented + 2 x assumed tail": "tail2"}[basis]
        s_ = short(PERF + "/card_value.csv") + f" {lab} ({basis}) x 1.0995"
        fact(f"p2.cp.{tag}.{bkey}", v, "$ per 2^40 tries", "derived", s_)
        if lo is not None:
            fact(f"p2.cp.{tag}.{bkey}_lo", lo, "$ per 2^40 tries", "derived", s_)
            fact(f"p2.cp.{tag}.{bkey}_hi", hi, "$ per 2^40 tries", "derived", s_)
        if bkey == "intask":
            fact(f"p2.cp.{tag}.machines", nr_, "machines", "measured", s_)
            fact(f"p2.cp.{tag}.machines_rate", nw_, "machines", "measured", s_)
            fact(f"p2.cp.{tag}.dph", dph, "$/h", "measured", s_)
    for x in read_csv(PERF + "/card_value.csv"):
        if x["run"] not in ("D2", "D4", "D5"):
            continue
        tag = f"{x['run'].lower()}_{x['card'].replace('RTX ', '')}_{x['provider']}"
        s_ = csrc(PERF + "/card_value.csv", run=x["run"], provider=x["provider"], card=x["card"])
        fact(f"p2.rate.{tag}", fnum(x["rate_G_median_over_machines"]), "G tries/s", "measured", s_)
        fact(f"p2.rate.{tag}_lo", fnum(x["rate_G_median_lo95"]), "G tries/s", "measured", s_)
        fact(f"p2.rate.{tag}_hi", fnum(x["rate_G_median_hi95"]), "G tries/s", "measured", s_)
        fact(f"p2.rate.{tag}_log2", l2(fnum(x["rate_G_median_over_machines"]) * 1e9), "log2 tries/s", "derived", s_)
        fact(f"p2.rate.{tag}_log2_lo", l2(fnum(x["rate_G_median_lo95"]) * 1e9), "log2 tries/s", "derived", s_)
        fact(f"p2.rate.{tag}_log2_hi", l2(fnum(x["rate_G_median_hi95"]) * 1e9), "log2 tries/s", "derived", s_)
        fact(f"p2.rate.{tag}_cv", fnum(x["machine_cv"]) * 100, "%", "derived", s_)
        fact(f"p2.rate.{tag}_over_autotune", fnum(x["kernel_over_autotune_median"]), "x", "measured", s_)
        fact(f"p2.rate.{tag}_life_h", fnum(x["life_h_median"]), "h", "measured", s_)
        fact(f"p2.rate.{tag}_n", int(x["machines_with_rate"]), "machines", "measured", s_)
        fact(f"p2.rate.{tag}_tasks", int(x["tasks"]), "tasks", "measured", s_)
    fact("p2.rate.task_cv_max", 0.1, "%", "measured", at(PF, "One machine's tasks differ by less than 0.1%"))
    fact("p2.rate.machine_cv_lo", 4, "%", "measured", at(PF, "machines of one card and vendor differ by 4-12%"))
    fact("p2.rate.machine_cv_hi", 12, "%", "measured", at(PF, "machines of one card and vendor differ by 4-12%"))
    # in-task over the probe median of the same kernel (probe = median over boxes, kernel_rates_by_card)
    kr_ = {(x["card"], x["impl"], x["schedule"]): fnum(x["rate_G_median_over_boxes"])
           for x in read_csv(PERF + "/kernel_rates_by_card.csv")}
    for run, prov, card, impl, sched in [("D2", "salad", "RTX 5080", "shoup", "plain"),
                                         ("D2", "vast", "RTX 5080", "shoup", "plain"),
                                         ("D4", "salad", "RTX 3090", "eo", "plain"),
                                         ("D4", "salad", "RTX 5080", "shoup", "plain"),
                                         ("D4", "salad", "RTX 5090", "shoup", "plain"),
                                         ("D5", "salad", "RTX 3090", "shoup", "pipe_csb_fence"),
                                         ("D5", "salad", "RTX 5080", "shoup", "pipe")]:
        x = row_of(PERF + "/card_value.csv", run=run, provider=prov, card=card)
        pv = kr_[(card, impl, sched)]
        tag = f"{run.lower()}_{card.replace('RTX ', '')}_{prov}"
        s_ = csrc(PERF + "/card_value.csv", run=run, provider=prov, card=card) + "; " + \
            short(PERF + "/kernel_rates_by_card.csv") + f" {card} {impl} {sched}"
        fact(f"p2.vsprobe.{tag}", fnum(x["rate_G_median_over_machines"]) / pv, "x probe", "derived", s_)
        fact(f"p2.vsprobe.{tag}_probe_log2", l2(pv * 1e9), "log2 tries/s", "measured", s_)
    p1 = row_of(PERF + "/run_summary.csv", run="P1-D56")
    s_ = csrc(PERF + "/run_summary.csv", run="P1-D56")
    fact("p2.p1.usd40_machine", fnum(p1["usd_machine_per_1e12_searched"]) * TO40, "$ per 2^40", "derived", s_ + " x 1.0995")
    fact("p2.p1.usd40_accounted", fnum(p1["usd_accounted_per_1e12_searched"]) * TO40, "$ per 2^40", "derived", s_ + " x 1.0995")
    fact("p2.p1d5.machine_fall_pct", 46, "%", "derived", at(CHECK, "headline is right on the machine-$ basis"))
    fact("p2.p1d5.accounted_fall_pct", 30, "%", "derived", at(CHECK, "On the accounted basis it is 30%"))
    fact("p2.desk_err.3090_lo", -2, "%", "derived", at(HWP, "3090 -2%/+1%"))
    fact("p2.desk_err.3090_hi", 1, "%", "derived", at(HWP, "3090 -2%/+1%"))
    fact("p2.lead3090.tail0", 20.5, "%", "derived", at(CHECK, "20.5% (1 - 0.0468182/0.0588899)"))
    fact("p2.lead3090.tail1", 12, "%", "derived", at(CHECK, "20.5% / 11.6% / 3.2%"))
    fact("p2.lead3090.tail2", 3, "%", "derived", at(CHECK, "20.5% / 11.6% / 3.2%"))
    fact("p2.lead3090.tail1_exact", 11.6, "%", "derived", at(CHECK, "20.5% / 11.6% / 3.2%"))
    fact("p2.lead3090.tail2_exact", 3.2, "%", "derived", at(CHECK, "20.5% / 11.6% / 3.2%"))
    fact("p2.report.d4_3090_usd", 0.077, "$ per 1e12", "derived", at(PR, "| RTX 3090 (eo) | 0.326 | 0.09 | 0.077 | 0.103 |"))
    fact("p2.report.probe_5080_tpd", 18.0, "1e12 tries per $", "derived", at(PR, "| RTX 5080 | Salad batch | 0.749 | 0.15 | 18.0 |"))
    fact("p2.report.p1_5080_tpd_intask", 14.5, "1e12 tries per $", "derived", at(PF, "and 14.5e12 in-task in phase 1"))

    # ---- lost hits
    for row in datasets["p2_lost_hits"]["rows"]:
        lab = row[0].lower()
        s_ = short(STATS + "/lost_hits_summary.csv") + f" run={row[0]}; " + short(STATS + "/lost_hits_delay_sim.csv")
        fact(f"p2.lost.{lab}", row[1], "hits", "measured", s_)
        fact(f"p2.lost.{lab}_coarse", row[2], "hits", "measured", short(BUILD + "/lost_hits.out") + f" {row[0]} margin 30 s")
        fact(f"p2.lost.{lab}_reruns", row[3], "re-runs", "measured", s_)
        fact(f"p2.lost.{lab}_max_task", row[4], "hits", "measured", s_)
        fact(f"p2.lost.{lab}_last_group", row[5], "group", "measured", s_)
        fact(f"p2.lost.{lab}_cost_lo_s", row[7], "s", "estimated", s_)
        fact(f"p2.lost.{lab}_cost_hi_s", row[8], "s", "estimated", s_)
        fact(f"p2.lost.{lab}_cost_lo_pct", row[9], "%", "estimated", s_)
        fact(f"p2.lost.{lab}_cost_hi_pct", row[10], "%", "estimated", s_)
    rows_ = datasets["p2_lost_hits"]["rows"]
    fact("p2.lost.total", sum(x[1] for x in rows_), "hits", "measured", short(STATS + "/lost_hits_summary.csv") + " (sum)")
    fact("p2.lost.total_coarse", sum(x[2] for x in rows_), "hits", "measured", short(BUILD + "/lost_hits.out") + " (sum, 30 s)")
    fact("p2.lost.phase2", sum(x[1] for x in rows_ if x[0] != "P1"), "hits", "measured", short(STATS + "/lost_hits_summary.csv") + " D2+D4+D5")
    fact("p2.lost.phase2_coarse", sum(x[2] for x in rows_ if x[0] != "P1"), "hits", "measured", short(BUILD + "/lost_hits.out") + " D2+D4+D5 (30 s)")
    fact("p2.lost.coarse60", 55, "hits", "measured", at(BF, "and 55 with 60 s"))
    fact("p2.lost.realised_s", 0, "s", "derived", claim(STATS_CLAIMS, "B2-D5")[1])
    fact("p2.lost.cost_pct_lo", 0.1, "%", "estimated", at(SYN, "Expected cost by simulation: 0.1-2.8%"))
    fact("p2.lost.cost_pct_hi", 2.8, "%", "estimated", at(SYN, "Expected cost by simulation: 0.1-2.8%"))
    fact("p2.lost.d5_redone", 7.415e12, "tries", "estimated", claim(STATS_CLAIMS, "B3")[1])
    fact("p2.lost.d5_redone_log2", l2(7.415e12), "log2 tries", "derived", claim(STATS_CLAIMS, "B3")[1])
    fact("p2.lost.d5_redone_pct", 3, "%", "estimated", at(SYN, "Re-runs redid ~3% of D5's tries"))
    fact("p2.lost.fix_tests", 7, "tests", "measured", at(PG, "7 new tests failed first"))
    fact("p2.lost.suite", 5618, "tests", "measured", at(PG, "suite 5,618 passed 10 skipped (31 deselected), packaging 5 passed"))
    fact("p2.lost.d2_g588_rank", 1023, "solution", "measured", at(SF, "D2 g588 (1,023rd)"))
    fact("p2.lost.d4_g949_rank", 1021, "solution", "measured", at(SF, "D4 g949 and g671 (1,021st and 1,023rd)"))
    fact("p2.lost.d4_g671_rank", 1023, "solution", "measured", at(SF, "D4 g949 and g671 (1,021st and 1,023rd)"))
    fact("p2.lost.d5_s8", 12, "hits", "measured", at(SF, "D5: 20 (five re-runs, 12 of them from s8)"))
    fact("p2.lost.found_to_judged_lo", 2.99, "s", "measured", short(STATS + "/lost_hits_summary.csv") + " median_found_to_judged_s P1")
    fact("p2.lost.found_to_judged_hi", 4.76, "s", "measured", short(STATS + "/lost_hits_summary.csv") + " median_found_to_judged_s D5")
    fact("p2.lost.hash_ms_lo", 2, "ms", "measured", at(PG, "M2 hashing CPU 2-44 ms per 1000-message outbox"))
    fact("p2.lost.hash_ms_hi", 44, "ms", "measured", at(PG, "M2 hashing CPU 2-44 ms per 1000-message outbox"))
    fact("p2.lost.mem_x", 2.8, "x", "measured", at(PG, "M3 delivered map ~2.8x memory"))
    fact("p2.lost.diff_lines", 27, "lines", "measured", at(PG, "the 27-line diff"))

    # ---- D=64
    for row in datasets["p2_d64"]["rows"]:
        opt = row[0]
        key = {"Salad RTX 3090, shoup+pipe_csb_fence (D5)": "s3090", "Salad RTX 5080, shoup+pipe (D5)": "s5080",
               "Salad RTX 5090, shoup+plain (D4)": "s5090", "Vast RTX 5080, shoup+plain (D2)": "v5080",
               "Salad mix 50 x 3090 + 200 x 5080 (needs a quota raise)": "mix"}[opt]
        s_ = short(PERF + "/d64_estimate.csv" if key != "mix" else PERF + "/d64_mix.csv") + f" option={opt}"
        names = ["intask", "tail0", "tail1", "tail2", "usd", "usd_lo", "usd_hi", "usd_p99", "slots", "days",
                 "days_p05", "days_p95"]
        for nm, v in zip(names, row[1:]):
            if v is None:
                continue
            unit = {"intask": "$ per 2^40", "tail0": "$ per 2^40", "tail1": "$ per 2^40", "tail2": "$ per 2^40",
                    "slots": "machines", "days": "days", "days_p05": "days", "days_p95": "days"}.get(nm, "$")
            fact(f"p2.d64.{key}.{nm}", v, unit, "projected", s_)
        if key != "mix":
            fact(f"p2.d64.{key}.usd_x144", row[5] * 1.44, "$", "projected", s_ + " x 1.44")
    fact("p2.d64.mix_rate_G", 167.941, "G tries/s", "projected", short(PERF + "/d64_mix.csv") + " agg_rate_G")
    fact("p2.d64.mix_log2_rate", l2(167.941e9), "log2 tries/s", "projected", short(PERF + "/d64_mix.csv") + " agg_rate_G")
    fact("p2.d64.mix_3090", 50, "machines", "assumed", short(PERF + "/d64_mix.csv"))
    fact("p2.d64.mix_5080", 200, "machines", "assumed", short(PERF + "/d64_mix.csv"))
    for card, usd, ch, s_ in [("3090", 1670, 18500, "| **RTX 3090 (Salad), new kernel** | 0.551 (D5, 67 tasks) | 0.09 | **0.045** | **1,670** | 18,500 |"),
                              ("5080", 2110, 14000, "| RTX 5080 (Salad), new kernel | 0.726 (D5, 108 tasks) | 0.15 | 0.057 | 2,110 | 14,000 |"),
                              ("5090", 2160, 8600, "| RTX 5090 (Salad) | 1.179 (D4, old kernel) | 0.25 | 0.059 | 2,160 | 8,600 |"),
                              ("v5080", 3050, 14500, "| RTX 5080 (Vast bids) | 0.703 (D2, old kernel) | ~0.21 | 0.083 | 3,050 | 14,500 |"),
                              ("3090old", 2820, 31300, "| RTX 3090 (Salad), old kernel | 0.326 (D4) | 0.09 | 0.077 | 2,820 | 31,300 |")]:
        fact(f"p2.d64r.{card}.usd", usd, "$", "projected", at(PR, s_))
        fact(f"p2.d64r.{card}.card_h", ch, "card-hours", "projected", at(PR, s_))
    fact("p2.d64r.vast_dph", 0.21, "$/h", "assumed", at(PR, "| RTX 5080 (Vast bids) | 0.703 (D2, old kernel) | ~0.21 |"))
    fact("p2.d64r.days_5080", 12, "days", "projected", at(PR, "about **12 days** with 5080s (36 G/s)"))
    fact("p2.d64r.rate_5080_G", 36, "G tries/s", "projected", at(PR, "about **12 days** with 5080s (36 G/s)"))
    fact("p2.d64r.days_3090", 15, "days", "projected", at(PR, "or **15 days** with"))
    fact("p2.d64r.rate_3090_G", 28, "G tries/s", "projected", at(PR, "3090s (28 G/s)"))
    fact("p2.d64r.quota", 50, "machines", "assumed", at(PR, "At today's Salad quota (about 50 machines)"))
    fact("p2.d64r.days_250", 2.5, "days", "projected", at(PR, "about **2.5 days**, about $2,050"))
    fact("p2.d64r.usd_250", 2050, "$", "projected", at(PR, "about **2.5 days**, about $2,050"))
    fact("p2.d64r.usd_250_overhead", 2350, "$", "projected", at(PR, "about $2,350 with boot and end overhead"))
    fact("p2.d64r.cap", 3500, "$", "projected", at(PR, "A budget cap of about $3,500"))
    fact("p2.d64r.rate_250_G", 172, "G tries/s", "projected", at(PR, "50 x 3090 + 200 x 5080, about 172 G/s"))
    fact("p2.d64r.vast_bids_G", 23, "G tries/s", "projected", at(PR, "adds about 23 G/s"))
    fact("p2.d64r.vast_bids_x", 1.4, "x", "projected", at(PR, "at about 1.4x the price per try"))
    fact("p2.d64r.vast_bids_offers", 32, "offers", "measured", at(PR, "Vast 5080 bids (about 32 offers)"))
    fact("p2.d64r.d56_ratio", 256, "x", "derived", at(PR, "256x D=56"))
    fact("p2.d64r.d52_ratio", 4100, "x", "derived", at(PR, "4,100x D=52"))
    fact("p2.d64.intask_3090_check", 1645, "$", "projected", at(PF, "$1,670 there against $1,645 here for the 3090"))
    fact("p2.d64.intask_5080_check", 2077, "$", "projected", at(PF, "$2,110 against $2,077 for the 5080"))
    fact("p2.d64.cap_tail_x", 1.25, "x", "projected", at(PF, "about 1.25 times the assumed one"))
    fact("p2.d64.live_pass_machines", 40, "machines", "estimated", at(SYN, "~40 in-flight machines at a 2 s poll"))
    fact("p2.d64.live_pass_poll_s", 2, "s", "assumed", at(SYN, "~40 in-flight machines at a 2 s poll"))
    fact("p2.d64.live_pass_med_lo", 1.2, "s", "measured", at(BF, "Measured pass medians were already 1.2–1.5 s at 40–83 machines."))
    fact("p2.d64.live_pass_med_hi", 1.5, "s", "measured", at(BF, "Measured pass medians were already 1.2–1.5 s at 40–83 machines."))
    fact("p2.d64.live_pass_m_lo", 40, "machines", "measured", at(BF, "Measured pass medians were already 1.2–1.5 s at 40–83 machines."))
    fact("p2.d64.live_pass_m_hi", 83, "machines", "measured", at(BF, "Measured pass medians were already 1.2–1.5 s at 40–83 machines."))
    fact("p2.d64.fixed172_h", 59.1, "h", "estimated", claim(STATS_CLAIMS, "L4")[1])
    fact("p2.d64.fixed172_q05_h", 45.2, "h", "estimated", claim(STATS_CLAIMS, "L4")[1])
    fact("p2.d64.fixed172_q95_h", 79.4, "h", "estimated", claim(STATS_CLAIMS, "L4")[1])
    fact("p2.d64.fixed172_q99_h", 93.6, "h", "estimated", claim(STATS_CLAIMS, "L4")[1])
    fact("p2.d64.life_3090_h", 3.5, "h", "estimated", at(PF, "A 3090 therefore lives about 3.5 hours and a 5080 about 17"))
    fact("p2.d64.life_5080_h", 17, "h", "estimated", at(PF, "A 3090 therefore lives about 3.5 hours and a 5080 about 17"))
    fact("p2.d64.life_runs_h", 2.5, "h", "measured", at(PF, "runs no longer than 2.5 hours"))
    fact("p2.d64.churn_x", 5, "x", "derived", at(PF, "pays boot, start-up and tail about five times as often"))
    fact("p2.d64.raw_hit_runs_lo", 3, "runs", "projected", at(SYN, "plus 3-4 more D=56 runs"))
    fact("p2.d64.raw_hit_runs_hi", 4, "runs", "projected", at(SYN, "plus 3-4 more D=56 runs"))
    fact("p2.d64.followup_lo", 43, "$", "projected", at(SYN, "($43-91 in all; checker-corrected)"))
    fact("p2.d64.followup_hi", 91, "$", "projected", at(SYN, "($43-91 in all; checker-corrected)"))
    fact("p2.d64.followup_each_lo", 14, "$", "projected", at(SYN, "~$14-23 accounted each"))
    fact("p2.d64.followup_each_hi", 23, "$", "projected", at(SYN, "~$14-23 accounted each"))
    fact("p2.d64.counter_usd", 0.10, "$", "projected", at(PR, "costs about $0.10"))
    fact("p2.d64.salad_3090_stock", 52, "machines", "measured", at(PR, "Salad listed about 52 RTX 3090s"))
    fact("p2.d64.salad_5080_stock", 200, "machines", "measured", at(PR, "and over 200 RTX"))
    fact("p2.d64.quota_left_lo", 45, "replicas", "measured", at(PR, "about 45-50 left"))
    fact("p2.d64.quota_left_hi", 50, "replicas", "measured", at(PR, "about 45-50 left"))
    fact("p2.watcher_days_usd", 6, "$/month", "assumed", at(WT + "/measure/CLAUDE.md", "~$6/month DO droplet"))

    # ---- values used in the text in another unit or form
    fact("p2.k.shoup_spill_5080_log2", l2(0.046e9), "log2 tries/s", "measured", at(SP, "shoup correct but 0.046 G/s"))
    fact("p2.kg.any_pair_lo_log2", l2(0.46e9), "log2 tries/s", "measured", at(PR, "gets the 3090 only to 0.46-0.48"))
    fact("p2.kg.any_pair_hi_log2", l2(0.48e9), "log2 tries/s", "measured", at(PR, "gets the 3090 only to 0.46-0.48"))
    fact("p2.d64r.vast_bids_log2", l2(23e9), "log2 tries/s", "projected", at(PR, "adds about 23 G/s"))
    d3 = row_of(PERF + "/d64_estimate.csv", option="Salad RTX 3090, shoup+pipe_csb_fence (D5)", tail_multiplier="1")
    fact("p2.d64.s3090.days_x144", fnum(d3["days_48_slots_at_EW"]) * 1.44, "days", "projected",
         csrc(PERF + "/d64_estimate.csv", option="Salad RTX 3090, shoup+pipe_csb_fence (D5)", tail_multiplier="1") + " x 1.44")
    fact("p2.clock_gap_lo", 1.4, "min", "measured", at(PF, "adds 1.4-2.9 minutes of start-up and teardown"))
    fact("p2.clock_gap_hi", 2.9, "min", "measured", at(PF, "adds 1.4-2.9 minutes of start-up and teardown"))
    fact("p2.hw.5090_self_ended", 4, "machines", "measured", at(PF, "4 of 18 ended on their own"))
    fact("p2.desk.imad_per_clk", 64, "results per clock per SM", "assumed", at(HWR, "64 results/clock/SM"))
    fact("p2.hw.pairs", len(datasets["p2_probe_price"]["rows"]), "card x vendor pairs", "measured", "data/p2.json p2_probe_price rows")
    fact("p2.ws.d.over_plan", 63.1487 / 35, "x plan", "derived", "p2.ws.d.accounted / p2.plan.d")
    fact("p2.rl22_hours", 3, "h", "estimated", at(PG, "phase-2 money spent ~3 h earlier"))
    fact("p2.rl28_usd", 4, "$", "estimated", at(PG, "one D=52 run (~$4)"))
    fact("p2.d2.timeout_h", 4, "h", "assumed", at(PG, "budget $25, timeout 4h"))
    fact("p2.rl30_usd", 2, "$", "estimated", at(PG, "cost if wrong: ~$2."))
    fact("p2.lookup_cap", 6, "$", "assumed", at(PG, "cost if wrong: <= $6 and an unmerged branch"))
    fact("p2.rl_3090_stock", 51, "machines", "measured", at(PG, "with 51 in stock"))
    fact("p2.t.lookup_merge", "01:23", "UTC", "measured", at(BUILD + "/git_utc.txt", "fbfe29d MERGE"))
    fact("p2.rl_d5_extra", 12, "$", "estimated", at(PG, "up to ~$12 more phase-2 money"))
    fact("p2.t.d5_goal", "04:21", "UTC", "measured", short(BUILD + "/live_metrics.out") + " D5 last_call_at")
    fact("p2.t.fix_deadline", "06:15", "UTC", "assumed", at(PG, "gates finish before ~06:15"))
    fact("p2.salad.boot_uv_old_lo", 8, "s", "measured", at(VS, "| +9 (8-11); now about 3 |"))
    fact("p2.salad.boot_uv_old_hi", 11, "s", "measured", at(VS, "| +9 (8-11); now about 3 |"))
    fact("p2.t.salad_bootfix", "16:21", "UTC", "measured", at(BUILD + "/git_utc.txt", "d601fce"))
    fact("p2.vast.bid_ratio_lo", 0.50, "x on-demand", "measured", at(VV, "| RTX 3090 | 16 | 0.50 | 0.45 |"))
    fact("p2.vast.bid_ratio_hi", 0.90, "x on-demand", "measured", at(VV, "| RTX 5080 | 7 | 0.90 | 0.83 |"))
    fact("p2.vast.filters_noise_hi", 5, "offers", "measured", at(VV, "within noise (0-5 offers)"))
    fact("p2.kg.fence_stretch_bytes", 512, "bytes", "derived", at(PR, "about 7 loads in one 512-byte stretch"))
    fact("p2.law.K_million", 4194813 / 1e6, "million keys", "derived", claim(STATS_CLAIMS, "M1")[1])
    fact("p2.detect.pooled_obs", 3765, "matches", "measured", at(SYN, "3,765 verified matches vs 3,842 expected"))
    fact("p2.detect.pooled_exp", 3842, "matches", "derived", at(SYN, "3,765 verified matches vs 3,842 expected"))
    fact("p2.d1.model_at_k", 128, "solutions", "measured", at(PF, "D1 sits at 0.65 of it at the 128th solution"))
    fact("p2.d4.window_lo", 10, "min", "assumed", at(PF, "After the ramp D2 ran at 31.5 G/s (minutes 10-60)"))
    fact("p2.d4.window_hi", 60, "min", "assumed", at(PF, "After the ramp D2 ran at 31.5 G/s (minutes 10-60)"))
    fact("p2.d4.window_last", 30, "min", "assumed", at(PF, "In its last 30 minutes"))
    lqp = row_of(STATS + "/luck_runtime_quantiles.csv", run="P1")
    fact("p2.p1.eff_over_need", fnum(lqp["tries_used_over_mean_need"]), "x mean need", "estimated", csrc(STATS + "/luck_runtime_quantiles.csv", run="P1"))
    fact("p2.p1.sim_pct", fnum(lqp["observed_percentile"]) * 100, "percentile", "estimated", csrc(STATS + "/luck_runtime_quantiles.csv", run="P1"))
    fact("p2.d5.gap_hits_live", 7.0, "expected hits", "estimated", at(PG, "Verified tasks did ~7.0 expected hits' worth"))
    fact("p2.lost.margin_s", 30, "s", "assumed", at(BF, "I get 56 with a 30 s margin"))
    fact("p2.lost.reruns_total", sum(x[3] for x in datasets["p2_lost_hits"]["rows"]), "re-runs", "measured",
         short(STATS + "/lost_hits_summary.csv") + " reruns_with_losses (sum)")
    fact("p2.endphase.ratio_delivered", 0.855, "ratio", "estimated", at(SYN, "move 0.854 -> 0.855"))
    fact("p2.sim_draws", 50000, "draws", "assumed", claim(STATS_CLAIMS, "L6")[1])
    fact("p2.runs.small", len(P2_RUNS) - 5, "runs", "measured", "data/build_p2.py P2_RUNS (workstreams A-C)")
    fact("p2.validation.groups", 64, "groups", "assumed", "worktrees/vendor-vast/runs/20261221-185833-fa0e9b/fleet_spec.json groups=64")
    fact("p2.validation.keys", 64, "keys", "assumed", "fleet_spec.json group_size=64 (validation runs)")
    fact("p2.validation.log2_work", 36, "log2 tries", "assumed", "fleet_spec.json work=68719476736 (validation runs)")
    fact("p2.validation.tasks", 10, "tasks", "assumed", "fleet_spec.json tasks (validation runs)")
    fact("p2.validation.D", 40, "bits", "assumed", "fleet_spec.json difficulty=40 (validation runs)")
    fact("p2.probe.D", 52, "bits", "assumed", at(HWP, "at D=52 at each impl's own tuned launch"))
    fact("p2.tick_s", 30, "s", "assumed", "fleet_spec.json tick_s (every phase-2 run)")
    fact("p2.t.salad_supply", "20:36", "UTC", "measured", at(PG, "Salad batch supply 20:36 UTC"))
    fact("p2.t.restart_end", "02:39", "UTC", "measured", at(BF, "five of D5's seven re-runs began within 02:37–02:39 UTC"))
    vs = [FACTS[k]["value"] for k in FACTS if k.startswith("p2.vsprobe.") and not k.endswith("_log2")]
    fact("p2.vsprobe.below_lo", (1 - max(vs)) * 100, "%", "derived", "1 - max(p2.vsprobe.*)")
    fact("p2.vsprobe.below_hi", (1 - min(vs)) * 100, "%", "derived", "1 - min(p2.vsprobe.*)")

    fact("p2.modulus_bits", 2048, "bits", "assumed", "benchmark definition (one 2048-bit modular multiplication per try)")
    fact("p2.http.created", 201, "HTTP status", "measured", at(VS, "Salad answers a create 201 whatever the supply"))
    fact("p2.http.bad_request", 400, "HTTP status", "measured", at(VV, "One was `400 Bad Request`"))
    fact("p2.http.gone", 410, "HTTP status", "measured", at(VV, "`410 Gone` (offer 54090480 twice"))

    fact("p2.rotate_s", 30, "s", "assumed", "fleet_spec.json task overrides rotate_s=30 (D1-D5)")
    fact("p2.ws.b.vast_runs", 4, "runs", "measured", "data/build_p2.py P2_RUNS (vendor-vast)")
    fact("p2.ws.b.salad_runs", 4, "runs", "measured", "data/build_p2.py P2_RUNS (vendor-salad)")
    fact("p2.ws.b.budget_salad", 3.5, "$", "assumed", "worktrees/vendor-salad/runs/20261221-190516-18c2fe/fleet_spec.json budget_usd")
    fact("p2.ws.c1.probes", 11, "probes", "measured", at(KR, "11 probe runs + 1 live run"))
    fact("p2.bits32", 32, "bits", "assumed", at(HWR, "64 results/clock/SM for 32-bit integer multiply"))
    fact("p2.r28_bits", 28, "bits", "assumed", at(KR, "74 limbs of 28 bits"))
    fact("p2.task_minutes_lo", 26, "min", "measured", at(PF, "the first and last epochs of a 26-30 minute task"))
    fact("p2.task_minutes_hi", 30, "min", "measured", at(PF, "the first and last epochs of a 26-30 minute task"))
    fact("p2.detect.miss_bound", 5, "%", "estimated", at(SYN, "Misses of up to ~5% cannot be excluded"))
    fact("p2.d2.minute10", 10, "min", "measured", at(PF, "44 searching by minute 10"))
    fact("p2.sol.k1021", 1021, "solution", "measured", "rank of a solution (1,024 groups)")
    fact("p2.sol.k1022", 1022, "solution", "measured", at(PR, "72.8 to the 1,022nd"))
    fact("p2.sol.k1023", 1023, "solution", "measured", at(SF, "D2 g588 (1,023rd)"))
    fact("p2.sol.k128", 128, "solution", "measured", at(PF, "at the 128th solution"))

    fact("p2.z95", 1.96, "standard normal quantile", "assumed", "two-sided 95% normal band")

    # ---- timeline
    fact("p2.t.d1_start", "19:59", "UTC", "measured", "worktrees/d-run manifest.json started_at")
    fact("p2.t.fix_merge", "04:56", "UTC", "measured", at(BUILD + "/git_utc.txt", "2bf32a3 MERGE"))
    fact("p2.t.report_final", "05:10", "UTC", "measured", at(BUILD + "/git_utc.txt", "37bb437"))
    fact("p2.t.anomaly", "04:05", "UTC", "measured", at(PG, "D5 end-phase anomaly (04:05)"))
    fact("p2.t.restart", "02:37", "UTC", "measured", at(BF, "five of D5's seven re-runs began within 02:37–02:39 UTC"))


if __name__ == "__main__":
    main()
