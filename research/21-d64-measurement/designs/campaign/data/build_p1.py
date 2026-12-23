#!/usr/bin/env python3
"""Rebuild the phase-1 data of the campaign report: datasets, figure specs, facts, runs.

    python3 -B research/21-d64-measurement/designs/campaign/data/build_p1.py

Reads only (never writes) the phase-1 run directories under .worktrees/*/runs/, the audited fact
base (.worktrees/hit-stats/.superpowers/handoff-2026-12-22/facts/) and the reports, specs and
ledger named in each fact's `source`. A value quoted from a document is located by an exact text
needle, so a fact's `file:line` is checked on every rebuild (a missing needle stops the build).
Writes p1.json, p1-figures.json, p1-facts.json and p1-runs.json next to this file. Deterministic:
the same inputs give byte-identical outputs.
"""
from __future__ import annotations

import csv
import json
import math
import os
import re
import sys
from datetime import datetime

sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
WT = "/home/user/.superset/projects/laboratory/.worktrees"
FB = f"{WT}/hit-stats/.superpowers/handoff-2026-12-22/facts"
R20 = f"{WT}/measure/research/20-live-tasks"
SDD = f"{WT}/live-tasks/.superpowers/sdd/2026-12-21-live-tasks-powchain"
LEDGER = f"{SDD}/progress.md"
SPEC_LT = f"{WT}/live-tasks/docs/superpowers/specs/2026-12-21-live-tasks-powchain-design.md"
SPEC_ROT = f"{WT}/live-tasks/docs/superpowers/specs/2026-12-21-powchain-rotating-v-design.md"
TO_2P40 = 2 ** 40 / 1e12          # $ per 1e12 tries -> $ per 2^40 tries
D_OF = {}

# --------------------------------------------------------------------------------------------
# Phase-1 runs (2026-12-21, from the first GPU probe to the D=56 rotate run's end). Order is
# chronological by start. `key` names facts, `label` is what the report prints.
RUNS = [
    dict(key="probe1", label="probe 1", id="20261221-142440-e0e72a", wt="powchain-probe",
         kind="probe", D=None, mode="static", cards="RTX 4080", note="first GPU probe; GPU equals CPU on check 1; checks 2-3 crashed (no cuRAND), fixed in 628750d"),
    dict(key="probe2v", label="probe 2 (Vast)", id="20261221-143210-d31a7e", wt="powchain-probe",
         kind="probe", D=None, mode="static", cards="RTX 4080", note="GPU probe after the cuRAND fix: 0.393 G tries/s"),
    dict(key="probe2r", label="probe 2 (RunPod)", id="20261221-143222-f2c144", wt="powchain-probe",
         kind="probe", D=None, mode="static", cards="RTX 4080", note="cancelled: RunPod had no RTX 4080 in stock; nothing rented"),
    dict(key="probe3", label="probe 3 (RunPod)", id="20261221-144345-376bc0", wt="powchain-probe",
         kind="probe", D=None, mode="static", cards="RTX 5080", note="RunPod RTX 5080 probe: 0.561 G tries/s"),
    dict(key="run0v", label="run 0 (Vast)", id="20261221-151043-bb854f", wt="powchain-probe",
         kind="live64", D=40, mode="chain", cards="RTX 4080", note="tiny live run, 64 groups of 64 keys, code before the pass-thread fix"),
    dict(key="run0r", label="run 0 (RunPod)", id="20261221-151055-198eb3", wt="powchain-probe",
         kind="live64", D=40, mode="chain", cards="RTX 5080", note="tiny live run, 64 groups of 64 keys, code before the pass-thread fix"),
    dict(key="run0sb", label="run 0 (Salad batch)", id="20261221-151107-47caae", wt="powchain-probe",
         kind="cancel", D=40, mode="chain", cards="RTX 4080", note="cancelled: Salad RTX 4080 batch availability 0; nothing rented"),
    dict(key="run0sl", label="run 0 (Salad low)", id="20261221-151731-93432e", wt="powchain-probe",
         kind="cancel", D=40, mode="chain", cards="RTX 4080", note="cancelled: Salad answered 400 no_credits_available; nothing rented"),
    dict(key="recheck", label="Salad re-check", id="20261221-154456-b52a9e", wt="powchain-probe",
         kind="cancel", D=40, mode="chain", cards="RTX 4080", note="cancelled after 18.6 min: Salad boot fetch never worked on the CUDA base image (no curl, wget or python3)"),
    dict(key="run1", label="run 1", id="20261221-155101-46f3a2", wt="powchain-probe",
         kind="main", D=52, mode="chain", cards="RTX 4080", perf="run1", note="chain baseline; kept running after rotate mode was chosen (R-L17)"),
    dict(key="run5", label="run 5", id="20261221-160552-eccb63", wt="powchain-run5",
         kind="main", D=56, mode="chain", cards="RTX 5080", perf="run5", note="cancelled by the owner at 226 of 1,024 groups when rotate mode became the proof of concept"),
    dict(key="saladfix", label="Salad fix check", id="20261221-162131-84dc16", wt="salad-fix",
         kind="live64", D=40, mode="chain", cards="RTX 4080", note="first working Salad live run, after the boot fix d601fce"),
    dict(key="r0", label="R0", id="20261221-165437-d1db66", wt="rotate-run",
         kind="live64", D=40, mode="rotate", cards="RTX 5080", note="first rotate-mode run (validation)"),
    dict(key="r1", label="R1", id="20261221-170017-4d5868", wt="rotate-run",
         kind="main", D=52, mode="rotate", cards="RTX 5080", perf="R1", note="rotate-mode counterpart of run 1"),
    dict(key="kp1", label="kernel probe 1", id="20261221-170050-fff51b", wt="powchain-kernel",
         kind="probe", D=None, mode="static", cards="RTX 5080", note="kernel probe: mont32 against r28"),
    dict(key="kp2", label="kernel probe 2", id="20261221-171729-a177e2", wt="powchain-kernel",
         kind="probe", D=None, mode="static", cards="RTX 5080", note="kernel probe: mont32, r28, eo, eo16"),
    dict(key="kp3", label="kernel probe 3", id="20261221-172403-80e033", wt="powchain-kernel",
         kind="probe", D=None, mode="static", cards="RTX 4080", note="kernel probe on an RTX 4080"),
    dict(key="run3", label="run 3", id="20261221-172815-265d20", wt="rotate-run",
         kind="main", D=52, mode="rotate", cards="RTX 5080", perf="run3", note="scaling run; 30 asked, held at 20 by the fixed-fleet cap bug"),
    dict(key="kp4", label="kernel probe 4", id="20261221-173003-5ce945", wt="powchain-kernel",
         kind="probe", D=None, mode="static", cards="RTX 5080", note="kernel probe: eo as the default path"),
    dict(key="kpf", label="kernel fix probe", id="20261221-174807-57e87e", wt="powchain-kernel",
         kind="probe", D=None, mode="static", cards="RTX 5080", note="kernel fix round 1 probe: edge self-test and sampled-state checks"),
    dict(key="r0b", label="R0b", id="20261221-175441-26824c", wt="rotate-run",
         kind="live64", D=40, mode="rotate", cards="RTX 5080", note="rotate validation on the combined code (eo kernel)"),
    dict(key="d56", label="P1-D56", id="20261221-175959-dcc264", wt="rotate-run",
         kind="main", D=56, mode="rotate", cards="RTX 5080", perf="P1-D56", note="the phase-1 D=56 rotate run; 26 asked, held at 20 by the cap bug; budget nearly exhausted"),
    dict(key="scale", label="scale", id="20261221-180908-dacfb4", wt="scale-run",
         kind="main", D=52, mode="rotate", cards="RTX 5080", perf="scale", note="32 Salad machines, first run with the fixed-fleet cap fix"),
]
BY = {r["key"]: r for r in RUNS}
MAIN = ["run1", "run5", "r1", "run3", "d56", "scale"]
LIVE = ["run0v", "run0r", "run1", "run5", "saladfix", "r0", "r1", "run3", "r0b", "d56", "scale"]
FULL = ["run1", "r1", "run3", "d56", "scale"]           # ran all 1,024 groups to the goal


def rdir(r):
    return f"{WT}/{r['wt']}/runs/{r['id']}"


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def iso(t):
    return datetime.utcfromtimestamp(t).strftime("%Y-%m-%dT%H:%M:%SZ")


def rnd(x, n=4):
    if x is None:
        return None
    if isinstance(x, float):
        if x == 0:
            return 0.0
        d = n - int(math.floor(math.log10(abs(x)))) - 1
        return round(x, max(d, 0)) if abs(x) >= 1 else float(f"{x:.{n}g}")
    return x


def q(xs, p):
    """Linear-interpolated quantile (same definition as facts/build/scripts/live_metrics.py)."""
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def read_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def rel(path):
    for base, name in ((FB, "facts"), (R20, "research/20-live-tasks"), (SDD, "sdd"),
                       (f"{WT}/live-tasks/docs/superpowers/specs", "specs"), (WT, ".worktrees")):
        if path.startswith(base + "/"):
            return f"{name}/{path[len(base) + 1:]}"
    return path


# --------------------------------------------------------------------------------------------
FACTS: dict[str, dict] = {}


def fact(fid, value, unit, basis, source):
    assert fid not in FACTS, fid
    assert basis in ("measured", "derived", "estimated", "assumed", "projected"), basis
    if isinstance(value, float):
        value = rnd(value, 6)
    FACTS[fid] = {"value": value, "unit": unit, "basis": basis, "source": source}
    return value


def doc_line(path, needle):
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            if needle in line:
                return i
    raise SystemExit(f"needle not found in {path}: {needle!r}")


def doc(fid, value, unit, basis, path, needle):
    """A value quoted from a document; the needle must be on the cited line."""
    return fact(fid, value, unit, basis, f"{rel(path)}:{doc_line(path, needle)}")


CLAIMS = {}
for part in ("build", "perf", "stats"):
    for row in read_csv(f"{FB}/{part}/claims.csv"):
        CLAIMS[(part, row["id"])] = row


def claim(fid, part, cid, field="value", unit=None, basis=None, conv=float):
    row = CLAIMS[(part, cid)]
    v = row[field]
    v = conv(v) if conv else v
    return fact(fid, v, unit if unit is not None else row["unit"], basis or {
        "measured": "measured", "derived": "derived", "estimated": "estimated",
        "assumed": "assumed"}.get(row["kind"], "derived"),
        f"facts/{part}/claims.csv:{cid}" + ("" if field == "value" else f" ({field})"))


# --------------------------------------------------------------------------------------------
# The law (expected tries to solve every group) and the key table, from the audited model.
MS = {r["quantity"]: r for r in read_csv(f"{FB}/stats/data/model_summary.csv")}
C_EW = float(MS["E_tries_to_finish_over_2^D"]["value"])
SIZES = {}
for r in read_csv(f"{FB}/stats/data/group_exposure_by_run.csv"):
    SIZES[int(r["group"])] = int(r["keys"])
assert len(SIZES) == 1024 and sum(SIZES.values()) == 4194813
K_ALL = sum(SIZES.values())
SRC_MS = "facts/stats/data/model_summary.csv"
fact("p1.law.coef", C_EW, "x 2^D tries", "derived", f"{SRC_MS}:E_tries_to_finish_over_2^D")
fact("p1.law.coef_e3", C_EW * 1e3, "x 2^D x 1e-3 tries", "derived", f"{SRC_MS}:E_tries_to_finish_over_2^D (x 1e3)")
fact("p1.law.keys", K_ALL, "keys", "derived", f"{SRC_MS}:total_keys")
fact("p1.law.keys_log2", math.log2(K_ALL), "log2 keys", "derived", f"{SRC_MS}:total_keys")
fact("p1.law.groups", 1024, "groups", "derived", f"{SRC_MS}:groups")
fact("p1.law.size_min", 3072, "keys", "derived", f"{SRC_MS}:min_group_size")
fact("p1.law.size_max", 5120, "keys", "derived", f"{SRC_MS}:max_group_size")
fact("p1.law.cv", float(MS["CV_tries_to_finish"]["value"]), "fraction", "derived", f"{SRC_MS}:CV_tries_to_finish")
for qq in ("q05", "q95", "q99"):
    fact(f"p1.law.{qq}", float(MS[f"{qq}_over_mean"]["value"]), "x mean", "derived", f"{SRC_MS}:{qq}_over_mean")
fact("p1.law.harmonic_bias", float(MS["equal_size_approx_bias"]["value"]), "relative", "derived", f"{SRC_MS}:equal_size_approx_bias")
for D in (52, 56):
    ew = C_EW * 2 ** D
    D_OF[D] = ew
    fact(f"p1.law.ew_d{D}", ew, "tries", "derived", f"{SRC_MS}:E_tries_D{D} (= coef x 2^{D})")
    fact(f"p1.law.ew_d{D}_log2", math.log2(ew), "log2 tries", "derived", f"{SRC_MS}:E_tries_D{D}")
    fact(f"p1.law.p_try_d{D}", K_ALL / 2 ** D, "per try", "derived", f"{SRC_MS}:P_try_hits_any_key_D{D}")
# D=40 tiny runs: 64 equal groups of 64 keys, E[W] = (2^D / M) H_N
H64 = sum(1 / k for k in range(1, 65))
fact("p1.law.ew_d40_tiny", 2 ** 40 / 64 * H64, "tries", "derived", "formula (2^D/M) H_N with N=M=64, D=40")
fact("p1.law.ew_d40_tiny_log2", math.log2(2 ** 40 / 64 * H64), "log2 tries", "derived", "formula (2^D/M) H_N with N=M=64, D=40")
fact("p1.law.matches_per_tiny_task", 2 ** 36 * 4096 / 2 ** 40, "matches", "derived", "formula tries x K / 2^D with 2^36 tries, K=4,096, D=40")


def expected_solved(x):
    """E S and sd S after x expected-totals of tries (T = x E[W]); D cancels out."""
    m = 0.0
    v = 0.0
    for size in SIZES.values():
        p = 1.0 - math.exp(-x * C_EW * size)
        m += p
        v += p * (1 - p)
    return m, math.sqrt(v)


# --------------------------------------------------------------------------------------------
# Raw run files: manifests, fleet_state, live logs.
MAN, STATE, LIVEDATA = {}, {}, {}
for r in RUNS:
    d = rdir(r)
    MAN[r["key"]] = json.load(open(f"{d}/manifest.json", encoding="utf-8"))
    STATE[r["key"]] = json.load(open(f"{d}/fleet_state.json", encoding="utf-8"))
    D_OF[r["key"]] = r["D"]
    spec = json.load(open(f"{d}/fleet_spec.json", encoding="utf-8"))
    ov = dict(x.split("=", 1) for x in spec["tasks"][0]["overrides"])
    r["spec"] = spec
    r["ov"] = ov
    if r["D"] is not None:
        assert int(ov["difficulty"]) == r["D"], r["key"]
        assert ov.get("v_mode", "chain") == r["mode"], r["key"]

RX_SOL = re.compile(r"solution (\d+): group (\d+), key (\d+)")
for key in LIVE:
    r = BY[key]
    calls, versions = 0, 0
    verd = {}
    up, down, acc = [], [], []
    v0 = None
    with open(f"{rdir(r)}/live/log.jsonl", encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            if rec["kind"] == "call":
                at = ts(rec["at"])
                if v0 is None:
                    assert rec["version"] == 0
                    v0 = at
                calls += 1
                versions = max(versions, rec["version"])
                for v in rec["verdicts"]:
                    verd[v["verdict"]] = verd.get(v["verdict"], 0) + 1
                    mm = RX_SOL.search(v.get("why", ""))
                    if v["verdict"] == "accepted":
                        acc.append((int(mm.group(1)), int(mm.group(2)), at))
                for ra in rec["read_at"]:
                    if ra is not None:
                        up.append(at - ts(ra))
            elif rec["kind"] == "seen":
                for _v, _when, dl in rec["seen"]:
                    down.append(dl)
    acc.sort()
    assert [a[0] for a in acc] == list(range(1, len(acc) + 1)), key
    msgs = sum(verd.values())
    LIVEDATA[key] = dict(v0=v0, verd=verd, up=up, down=down, acc=acc, msgs=msgs,
                         versions=versions, pass_s=(MAN[key]["fleet"]["live"] or {}).get("pass_s"))

PERF = {r["run"]: r for r in read_csv(f"{FB}/perf/data/run_summary.csv")}
PERMIN = {}
for row in read_csv(f"{FB}/perf/data/fleet_per_minute.csv"):
    PERMIN.setdefault(row["run"], []).append(row)
EXPT = {r["run"]: r for r in read_csv(f"{FB}/perf/data/run_expected_time.csv")}
SOLVE_T = {}
for row in read_csv(f"{FB}/perf/data/solve_times.csv"):
    SOLVE_T.setdefault(row["run"], {})[int(row["solution"])] = row
SRC_PERF = "facts/perf/data/run_summary.csv"


def tries_fn(label):
    """Cumulative tries searched at t seconds after v0: piecewise linear through the per-minute
    bins of facts/perf/data/fleet_per_minute.csv (bin i covers [60 i, 60 (i+1)))."""
    rows = PERMIN[label]
    pts = [(0.0, 0.0)] + [(60.0 * (int(x["minute"]) + 1), float(x["cum_tries_searched"])) for x in rows]

    def f(t):
        if t <= 0:
            return 0.0
        for (t0, c0), (t1, c1) in zip(pts, pts[1:]):
            if t <= t1:
                return c0 + (c1 - c0) * (t - t0) / (t1 - t0)
        return pts[-1][1]
    return f


def rate_at(label, t):
    rows = PERMIN[label]
    i = int(t // 60)
    i = min(max(i, 0), len(rows) - 1)
    return float(rows[i]["agg_rate_G_tries_per_s"]) * 1e9


# --------------------------------------------------------------------------------------------
# Per-run facts from the raw files and the perf summary.
for r in RUNS:
    key = r["key"]
    m = MAN[key]
    src_man = f"{r['wt']}/runs/{r['id']}/manifest.json"
    f_ = m.get("fleet") or {}
    fact(f"p1.{key}.spent", float(f_.get("spent_usd") or 0.0), "USD", "derived", f"{src_man} fleet.spent_usd (lab accounting)")
    fact(f"p1.{key}.budget", float(r["spec"]["budget_usd"]), "USD", "measured", f"{r['wt']}/runs/{r['id']}/fleet_spec.json budget_usd")
    wall = (ts(m["ended_at"]) - ts(m["started_at"])) / 60
    fact(f"p1.{key}.loop_min", wall, "min", "measured", f"{src_man} started_at -> ended_at")
    fact(f"p1.{key}.start", m["started_at"][:19] + "Z", "UTC", "measured", f"{src_man} started_at")
    fact(f"p1.{key}.end", m["ended_at"][:19] + "Z", "UTC", "measured", f"{src_man} ended_at")
    fact(f"p1.{key}.machines_rented", len(STATE[key]["machines"]), "machines", "measured", f"{r['wt']}/runs/{r['id']}/fleet_state.json machines")
    fact(f"p1.{key}.commit", m["code"]["git_commit"][:7], "commit", "measured", f"{src_man} code.git_commit")
    sp = r["spec"]
    fact(f"p1.{key}.machines_asked", int(sp["machines"]), "machines", "measured", f"{r['wt']}/runs/{r['id']}/fleet_spec.json machines")
    fact(f"p1.{key}.tasks", len(sp["tasks"]), "tasks", "measured", f"{r['wt']}/runs/{r['id']}/fleet_spec.json tasks")
    if r["D"] is not None:
        work = int(r["ov"]["work"])
        fact(f"p1.{key}.work_log2", math.log2(work), "log2 tries", "measured", f"{r['wt']}/runs/{r['id']}/fleet_spec.json tasks[0].overrides work")

for key in LIVE:
    L = LIVEDATA[key]
    r = BY[key]
    src = f"{r['wt']}/runs/{r['id']}/live/log.jsonl"
    n_acc = len(L["acc"])
    fact(f"p1.{key}.messages", L["msgs"], "messages", "measured", f"{src} call lines (verdict count)")
    for vk in ("accepted", "stale", "already_solved", "invalid", "duplicate"):
        fact(f"p1.{key}.{vk}", L["verd"].get(vk, 0), "messages", "measured", f"{src} verdicts")
    fact(f"p1.{key}.msgs_per_solution", L["msgs"] / n_acc, "messages/solution", "derived", f"{src} messages / accepted")
    fact(f"p1.{key}.up_n", len(L["up"]), "messages", "measured", f"{src} call at - read_at")
    for p, nm in ((0.1, "p10"), (0.5, "med"), (0.9, "p90")):
        fact(f"p1.{key}.up_{nm}", q(L["up"], p), "s", "measured", f"{src} call at - read_at")
        fact(f"p1.{key}.down_{nm}", q(L["down"], p), "s", "measured", f"{src} seen lines (publish -> LAB_LIVE_IN)")
    fact(f"p1.{key}.up_max", max(L["up"]), "s", "measured", f"{src} call at - read_at")
    fact(f"p1.{key}.down_max", max(L["down"]), "s", "measured", f"{src} seen lines")
    fact(f"p1.{key}.down_n", len(L["down"]), "sightings", "measured", f"{src} seen lines")
    if L["pass_s"]:
        fact(f"p1.{key}.pass_med", float(L["pass_s"]["median_s"]), "s", "measured", f"{r['wt']}/runs/{r['id']}/manifest.json fleet.live.pass_s")
    if L["acc"]:
        goal = L["acc"][-1][2] - L["v0"]
        fact(f"p1.{key}.goal_min", goal / 60, "min", "measured", f"{src} version-0 call -> last accepted solution")
        fact(f"p1.{key}.goal_s", goal, "s", "measured", f"{src} version-0 call -> last accepted solution")
        fact(f"p1.{key}.solved", n_acc, "groups", "measured", f"{src} accepted verdicts")

for key in MAIN:
    r = BY[key]
    p = PERF[r["perf"]]
    lab = r["perf"]
    s = f"{SRC_PERF}:{lab}"
    fact(f"p1.{key}.dead_launches", int(STATE_DEAD := sum(1 for mm in STATE[key]["machines"].values() if "dead launch" in (mm.get("end_reason") or ""))), "machines", "measured", f"{r['wt']}/runs/{r['id']}/fleet_state.json end_reason 'dead launch'")
    fact(f"p1.{key}.never_searched", int(p["dead_launches"]), "machines", "derived", f"{s} dead_launches (machines that never searched)")
    fact(f"p1.{key}.alive_mean", float(p["mean_alive_goal_clock"]), "machines", "derived", s)
    fact(f"p1.{key}.alive_peak", float(p["max_alive_1min"]), "machines", "derived", f"{s} max_alive_1min")
    fact(f"p1.{key}.searching_mean", float(p["mean_searching_goal_clock"]), "machines", "derived", s)
    fact(f"p1.{key}.machine_h", float(p["machine_h_total"]), "machine-h", "measured", s)
    fact(f"p1.{key}.search_share", float(p["machine_h_searching_pre_goal"]) / float(p["machine_h_total"]), "fraction", "derived", s)
    fact(f"p1.{key}.boot_share", float(p["machine_h_boot"]) / float(p["machine_h_total"]), "fraction", "derived", s)
    fact(f"p1.{key}.tasks_verified", int(p["tasks_verified"]), "tasks", "measured", s)
    tv = float(p["tries_verified"])
    if tv > 0:
        fact(f"p1.{key}.tries_verified_log2", math.log2(tv), "log2 tries", "measured", s)
    tsrch = float(p["tries_searched_mid"])
    fact(f"p1.{key}.tries_searched", tsrch, "tries", "derived", f"{s} tries_searched_mid")
    fact(f"p1.{key}.tries_searched_log2", math.log2(tsrch), "log2 tries", "derived", f"{s} tries_searched_mid")
    fact(f"p1.{key}.tries_est_share", float(p["tries_estimated_share"]), "fraction", "estimated", f"{s} tries_estimated_share")
    ew = D_OF[r["D"]]
    fact(f"p1.{key}.searched_over_ew", tsrch / ew, "x E[W]", "derived", f"{s} tries_searched_mid / E[W]")
    if tv > 0:
        fact(f"p1.{key}.verified_over_ew", tv / ew, "x E[W]", "derived", f"{s} tries_verified / E[W]")
    agg = float(p["agg_rate_G_per_s_goal_clock"]) * 1e9
    fact(f"p1.{key}.agg_rate_g", agg / 1e9, "G tries/s", "derived", f"{s} agg_rate_G_per_s_goal_clock")
    fact(f"p1.{key}.agg_rate_log2", math.log2(agg), "log2 tries/s", "derived", f"{s} agg_rate_G_per_s_goal_clock")
    fact(f"p1.{key}.peak_rate_g", float(p["peak_agg_rate_G_per_s_1min"]), "G tries/s", "derived", f"{s} peak_agg_rate_G_per_s_1min")
    pc = float(p["per_card_rate_G_per_s"]) * 1e9
    fact(f"p1.{key}.card_rate_g", pc / 1e9, "G tries/s", "measured", f"{s} per_card_rate_G_per_s")
    fact(f"p1.{key}.card_rate_log2", math.log2(pc), "log2 tries/s", "measured", f"{s} per_card_rate_G_per_s")
    fact(f"p1.{key}.machine_usd", float(p["machine_usd"]), "USD", "derived", f"{s} machine_usd")
    fact(f"p1.{key}.tail_usd", float(p["tail_usd"]), "USD", "assumed", f"{s} tail_usd")
    fact(f"p1.{key}.tail_salad_usd", float(p["tail_usd_salad"]), "USD", "assumed", f"{s} tail_usd_salad")
    assert abs(float(p["accounted_usd"]) - FACTS[f"p1.{key}.spent"]["value"]) < 0.01, key
    fact(f"p1.{key}.usd2p40_machine", float(p["usd_machine_per_1e12_searched"]) * TO_2P40, "USD per 2^40 tries", "derived", f"{s} usd_machine_per_1e12_searched x 1.0995")
    fact(f"p1.{key}.usd2p40_accounted", float(p["usd_accounted_per_1e12_searched"]) * TO_2P40, "USD per 2^40 tries", "derived", f"{s} usd_accounted_per_1e12_searched x 1.0995")
    if p["pow_cdf_at_W"]:
        fact(f"p1.{key}.pow_cdf", float(p["pow_cdf_at_W"]), "quantile", "derived", f"{s} pow_cdf_at_W")
    fact(f"p1.{key}.goal_clock_min_perf", float(p["goal_clock_min"]), "min", "measured", f"{s} goal_clock_min")
    if lab in EXPT:
        e = EXPT[lab]
        se = f"facts/perf/data/run_expected_time.csv:{lab}"
        for c, nm in (("time_to_mean_tries_min", "exp_mean_min"), ("time_to_p05_tries_min", "exp_p05_min"), ("time_to_p95_tries_min", "exp_p95_min")):
            fact(f"p1.{key}.{nm}", float(e[c]), "min", "estimated" if e[c.replace("_tries_min", "_extrapolated")] == "True" else "derived", f"{se} {c}")
    rented = [ts(mm["rented_at"]) for mm in STATE[key]["machines"].values()]
    ended = [ts(mm["ended_at"]) for mm in STATE[key]["machines"].values() if mm.get("ended_at")]
    fact(f"p1.{key}.rent_span_min", (max(rented) - min(rented)) / 60, "min", "measured", f"{r['wt']}/runs/{r['id']}/fleet_state.json rented_at")

# The goal clock from the raw log must equal the audited one.
for key in FULL:
    a = FACTS[f"p1.{key}.goal_min"]["value"]
    b = FACTS[f"p1.{key}.goal_clock_min_perf"]["value"]
    assert abs(a - b) < 0.05, (key, a, b)

# Phase-1 money, re-added from the manifests (+ the watcher droplet's listed price x hours).
WATCHER = doc("p1.watcher.usd", 0.12, "USD", "derived", f"{R20}/spend.md", "lab-fleet-watcher-20261221T150808Z | ~0.30 reserved | 0.12")
tot = sum(FACTS[f"p1.{r['key']}.spent"]["value"] for r in RUNS) + WATCHER
fact("p1.money.total_manifests", tot, "USD", "derived", "sum of the phase-1 manifests' fleet.spent_usd + watcher $0.12 (re-added here)")
assert abs(tot - float(CLAIMS[("build", "M02")]["value"])) < 0.005, tot
claim("p1.money.total_ledger", "build", "M01")
claim("p1.money.machine_total", "build", "M07")
doc("p1.money.p1_machine", 35.72, "USD", "derived", f"{FB}/build/findings.md", "| 1 | Phase 1 total | 42.58 | 35.72 | 3.42 | 3.44 |")
doc("p1.money.p1_salad_tail", 3.42, "USD", "assumed", f"{FB}/build/findings.md", "| 1 | Phase 1 total | 42.58 | 35.72 | 3.42 | 3.44 |")
doc("p1.money.p1_other_tail", 3.44, "USD", "assumed", f"{FB}/build/findings.md", "| 1 | Phase 1 total | 42.58 | 35.72 | 3.42 | 3.44 |")
doc("p1.money.cap", 100, "USD", "measured", SPEC_LT, "Hard cap: $100 for all live spending of this phase")
doc("p1.money.ledger_close", 42.38, "USD", "derived", LEDGER, "Phase 1 total (deduped) $42.38 of $100")
small = sum(FACTS[f"p1.{k}.spent"]["value"] for k in BY if k not in MAIN)
fact("p1.money.small_runs", small, "USD", "derived", "sum of manifests of probes, tiny live runs, Salad checks, kernel probes")
fact("p1.money.chain_runs", FACTS["p1.run1.spent"]["value"] + FACTS["p1.run5.spent"]["value"], "USD", "derived", "manifests run 1 + run 5")
fact("p1.money.rotate52_runs", sum(FACTS[f"p1.{k}.spent"]["value"] for k in ("r1", "run3", "scale")), "USD", "derived", "manifests R1 + run 3 + scale")
fact("p1.money.d56_left", FACTS["p1.d56.budget"]["value"] - FACTS["p1.d56.spent"]["value"], "USD", "derived", "budget - spent, P1-D56")
fact("p1.money.d56_tail_salad", float(PERF["P1-D56"]["tail_usd_salad"]), "USD", "assumed", f"{SRC_PERF}:P1-D56 tail_usd_salad")
fact("p1.money.d56_tail_vast", float(PERF["P1-D56"]["tail_usd_vast"]), "USD", "assumed", f"{SRC_PERF}:P1-D56 tail_usd_vast")
claim("p1.money.salad_tail_all", "build", "M08")
claim("p1.money.recheck_ledger", "build", "B04", field="report_value", unit="USD", conv=None)

# --------------------------------------------------------------------------------------------
# Audited per-run statistics (stats and perf claims) used in the text.
claim("p1.d56.exp_min_stats", "stats", "L1-P1", field="note", unit="text", conv=None)
fact("p1.d56.stats_expected_min", 217.7, "min", "estimated", "facts/stats/data/luck_runtime_quantiles.csv:P1 expected_min")
fact("p1.d56.stats_q05_min", 167.2, "min", "estimated", "facts/stats/claims.csv:L1-P1 (low)")
fact("p1.d56.stats_q95_min", 290.8, "min", "estimated", "facts/stats/claims.csv:L1-P1 (high)")
fact("p1.d56.stats_percentile", 97.3, "percentile", "estimated", "facts/stats/data/luck_runtime_quantiles.csv:P1 observed_percentile")
fact("p1.d56.stats_eff_tries", 1.438, "x mean need", "estimated", "facts/stats/data/luck_runtime_quantiles.csv:P1 tries_used_over_mean_need")
claim("p1.d56.last_group_min", "stats", "E10-P1")
claim("p1.d56.last_group_exp_min", "stats", "E10-P1", field="low")
claim("p1.d56.last_group_p90_min", "stats", "E10-P1", field="high")
fact("p1.d56.last_group_p", 0.028, "p", "estimated", "facts/stats/claims.csv:E10-P1 (note)")
claim("p1.d56.after1000_min", "stats", "E5-P1")
claim("p1.d56.after1000_exp_min", "stats", "E5-P1", field="low")
claim("p1.d56.after1000_p90_min", "stats", "E5-P1", field="high")
fact("p1.d56.after1000_p", 0.0227, "p", "estimated", "facts/stats/claims.csv:E5-P1 (note)")
claim("p1.d56.detect_ratio", "stats", "H2-P1-5080")
claim("p1.d56.detect_lo", "stats", "H2-P1-5080", field="low")
claim("p1.d56.detect_hi", "stats", "H2-P1-5080", field="high")
fact("p1.d56.detect_n", 1025, "matches", "measured", "facts/stats/claims.csv:H2-P1-5080 (n)")
claim("p1.d56.solve_ratio", "stats", "H4-P1")
claim("p1.d56.solve_lo", "stats", "H4-P1", field="low")
claim("p1.d56.solve_hi", "stats", "H4-P1", field="high")
claim("p1.d56.lost_hits", "stats", "B1-P1")
claim("p1.d56.lost_hits_cost_s", "stats", "B2-P1")
fact("p1.d56.outbox_retries", 128, "reads", "measured", "facts/build/claims.csv:L07")
claim("p1.d56.salad_rate", "perf", "card.P1-D56.salad.RTX5080.rate")
claim("p1.d56.salad_rate_lo", "perf", "card.P1-D56.salad.RTX5080.rate", field="low")
claim("p1.d56.salad_rate_hi", "perf", "card.P1-D56.salad.RTX5080.rate", field="high")
claim("p1.d56.vast_rate", "perf", "card.P1-D56.vast.RTX5080.rate")
claim("p1.d56.vast_rate_lo", "perf", "card.P1-D56.vast.RTX5080.rate", field="low")
claim("p1.d56.vast_rate_hi", "perf", "card.P1-D56.vast.RTX5080.rate", field="high")
for prov in ("salad", "vast"):
    row = CLAIMS[("perf", f"card.P1-D56.{prov}.RTX5080.usd_in_task")]
    for fld, nm in (("value", ""), ("low", "_lo"), ("high", "_hi")):
        fact(f"p1.d56.{prov}_usd2p40_in_task{nm}", float(row[fld]) * TO_2P40, "USD per 2^40 tries", "derived", f"facts/perf/claims.csv:card.P1-D56.{prov}.RTX5080.usd_in_task ({fld}) x 1.0995")
    claim(f"p1.d56.{prov}_dph", "perf", f"card.P1-D56.{prov}.RTX5080.dph")
for k, lab in (("r1", "R1"), ("run3", "run3"), ("run5", "run5")):
    for prov in ("vast", "salad"):
        cid = f"card.{lab}.{prov}.RTX5080.rate"
        if ("perf", cid) in CLAIMS:
            claim(f"p1.{k}.{prov}_rate", "perf", cid)
            claim(f"p1.{k}.{prov}_rate_lo", "perf", cid, field="low")
            claim(f"p1.{k}.{prov}_rate_hi", "perf", cid, field="high")
claim("p1.d56.cap20", "perf", "run.P1-D56.cap20")
claim("p1.d56.time_luck_free", "perf", "run.P1-D56.time_luck_free")
claim("p1.ratio.r1_over_d56_vast", "perf", "live.R1->P1-D56.vast.RTX5080")
claim("p1.ratio.r1_over_d56_vast_lo", "perf", "live.R1->P1-D56.vast.RTX5080", field="low")
claim("p1.ratio.r1_over_d56_vast_hi", "perf", "live.R1->P1-D56.vast.RTX5080", field="high")
claim("p1.attr.run1_r1_tries", "perf", "attr.run1->R1.run.tries_needed")
claim("p1.attr.run1_r1_total", "perf", "attr.run1->R1.run.TOTAL")
claim("p1.check.check_chain_runs", "stats", "C1")
claim("p1.check.gpu_cpu", "stats", "C4")
claim("p1.up.d56_vast_salad", "build", "L01", field="note", unit="text", conv=None)
claim("p1.scale.msgs_claim", "build", "R01")
claim("p1.run3.rents_claim", "build", "B06", unit="text", conv=None)
claim("p1.pass.small_vs_large", "build", "L05", unit="text", conv=None)
claim("p1.l06", "build", "L06", unit="text", conv=None)

# --------------------------------------------------------------------------------------------
# The chain model on run 1 (raw log + the per-minute fleet rate of the perf fact base).
L1 = LIVEDATA["run1"]
open_mass = K_ALL
rows_swap = []
t_prev = L1["v0"]
t0_perf = ts(PERMIN["run1"][0]["t_utc"])
assert abs(t0_perf - L1["v0"]) < 1.0
solved = set()
lam_sum = 0.0
for n, g, at in L1["acc"]:
    t_rel = t_prev - t0_perf
    rate = rate_at("run1", t_rel)
    ex = 2 ** 52 / (rate * open_mass) if rate > 0 else None
    lam = rate * K_ALL / 2 ** 52
    rows_swap.append(dict(n=n, interval=at - t_prev, ex=ex, t_rel=at - t0_perf, lam=lam, open_mass=open_mass))
    solved.add(g)
    open_mass -= SIZES[g]
    t_prev = at
assert open_mass == 0
steady = [x for x in rows_swap if x["t_rel"] > 600 and x["ex"] is not None and x["n"] > 1]
# R is fitted on the latency-bound bulk (E[X] < 2 s): there X adds almost no variance, whereas the
# few end-phase swaps (E[X] up to minutes) would add noise of order sqrt(sum E[X]^2) / n.
fitset = [x for x in steady if x["ex"] < 2.0]
R_fit = sum(x["interval"] - x["ex"] for x in fitset) / len(fitset)
sd_fit = math.sqrt(sum((x["interval"] - x["ex"] - R_fit) ** 2 for x in fitset) / (len(fitset) - 1))
fact("p1.run1.R_fit", R_fit, "s", "derived", "run 1 log.jsonl accepted times; E[X] from facts/perf/data/fleet_per_minute.csv rate and the open key mass; mean(interval - E[X]) over swaps after 600 s with E[X] < 2 s")
fact("p1.run1.R_fit_n", len(fitset), "swaps", "derived", "swaps after 600 s with E[X] < 2 s")
fact("p1.run1.R_fit_se", sd_fit / math.sqrt(len(fitset)), "s", "derived", "standard error of the mean of (interval - E[X]) over the fit set")
fact("p1.run1.steady_n", len(steady), "swaps", "derived", "swaps after 600 s")
R_all = sum(x["interval"] - x["ex"] for x in steady) / len(steady)
fact("p1.run1.R_all", R_all, "s", "derived", "mean(interval - E[X]) over all swaps after 600 s (noisier: includes end-phase swaps)")
sd_search = math.sqrt(sum(x["ex"] ** 2 for x in rows_swap[1:] if x["ex"] is not None))
fact("p1.run1.sd_search_min", sd_search / 60, "min", "derived", "sd of the sum of the exponential search parts: sqrt(sum E[X]^2)")
lam_total = sum(x["lam"] for x in rows_swap if x["n"] > 1)
stale_pred = R_fit * lam_total
fact("p1.run1.stale_pred", stale_pred, "messages", "derived", "R_fit x sum over swaps of fleet rate x K / 2^52")
fact("p1.run1.stale_ratio", L1["verd"]["stale"] / stale_pred, "observed/expected", "derived", "stale / stale_pred")
R_from_stale = L1["verd"]["stale"] / lam_total
fact("p1.run1.R_from_stale", R_from_stale, "s", "derived", "stale count / sum over swaps of fleet rate x K / 2^52")
sum_ex = sum(x["ex"] for x in rows_swap if x["ex"] is not None)
fact("p1.run1.sum_ex_min", sum_ex / 60, "min", "derived", "sum over swaps of E[X] (search part, at the measured fleet rate)")
fact("p1.run1.round_trips_min", 1024 * R_fit / 60, "min", "derived", "1,024 x R_fit")
first = rows_swap[0]
fact("p1.run1.first_solution_s", first["interval"], "s", "measured", "run 1 log.jsonl version 0 -> solution 1")
model_T = first["interval"] + sum(R_fit + x["ex"] for x in rows_swap[1:])
fact("p1.run1.model_min", model_T / 60, "min", "derived", "time to solution 1 + sum over later swaps of (R_fit + E[X])")
fact("p1.run1.model_z", (FACTS["p1.run1.goal_s"]["value"] - model_T) / sd_search, "sd", "derived", "(observed goal clock - model) / sd of the search part")
agg1 = FACTS["p1.run1.agg_rate_g"]["value"] * 1e9
wchain = D_OF[52] + agg1 * 1024 * R_fit
fact("p1.run1.work_model", wchain, "tries", "derived", "E[W] + L x N x R_fit (mean fleet rate over the goal clock)")
fact("p1.run1.work_model_over_ew", wchain / D_OF[52], "x E[W]", "derived", "work_model / E[W]")
fact("p1.run1.useful_share", D_OF[52] / FACTS["p1.run1.tries_searched"]["value"], "fraction", "derived", "E[W] / tries searched")
rt_share = 1024 * R_fit / FACTS["p1.run1.goal_s"]["value"]
fact("p1.run1.rt_share", rt_share, "fraction", "derived", "1,024 x R_fit / goal clock")
lat_bound = sum(1 for x in rows_swap if x["ex"] is not None and x["ex"] < R_fit)
fact("p1.run1.latency_bound_swaps", lat_bound, "swaps", "derived", "swaps with E[X] < R_fit")
# crossover: open groups when E[X] = R at the mean fleet rate
mean_size = K_ALL / 1024
fact("p1.run1.crossover_open", 2 ** 52 / (agg1 * R_fit * mean_size), "groups", "derived", "2^52 / (L x R_fit x mean group size)")
# chain-model prediction for run 5 at its measured fleet rate (context only: cancelled)
agg5 = FACTS["p1.run5.agg_rate_g"]["value"] * 1e9
# binned interval vs E[X]
edges = [2 ** e for e in range(-3, 11)]
bins = []
for lo, hi in zip(edges, edges[1:]):
    xs = [x for x in steady if lo <= x["ex"] < hi]
    if len(xs) >= 3:
        bins.append(dict(lo=lo, hi=hi, n=len(xs), ex=sum(x["ex"] for x in xs) / len(xs),
                         iv=sum(x["interval"] for x in xs) / len(xs)))
DS = {}
rows = []
for b in bins:
    rows.append([rnd(b["ex"], 4), "observed (mean of the bin)", rnd(b["iv"], 4), b["n"]])
    rows.append([rnd(b["ex"], 4), "additive model R + E[X]", rnd(R_fit + b["ex"], 4), b["n"]])
    rows.append([rnd(b["ex"], 4), "overlap model E[max(R, X)]", rnd(R_fit + b["ex"] * math.exp(-R_fit / b["ex"]), 4), b["n"]])
DS["p1_chain_swaps"] = {
    "note": ("Run 1 (chain mode, D=52): mean interval between accepted solutions against the expected "
             "search time E[X] = 2^52 / (L x open key mass), in bins of E[X] (powers of 2). Swaps after "
             "600 s. L = fleet tries/s of the minute (facts/perf/data/fleet_per_minute.csv), open key mass "
             "from the accepted groups (log.jsonl) and the group sizes (facts/stats/data/group_exposure_by_run.csv). "
             "Models use R fitted as mean(interval - E[X]) over the swaps with E[X] < 2 s. Source: "
             "powchain-probe/runs/20261221-155101-46f3a2/live/log.jsonl."),
    "columns": ["expected_search_s", "series", "interval_s", "swaps"],
    "rows": rows,
}
# P1-F2: the time each solution added beyond its expected search (interval - E[X]), for the bins
# with E[X] <= 16 s. The 95% range is that of a mean of n exponential searches of mean E[X]
# (sd E[X] / sqrt(n)); the overlap model is drawn on the same scale, without a range.
OVERLAP = "if search and round trip overlapped (rejected)"
rows = []
shown = [b for b in bins if b["ex"] <= 16]
assert len(shown) == 6, len(shown)
for b in shown:
    ex, exc = b["ex"], b["iv"] - b["ex"]
    half = 1.96 * ex / math.sqrt(b["n"])
    # no point carries a label on the chart (round 2c: all six or none); the swaps are in the data table
    rows.append([rnd(ex, 4), "observed", rnd(exc, 4), rnd(exc - half, 4), rnd(exc + half, 4), b["n"]])
    rows.append([rnd(ex, 4), OVERLAP, rnd(R_fit + ex * math.exp(-R_fit / ex) - ex, 4), None, None, None])
DS["p1_chain_excess"] = {
    "note": ("Run 1 (chain mode, D=52): mean interval between accepted solutions minus the expected search time "
             "E[X], in the bins of p1_chain_swaps with E[X] <= 16 s (the three bins above, of 14, 5 and 3 swaps, "
             "are in p1_chain_swaps). observed: mean(interval) - mean(E[X]) of the bin; lo/hi: that value -/+ "
             "1.96 x mean(E[X]) / sqrt(swaps), the 95% range of a mean of exponential searches. Overlap model: "
             "E[max(R, X)] - E[X] = R + E[X] exp(-R / E[X]) - E[X], R = p1.run1.R_fit. swaps on the observed rows "
             "only. R is fitted on the bins with E[X] < 2 s. Source: powchain-probe/runs/20261221-155101-46f3a2/live/log.jsonl."),
    "columns": ["expected_search_s", "series", "excess_s", "lo", "hi", "swaps"],
    "rows": rows,
}
mid_in = sum(1 for b in bins if 2 <= b["ex"] < 16
             and b["iv"] - b["ex"] - 1.96 * b["ex"] / math.sqrt(b["n"]) <= R_fit
             <= b["iv"] - b["ex"] + 1.96 * b["ex"] / math.sqrt(b["n"]))
fact("p1.run1.bins_mid_r_in_range", mid_in, "bins", "derived",
     "bins with E[X] 2-16 s whose 95% range of the mean search (1.96 E[X] / sqrt(n)) around interval - E[X] contains R_fit")
fact("p1.run1.bins", len(bins), "bins", "derived", "bins of E[X] with >= 3 swaps")
lowbin = bins[0]
fact("p1.run1.bin_low_ex", lowbin["ex"], "s", "derived", "lowest E[X] bin, mean E[X]")
fact("p1.run1.bin_low_iv", lowbin["iv"], "s", "derived", "lowest E[X] bin, mean interval")
fact("p1.run1.bin_low_overlap", R_fit + lowbin["ex"] * math.exp(-R_fit / lowbin["ex"]), "s", "derived", "overlap model at the lowest bin")
fact("p1.run1.bin_low_n", lowbin["n"], "swaps", "derived", "lowest E[X] bin")
hib = bins[-1]
fact("p1.run1.bin_high_ex", hib["ex"], "s", "derived", "highest E[X] bin, mean E[X]")
fact("p1.run1.bin_high_iv", hib["iv"], "s", "derived", "highest E[X] bin, mean interval")
fact("p1.run1.bin_high_n", hib["n"], "swaps", "derived", "highest E[X] bin")
fact("p1.run1.first_search_min", (ts(PERF["run1"]["first_search_utc"]) - L1["v0"]) / 60, "min", "measured", f"{SRC_PERF}:run1 first_search_utc - v0")

# Run 1 stale per swap, observed and model, and run 5.
fact("p1.run1.stale_per_swap", L1["verd"]["stale"] / 1024, "messages/swap", "derived", "stale / 1,024")
fact("p1.run1.lambda_mean", lam_total / 1023, "matches/s", "derived", "mean over swaps of L x K / 2^52")
# In chain mode a task reports every match (no solved mask), so its messages follow the law of
# matches: E = tries x K / 2^D. Interval: the exact (Garwood) Poisson interval on the count,
# the method the report states for every observed/expected ratio.


def _pois_cdf(k, mu):
    """P(X <= k) for X ~ Poisson(mu), summed in log space (exact to float precision)."""
    lm = math.log(mu)
    return math.fsum(math.exp(-mu + i * lm - math.lgamma(i + 1)) for i in range(k + 1))


def garwood(k, conf=0.95):
    """Exact Poisson interval for a count k: P(X >= k | lo) = P(X <= k | hi) = (1 - conf) / 2."""
    a = (1 - conf) / 2

    def solve(f, lo, hi):
        for _ in range(200):
            mid = (lo + hi) / 2
            if f(mid):
                hi = mid
            else:
                lo = mid
        return (lo + hi) / 2

    span = 10 * math.sqrt(k + 1) + 10
    lo = 0.0 if k == 0 else solve(lambda m: 1 - _pois_cdf(k - 1, m) >= a, max(1e-9, k - span), k)
    hi = solve(lambda m: _pois_cdf(k, m) <= a, k + 1e-9, k + span)
    return lo, hi


for key in ("run1", "run5"):
    D = BY[key]["D"]
    e = FACTS[f"p1.{key}.tries_searched"]["value"] * K_ALL / 2 ** D
    n_obs = LIVEDATA[key]["msgs"]
    fact(f"p1.{key}.matches_expected", e, "matches", "derived", f"tries_searched x K / 2^{D}")
    fact(f"p1.{key}.matches_ratio", n_obs / e, "observed/expected", "derived", "messages / matches_expected")
    g_lo, g_hi = garwood(n_obs)
    fact(f"p1.{key}.matches_ratio_lo", g_lo / e, "observed/expected", "derived", "exact (Garwood) Poisson 95% interval on the count (count only; tries are estimated in part)")
    fact(f"p1.{key}.matches_ratio_hi", g_hi / e, "observed/expected", "derived", "exact (Garwood) Poisson 95% interval on the count (count only; tries are estimated in part)")
e_as = FACTS["p1.run1.matches_expected"]["value"] - 1024 - stale_pred
fact("p1.run1.already_pred", e_as, "messages", "derived", "matches_expected - 1,024 accepted - stale_pred")
fact("p1.run1.already_ratio", L1["verd"]["already_solved"] / e_as, "observed/expected", "derived", "already_solved / already_pred")
fact("p1.law.cK", C_EW * K_ALL, "matches", "derived", "c x K: expected matches over one E[W] of tries")

# Decisions: times and numbers quoted from the ledger and the build timeline.
TL = f"{FB}/build/timeline.csv"
doc("p1.time.decide_rotate", "~16:30", "UTC", "measured", TL, "Owner decision (~16:30): make v a rotating list")
doc("p1.time.decide_norepeat", "~16:45", "UTC", "measured", TL, "Owner decision (~16:45): v must never repeat")
doc("p1.time.budget2", "~18:15", "UTC", "measured", TL, "Owner grants a second $100 budget for phase 2 (~18:15)")
doc("p1.time.unattended", "18:30", "UTC", "measured", TL, "Owner: 12 hours unattended; deadline ~06:30 UTC 2026-12-22")
doc("p1.time.phase2_start", "18:35", "UTC", "measured", TL, "Phase 2 starts: five agents dispatched 18:35-18:45")
doc("p1.time.spec_approved", "13:57", "UTC", "measured", TL, "2026-12-21T13:57:34Z,Spec approved (bf1353d)")
doc("p1.time.close", "23:18", "UTC", "measured", LEDGER, "23:18 UTC phase-1 D=56 (20261221-175959-dcc264) SUCCEEDED")
doc("p1.time.pass_fix", "15:38", "UTC", "measured", TL, "2026-12-21T15:38:38Z,Fix 948c191")
doc("p1.time.cap_fix", "18:06", "UTC", "measured", TL, "2026-12-21T18:06:14Z,Fix 24d9a86")
doc("p1.time.salad_fix", "16:21", "UTC", "measured", TL, "2026-12-21T16:21:14Z,Fix d601fce")
doc("p1.ledger.rl13_min", 14, "min", "measured", LEDGER, "Ruling R-L13: run 5 launched after 14 healthy minutes of run 1 (not 30)")
doc("p1.ledger.rl13_planned_min", 30, "min", "projected", LEDGER, "Ruling R-L13: run 5 launched after 14 healthy minutes of run 1 (not 30)")
doc("p1.ledger.rl17_solved_pct", 55, "%", "measured", LEDGER, "Ruling R-L17: run 1 (chain D=52, ~55% solved")
doc("p1.ledger.rl12_rate_ratio", 1.43, "ratio", "measured", LEDGER, "5080 measured 0.561 G/s (1.43x the 4080)")
doc("p1.ledger.rl20_wait_h", 1, "h", "projected", LEDGER, "waiting ~1 h for the fix would end later (1 h + ~2.1 h at 30 cards vs ~2.9 h at ~22 now)")
doc("p1.ledger.rl10_low_price", 0.163, "USD/h", "measured", LEDGER, "Salad: RTX 4080 batch availability 0 (low 175 $0.163/h")
doc("p1.ledger.r1_asked_note", "12 + ~15% for slow boots", "text", "measured", LEDGER, "14 x RTX 5080 (12 + ~15% for slow boots, per the analysis)")

# --------------------------------------------------------------------------------------------
# Solved groups against tries (in units of E[W]) for the five runs that reached the goal.
DS_rows = []
ATT = read_csv(f"{FB}/perf/data/attempts.csv")
for key in ["r1", "run3", "scale", "d56", "run1"]:
    r = BY[key]
    L = LIVEDATA[key]
    lab = r["perf"]
    ew = D_OF[r["D"]]
    pts = []
    if lab in SOLVE_T:
        # the audited per-solution tries (perf runs.py tries_until), at its solution grid
        for n in sorted(SOLVE_T[lab]):
            pts.append((n, float(SOLVE_T[lab][n]["cum_tries_searched"]) / ew))
        assert pts[-1][0] == 1024
    else:
        # run 1 is not in solve_times.csv: integrate the attempts' search intervals x rate
        iv = [(ts(a["search_start_utc"]), ts(a["search_end_utc"]), float(a["rate_used"]))
              for a in ATT if a["run"] == lab and a["search_start_utc"] and a["rate_used"]]
        def tu(t):
            return sum(rt * max(0.0, min(b, t) - a) for a, b, rt in iv)
        for n, g, at in L["acc"]:
            if n == 1 or n % 4 == 0 or n >= 1000:
                pts.append((n, tu(at) / ew))
        fact("p1.run1.attempts_total_over_mid", tu(1e12) / FACTS["p1.run1.tries_searched"]["value"], "ratio", "derived",
             "sum over facts/perf/data/attempts.csv run1 of rate_used x search interval / tries_searched_mid")
    assert len(pts) <= 400
    for n, x in pts:
        e, sd = expected_solved(x)
        DS_rows.append([r["label"], rnd(x, 5), n, rnd(e, 5), rnd(max(0.0, e - 1.96 * sd), 5), rnd(min(1024.0, e + 1.96 * sd), 5)])
    x1000 = [x for n, x in pts if n == 1000][0]
    fact(f"p1.{key}.x_at_1000", x1000, "x E[W]", "derived", "tries searched at solution 1,000 / E[W]")
    e1000, sd1000 = expected_solved(x1000)
    fact(f"p1.{key}.exp_at_1000", e1000, "groups", "derived", "expected groups solved at the tries of solution 1,000")
    fact(f"p1.{key}.x_at_512", [x for n, x in pts if n == 512][0], "x E[W]", "derived", "tries searched at solution 512 / E[W]")
# where the law puts solution 512 and 1,000 (median tries for that many solved, from E S = k)
def x_for(k):
    lo, hi = 0.0, 5.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if expected_solved(mid)[0] < k:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2
# P1-F4: the four D=52 runs as series against tries searched / E[W], and the law (the same curve and
# band for every N = 1,024 run in these units), drawn at run 1's points. P1-D56 is left out: its
# basis in the report is the calibrated work (en.prior.P1.*), drawn in the endings part.
F4_NAMES = {"run 1": "chain run 1", "R1": "rotate R1", "run 3": "rotate run 3", "scale": "rotate scale"}
rows = [[F4_NAMES[r[0]], r[1], r[2], None, None] for r in DS_rows if r[0] in F4_NAMES]
# the law's curve stops where its expected count is within half a group of 1,024: past that it is a flat
# line at 1,024 that read as a connector between the rotate runs' ends and chain run 1's (round 2c)
LAW_NAME = "the law's expected count"
rows += [[LAW_NAME, r[1], r[3], r[4], r[5]] for r in DS_rows if r[0] == "run 1" and r[3] <= 1023.5]
DS["p1_solved_vs_work_long"] = {
    "note": ("The phase-1 D=52 runs of p1_solved_vs_work (run 1 in chain mode; R1, run 3 and scale in rotate mode) "
             "as one series per run: groups solved against tries searched / E[W]; series 'the law's expected count': the "
             "expected count and its 95% band (+-1.96 sd) at run 1's points up to an expected count of 1,023.5, the "
             "same curve for every run of 1,024 groups. "
             "P1-D56 is in p1_solved_vs_work."),
    "columns": ["series", "tries_over_ew", "solved", "lo", "hi"],
    "rows": rows,
}
fact("p1.law.x_for_512", x_for(512), "x E[W]", "derived", "x at which E S = 512")
fact("p1.law.x_for_1000", x_for(1000), "x E[W]", "derived", "x at which E S = 1,000")
DS["p1_solved_vs_work"] = {
    "note": ("Groups solved against tries searched, in units of the law's mean total E[W] = 1.9858e-3 x 2^D "
             "(D=52: 2^43.02; D=56: 2^47.02). Rotate runs: cumulative tries searched at solutions 1, 2, 4, 8, every "
             "8th and every solution from 1,000, as audited in facts/perf/data/solve_times.csv (estimated share of "
             "the run's tries: R1 30%, run 3 62%, scale 100%, P1-D56 4%). Run 1 (not in that file): the attempts' "
             "search intervals x rate from facts/perf/data/attempts.csv, integrated to each accepted solution's time "
             "in live/log.jsonl (every fourth solution and every one from 1,000). Expected and band: "
             "E S = sum_g (1 - exp(-x c m_g)) and +-1.96 sd, sd^2 = sum_g p_g (1 - p_g), with c = 1.9858e-3 and the "
             "1,024 group sizes of key_seed 1 (facts/stats/data/group_exposure_by_run.csv); the same curve for every D."),
    "columns": ["run", "tries_over_ew", "solved", "expected", "band_lo", "band_hi"],
    "rows": DS_rows,
}

# --------------------------------------------------------------------------------------------
# P1-D56 through time (minutes since version 0).
Ld = LIVEDATA["d56"]
f = tries_fn("P1-D56")
t0p = ts(PERMIN["P1-D56"][0]["t_utc"])
acc_t = [at - t0p for n, g, at in Ld["acc"]]
rows = []
goal_s = acc_t[-1]
last_full = int(goal_s // 60)
for row in PERMIN["P1-D56"]:
    i = int(row["minute"])
    t = 60.0 * i
    if t > goal_s:
        break
    obs = sum(1 for a in acc_t if a <= t)
    e, sd = expected_solved(f(t) / D_OF[56])
    rows.append([i * 1.0, obs, rnd(e, 5), rnd(max(0.0, e - 1.96 * sd), 5), rnd(min(1024.0, e + 1.96 * sd), 5),
                 rnd(float(row["machines_searching"]), 4)])
e, sd = expected_solved(f(goal_s) / D_OF[56])
rows.append([rnd(goal_s / 60, 6), 1024, rnd(e, 5), rnd(max(0.0, e - 1.96 * sd), 5), rnd(min(1024.0, e + 1.96 * sd), 5),
             rnd(float(PERMIN["P1-D56"][last_full]["machines_searching"]), 4)])
assert len(rows) <= 400
DS["p1_d56_solved_t"] = {
    "note": ("P1-D56 (20261221-175959-dcc264, D=56 rotate): groups solved at each whole minute after the "
             "version-0 publish (rotate-run/runs/20261221-175959-dcc264/live/log.jsonl accepted verdicts), "
             "and the expected count given the tries searched by then (facts/perf/data/fleet_per_minute.csv "
             "cum_tries_searched, 4% estimated), E S = sum_g (1 - exp(-T m_g / 2^56)) with the 1,024 group "
             "sizes, band +-1.96 sd. Last row: the final solution at 312.55 min. Aux: machines searching "
             "(minute average)."),
    "columns": ["minute", "solved", "expected", "band_lo", "band_hi", "machines_searching"],
    "rows": rows,
}
# P1-F3: groups still open, on a log axis. The expected open count is computed directly as
# sum_g exp(-x c m_g) (not 1,024 minus a rounded solved count, which loses the tail); the band is
# the solved band turned over (open_lo = 1,024 - band_hi, open_hi = 1,024 - band_lo). Values below
# the axis floor 2^-6 are stored at the floor, so a 0 is drawn there.
OPEN_FLOOR = 2.0 ** -6


def expected_open(x):
    m = 0.0
    v = 0.0
    for size in SIZES.values():
        qg = math.exp(-x * C_EW * size)
        m += qg
        v += qg * (1 - qg)
    return m, math.sqrt(v)


def _fl(v):
    return max(OPEN_FLOOR, rnd(v, 4))


rows = []
for row in DS["p1_d56_solved_t"]["rows"][:-1]:
    t = 60.0 * row[0]
    eo, sdo = expected_open(f(t) / D_OF[56])
    rows.append([row[0], _fl(1024 - row[1]), _fl(eo), _fl(max(0.0, eo - 1.96 * sdo)), _fl(min(1024.0, eo + 1.96 * sdo)), row[5]])
last = DS["p1_d56_solved_t"]["rows"][-1]
eo, sdo = expected_open(f(goal_s) / D_OF[56])
rows.append([last[0], _fl(1024 - last[1]), _fl(eo), _fl(max(0.0, eo - 1.96 * sdo)), _fl(min(1024.0, eo + 1.96 * sdo)), last[5]])
DS["p1_d56_open_t"] = {
    "note": ("P1-D56: groups still open (1,024 - solved) at each whole minute after the version-0 publish and at the "
             "last solution (312.57 min), from p1_d56_solved_t; expected open = sum_g exp(-T m_g / 2^56) for the tries "
             "searched by then (facts/perf/data/fleet_per_minute.csv, 4% estimated), computed at full precision; "
             "band = expected -/+ 1.96 sd (sd^2 = sum_g p_g (1 - p_g)), the solved band turned over. Values below "
             "2^-6 (the figure's axis floor) are stored as 2^-6; the observed count is 0 only in the last row. Aux: "
             "machines searching (minute average)."),
    "columns": ["minute", "open", "expected_open", "open_lo", "open_hi", "machines_searching"],
    "rows": rows,
}


# points the text uses
def at_min(mn):
    t = mn * 60
    obs = sum(1 for a in acc_t if a <= t)
    e, sd = expected_solved(f(t) / D_OF[56])
    return obs, e, sd
t1021 = acc_t[1020]
fact("p1.d56.t1021_min", t1021 / 60, "min", "measured", "log.jsonl solution 1,021")
fact("p1.d56.t1023_min", acc_t[1022] / 60, "min", "measured", "log.jsonl solution 1,023")
e1021, sd1021 = expected_solved(f(t1021) / D_OF[56])
fact("p1.d56.exp_at_1021", e1021, "groups", "derived", "expected solved at the tries searched when solution 1,021 came")
fact("p1.d56.x_at_1021", f(t1021) / D_OF[56], "x E[W]", "derived", "tries searched at solution 1,021 / E[W]")
fact("p1.d56.last3_min", (goal_s - t1021) / 60, "min", "measured", "solution 1,021 -> 1,024")
fact("p1.d56.last_gap_s", goal_s - acc_t[1022], "s", "measured", "solution 1,023 -> 1,024")
# expected wait for the last three open groups at the end-phase fleet rate
open3 = [g for g in SIZES if g not in {gg for n, gg, at in Ld["acc"][:1021]}]
assert len(open3) == 3
last30 = float(EXPT["P1-D56"]["last30min_rate_G"]) * 1e9
lam3 = [last30 * SIZES[g] / 2 ** 56 for g in open3]
# E[max of 3 independent exponentials] by inclusion-exclusion
from itertools import combinations
emax = 0.0
for k in range(1, 4):
    for c in combinations(lam3, k):
        emax += (-1) ** (k + 1) / sum(c)
fact("p1.d56.last3_exp_min", emax / 60, "min", "derived", "E[max] of the three open groups' exponential waits at the last 30 min fleet rate (facts/perf/data/run_expected_time.csv last30min_rate_G)")
fact("p1.d56.law_end3_min", t1021 / 60 + emax / 60, "min", "derived",
     "minute at which the law's mean puts the end, from solution 1,021: p1.d56.t1021_min + p1.d56.last3_exp_min")
fact("p1.d56.last30_rate_g", last30 / 1e9, "G tries/s", "derived", "facts/perf/data/run_expected_time.csv:P1-D56 last30min_rate_G")
fact("p1.d56.open3_groups", ", ".join(str(g) for g in sorted(open3)), "groups", "measured", "groups not among the first 1,021 solutions")
fact("p1.d56.open3_keys", ", ".join(str(SIZES[g]) for g in sorted(open3)), "keys", "derived", "facts/stats/data/group_exposure_by_run.csv")
tsrch_d56 = FACTS["p1.d56.tries_searched"]["value"]
e_end, sd_end = expected_solved(tsrch_d56 / D_OF[56])
fact("p1.d56.exp_open_end", 1024 - e_end, "groups", "derived", "expected groups still open after the run's tries searched")

# --------------------------------------------------------------------------------------------
# Latency per live run (raw logs).
rows = []
for key in LIVE:
    L = LIVEDATA[key]
    lab = BY[key]["label"]
    for direction, xs in (("up", L["up"]), ("down", L["down"])):
        rows.append([lab, direction, len(xs), rnd(q(xs, 0.1), 4), rnd(q(xs, 0.5), 4),
                     rnd(q(xs, 0.9), 4), rnd(max(xs), 4), len(STATE[key]["machines"])])
DS["p1_latency"] = {
    "note": ("Live-path latency per phase-1 live run, from each run's live/log.jsonl. Up: referee commit ('at' of "
             "the call line) minus the worker's read of the message line ('read_at'), one value per message. "
             "Down: the 'seen' records, publish of a version to the worker writing it into LAB_LIVE_IN, one value "
             "per machine and version. Quantiles by linear interpolation. Machines = machines rented in the run."),
    "columns": ["run", "direction", "n", "p10_s", "median_s", "p90_s", "max_s", "machines"],
    "rows": rows,
}

# --------------------------------------------------------------------------------------------
# Messages per solution by verdict.
rows = []
for key in LIVE:
    L = LIVEDATA[key]
    n_acc = len(L["acc"])
    for vk in ("accepted", "stale", "already_solved"):
        rows.append([BY[key]["label"], vk.replace("_", " "), round(L["verd"].get(vk, 0) / n_acc, 2), L["verd"].get(vk, 0)])
    assert L["verd"].get("invalid", 0) == 0 and L["verd"].get("duplicate", 0) == 0
DS["p1_verdicts"] = {
    "note": ("Referee verdicts per accepted solution (rounded to 0.01) in each phase-1 live run (live/log.jsonl call lines). "
             "No run had an invalid or duplicate verdict. Chain runs: run 0 (Vast, RunPod), run 1, run 5, Salad "
             "fix check; rotate runs: R0, R1, run 3, R0b, P1-D56, scale. Run 5 was cancelled at 226 solutions."),
    "columns": ["run", "verdict", "per_solution", "count"],
    "rows": rows,
}

# --------------------------------------------------------------------------------------------
# Projections recorded before each run (documents), the expectation for the fleet that ran, observed.
proj = {}
proj["run1"] = (doc("p1.proj.run1_overlap_h", 2.12, "h", "projected", f"{R20}/probe-analysis.md", "| 1 (D52) | 2.12 h $8.1 / 2.38 h $9.0 |"),
                doc("p1.proj.run1_additive_h", 2.38, "h", "projected", f"{R20}/probe-analysis.md", "| 1 (D52) | 2.12 h $8.1 / 2.38 h $9.0 |"))
doc("p1.proj.run1_overlap_usd", 8.1, "USD", "projected", f"{R20}/probe-analysis.md", "| 1 (D52) | 2.12 h $8.1 / 2.38 h $9.0 |")
doc("p1.proj.run1_additive_usd", 9.0, "USD", "projected", f"{R20}/probe-analysis.md", "| 1 (D52) | 2.12 h $8.1 / 2.38 h $9.0 |")
doc("p1.proj.run1_spec_h", "2.0–2.2", "h", "projected", SPEC_LT, "simulated at **about 2.0-2.2 h**")
doc("p1.proj.run1_spec_usd", 7.2, "USD", "projected", SPEC_LT, "about **$7.2** for twelve 4080s")
doc("p1.proj.run1_spec_msgs", 50000, "messages", "projected", SPEC_LT, "about 50,000 in all")
doc("p1.proj.spec_rate", 0.62, "G tries/s", "projected", SPEC_LT, "**about 0.62 G tries/s** (0.49 with our own multiply)")
doc("p1.proj.spec_rate_own", 0.49, "G tries/s", "projected", SPEC_LT, "**about 0.62 G tries/s** (0.49 with our own multiply)")
doc("p1.proj.spec_rtt", "6–7", "s", "projected", SPEC_LT, "Expected round trip with these numbers: about 6-7 s typical")
doc("p1.proj.spec_rtt_worst", 10, "s", "projected", SPEC_LT, "Expected round trip with these numbers: about 6-7 s typical")
doc("p1.proj.spec_pass12", 0.6, "s", "projected", SPEC_LT, "about 0.6 s of 2 s at 12")
doc("p1.proj.spec_pass30", 1.5, "s", "projected", SPEC_LT, "machines, about 1.5 s at 30)")
doc("p1.proj.run5_spec_h", 7.3, "h", "projected", SPEC_LT, "the rate and the tail of the swap times over a 7 h run | about 7.3 h, $24 | $32 |")
doc("p1.proj.run5_spec_usd", 24, "USD", "projected", SPEC_LT, "the rate and the tail of the swap times over a 7 h run | about 7.3 h, $24 | $32 |")
doc("p1.proj.run5_rl12_h", "6.6–7.8", "h", "projected", LEDGER, "Ruling R-L12: RUN 5 on Vast RTX 5080 x12")
doc("p1.proj.run5_rl12_usd", "23–29", "USD", "projected", LEDGER, "Ruling R-L12: RUN 5 on Vast RTX 5080 x12")
doc("p1.proj.run5_midrun_h", 8.5, "h", "projected", f"{R20}/run1-run5-midrun.md", "Run 5 (context only): at its measured fleet rate chain mode would have taken about 8.5 h")
doc("p1.proj.run1_mid_p50_h", 2.16, "h", "projected", f"{R20}/run1-run5-midrun.md", "| additive, p5 / p50 / p95 | 1.06 / 1.20 / 1.46 h |")
doc("p1.proj.run1_mid_p5_h", 2.02, "h", "projected", f"{R20}/run1-run5-midrun.md", "| additive, p5 / p50 / p95 | 1.06 / 1.20 / 1.46 h |")
doc("p1.proj.run1_mid_p95_h", 2.42, "h", "projected", f"{R20}/run1-run5-midrun.md", "| additive, p5 / p50 / p95 | 1.06 / 1.20 / 1.46 h |")
doc("p1.proj.run1_mid_usd", 5.3, "USD", "projected", f"{R20}/run1-run5-midrun.md", "near **$5.3 (range 4.9-5.9)**")
proj["r1"] = (doc("p1.proj.r1_lo_h", 0.45, "h", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x12 | 12 x 5080 Vast | 0.43 h | 0.45 / **0.51** / 0.68 h |"),
              doc("p1.proj.r1_mid_h", 0.51, "h", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x12 | 12 x 5080 Vast | 0.43 h | 0.45 / **0.51** / 0.68 h |"),
              doc("p1.proj.r1_hi_h", 0.68, "h", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x12 | 12 x 5080 Vast | 0.43 h | 0.45 / **0.51** / 0.68 h |"))
doc("p1.proj.r1_usd", 1.71, "USD", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x12 | 12 x 5080 Vast | 0.43 h | 0.45 / **0.51** / 0.68 h | 1.40 / **1.71** / 2.38 |")
doc("p1.proj.r1_usd_lo", 1.40, "USD", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x12 | 12 x 5080 Vast | 0.43 h | 0.45 / **0.51** / 0.68 h | 1.40 / **1.71** / 2.38 |")
doc("p1.proj.r1_usd_hi", 2.38, "USD", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x12 | 12 x 5080 Vast | 0.43 h | 0.45 / **0.51** / 0.68 h | 1.40 / **1.71** / 2.38 |")
proj["run3"] = (doc("p1.proj.run3_lo_h", 0.23, "h", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x30 | 30 x 5080 mix | 0.17 h | 0.23 / **0.31** / 0.44 h |"),
                doc("p1.proj.run3_mid_h", 0.31, "h", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x30 | 30 x 5080 mix | 0.17 h | 0.23 / **0.31** / 0.44 h |"),
                doc("p1.proj.run3_hi_h", 0.44, "h", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x30 | 30 x 5080 mix | 0.17 h | 0.23 / **0.31** / 0.44 h |"))
doc("p1.proj.run3_usd", 3.20, "USD", "projected", f"{R20}/run1-run5-midrun.md", "| D=52 x30 | 30 x 5080 mix | 0.17 h | 0.23 / **0.31** / 0.44 h | 2.18 / **3.20** / 4.89 |")
doc("p1.proj.d56_x12_h", 6.85, "h", "projected", f"{R20}/run1-run5-midrun.md", "| D=56 x12 | 12 x 5080 Vast | 6.77 h | 6.29 / **6.85** / 7.83 h |")
doc("p1.proj.d56_x12_usd", 20.9, "USD", "projected", f"{R20}/run1-run5-midrun.md", "| D=56 x12 | 12 x 5080 Vast | 6.77 h | 6.29 / **6.85** / 7.83 h | 19.1 / **20.9** / 24.0 |")
doc("p1.proj.d56_x24_h", 3.6, "h", "projected", f"{R20}/run1-run5-midrun.md", "24 cards would be about 3.6 h for about $21.5")
doc("p1.proj.d56_x24_usd", 21.5, "USD", "projected", f"{R20}/run1-run5-midrun.md", "24 cards would be about 3.6 h for about $21.5")
proj["d56"] = doc("p1.proj.d56_rl20_h", 2.9, "h", "projected", LEDGER, "Ruling R-L20: start the D=56 run now")
doc("p1.proj.rot_d52_h", 0.6, "h", "projected", SPEC_ROT, "4080 ~0.6 h instead of ~2.2 h")
doc("p1.proj.rot_d56_gain", 25, "%", "projected", SPEC_ROT, "4080 ~0.6 h instead of ~2.2 h; D=56 ~25% faster")
doc("p1.proj.r0_search_s", 176, "s", "projected", LEDGER, "266 s loop start -> last solution (search alone predicted 176 s")
doc("p1.r0.loop_to_last_s", 266, "s", "measured", LEDGER, "266 s loop start -> last solution (search alone predicted 176 s")
doc("p1.proj.r1_search_s", 1756, "s", "projected", f"{R20}/spend.md", "1,567 s v0->last solution vs 1,756 s search-alone predicted")
doc("p1.proj.d56_search_s", 11217, "s", "projected", f"{R20}/spend.md", "11,217 s search-alone predicted at the measured 11.8 G/s")
fact("p1.proj.r1_search_corr_s", 1902, "s", "derived", "facts/stats/claims.csv:M7 (note: right expectation 7.7% higher)")
fact("p1.proj.d56_search_corr_s", 12152, "s", "derived", "facts/stats/claims.csv:M7 (note: right expectation 7.7% higher)")
fact("p1.proj.scale_h", "not recorded", "h", "projected", "ledger R-L21 states a budget ($8) and the questions, no time projection")

rows = []
order = [("run1", "run 1 (chain)"), ("r1", "R1"), ("run3", "run 3"), ("scale", "scale"), ("d56", "P1-D56")]
for key, lab in order:
    obs = FACTS[f"p1.{key}.goal_min"]["value"]
    if key == "run1":
        lo, hi = proj["run1"]
        rows.append([lab, "projection before the run", rnd((lo + hi) / 2 * 60, 4), rnd(lo * 60, 4), rnd(hi * 60, 4)])
        rows.append([lab, "chain model for this fleet", rnd(FACTS["p1.run1.model_min"]["value"], 4),
                     rnd(FACTS["p1.run1.model_min"]["value"] - 1.96 * FACTS["p1.run1.sd_search_min"]["value"], 4),
                     rnd(FACTS["p1.run1.model_min"]["value"] + 1.96 * FACTS["p1.run1.sd_search_min"]["value"], 4)])
    else:
        if key in ("r1", "run3"):
            lo, mid, hi = proj[key]
            rows.append([lab, "projection before the run", rnd(mid * 60, 4), rnd(lo * 60, 4), rnd(hi * 60, 4)])
        elif key == "d56":
            rows.append([lab, "projection before the run", rnd(proj["d56"] * 60, 4), None, None])
        rows.append([lab, "law for this fleet", rnd(FACTS[f"p1.{key}.exp_mean_min"]["value"], 4),
                     rnd(FACTS[f"p1.{key}.exp_p05_min"]["value"], 4), rnd(FACTS[f"p1.{key}.exp_p95_min"]["value"], 4)])
    rows.append([lab, "observed", rnd(obs, 5), None, None])
DS["p1_completion"] = {
    "note": ("Time from the version-0 publish to the last solution, in minutes. Observed: live/log.jsonl. "
             "Projection before the run: run 1 research/20-live-tasks/probe-analysis.md (12 x RTX 4080, overlap "
             "and additive chain models; the point is their midpoint); R1 and run 3 run1-run5-midrun.md 6b "
             "(low / mid / high, made for 12 and 30 cards); P1-D56 ledger ruling R-L20 (about 2.9 h at about 22 "
             "cards, no range); scale: none recorded. Law for this fleet: the time at which the fleet's actual "
             "cumulative tries reach the mean and the 5th and 95th percentiles of the tries the law needs "
             "(facts/perf/data/run_expected_time.csv; extrapolated at the last 30 minutes' rate where beyond the "
             "run). Chain model for this fleet: time to solution 1 plus the sum over later swaps of R + E[X], with R "
             "fitted on the same run."),
    "columns": ["run", "kind", "minutes", "lo", "hi"],
    "rows": rows,
}

# --------------------------------------------------------------------------------------------
# Money per run, and $ per 2^40 tries.
rows, rows2 = [], []
for key in MAIN:
    lab = BY[key]["label"]
    rows.append([lab, "budget", FACTS[f"p1.{key}.budget"]["value"]])
    rows.append([lab, "accounted spend (lab)", round(FACTS[f"p1.{key}.spent"]["value"], 2)])
    rows.append([lab, "machine time", round(FACTS[f"p1.{key}.machine_usd"]["value"], 2)])
    rows2.append([lab, "machine time", round(FACTS[f"p1.{key}.usd2p40_machine"]["value"], 3)])
    rows2.append([lab, "accounted (with assumed tails)", round(FACTS[f"p1.{key}.usd2p40_accounted"]["value"], 3)])
DS["p1_spend"] = {
    "note": ("Budget (fleet_spec.json budget_usd), the lab's accounted spend (manifest fleet.spent_usd: billed $/h x "
             "rented time + an assumed billing tail per machine, Vast 600 s, Salad 1,860 s) and machine time alone "
             "(facts/perf/data/run_summary.csv machine_usd), in USD. Run 5 was cancelled at 226 of 1,024 groups."),
    "columns": ["run", "basis", "usd"],
    "rows": rows,
}
DS["p1_usd_per_2p40"] = {
    "note": ("Cost per 2^40 tries searched, converted from facts/perf/data/run_summary.csv "
             "usd_machine_per_1e12_searched and usd_accounted_per_1e12_searched (x 2^40 / 1e12 = 1.0995). Tries "
             "searched include an estimated share for attempts with no result (R1 30%, run 3 62%, scale 100%). "
             "Salad's price is its list price (assumed billed); tails are assumptions."),
    "columns": ["run", "basis", "usd_per_2p40"],
    "rows": rows2,
}

# --------------------------------------------------------------------------------------------
# Quoted facts from the run-0 and mid-run analyses, the reports and the ledger.
RUN0 = f"{R20}/run0.md"
MID = f"{R20}/run1-run5-midrun.md"
P1R = f"{R20}/phase1-report.md"
for nm, val, needle in (
        ("rtt_vast", 6.5, "| Vast | **6.5 s** | 8.0 | 9.0 |"), ("rtt_vast_p90", 8.0, "| Vast | **6.5 s** | 8.0 | 9.0 |"),
        ("rtt_runpod", 5.0, "| RunPod | **5.0 s** | 6.5 | 38 (one hand-off) |"),
        ("rtt_runpod_p90", 6.5, "| RunPod | **5.0 s** | 6.5 | 38 (one hand-off) |"),
        ("interval_vast", 8.95, "| swap interval (total) | 8.95 |"), ("interval_runpod", 6.71, "| swap interval (total) | 8.95 | 23.0 | 48.9 | 6.71 |"),
        ("down_vast", 2.45, "| (d) down: publish -> first sighting | 2.45 |"), ("down_runpod", 2.36, "| (d) down: publish -> first sighting | 2.45 | 3.45 | 3.96 | 2.36 |"),
        ("switch_vast", 0.14, "| (e) switch: sighting -> new chains running | 0.14 |"), ("switch_runpod", 0.42, "| (e) switch: sighting -> new chains running | 0.14 | 0.32 | 0.44 | 0.42 |"),
        ("search_vast", 1.53, "| (a) search on the GPU (switch -> found) | 1.53 |"), ("search_runpod", 1.53, "| (a) search on the GPU (switch -> found) | 1.53 | 6.0 | 27 | 1.53 |"),
        ("b1_vast", 1.10, "| (b1) up, file: found -> worker reads | 1.10 |"), ("b1_runpod", 0.42, "| (b1) up, file: found -> worker reads | 1.10 | 2.26 | 3.12 | 0.42 |"),
        ("b2_vast", 2.40, "| (b2) up, transport: read -> loop has it | 2.40 |"), ("b2_runpod", 1.50, "| (b2) up, transport: read -> loop has it | 2.40 | 3.93 | 32.3 | 1.50 |"),
        ("ref_vast", 0.17, "| (c) referee | 0.17 |"), ("ref_runpod", 0.17, "| (c) referee | 0.17 | 0.23 | 0.70 | 0.17 |"),
        ("down_min_vast", 1.39, "(min 1.39 / 1.32 over 61/62 sightings)"), ("down_min_runpod", 1.32, "(min 1.39 / 1.32 over 61/62 sightings)"),
        ("share_search_vast", 28, "| search (GPU waiting for a useful match) | 28% | 32% |"), ("share_search_runpod", 32, "| search (GPU waiting for a useful match) | 28% | 32% |"),
        ("share_up_vast", 41, "| up (b1+b2) | 41% (12 + 29) | 24% (5 + 19) |"), ("share_up_runpod", 24, "| up (b1+b2) | 41% (12 + 29) | 24% (5 + 19) |"),
        ("share_ref", 2, "| referee | 2% | 2% |"),
        ("blackout_vast_s", 54, "| sum of excess | **54 s of 737 s (7.4%)** |"), ("blackout_vast_pct", 7.4, "| sum of excess | **54 s of 737 s (7.4%)** |"),
        ("blackout_runpod_s", 28, "**28 s of 604 s (4.6%)**"), ("blackout_runpod_pct", 4.6, "**28 s of 604 s (4.6%)**"),
        ("stale_model_vast", 9.3, "1.43 x 6.5 = 9.3 per swap against 9.5 observed (610/64)"),
        ("stale_obs_vast", 9.5, "1.43 x 6.5 = 9.3 per swap against 9.5 observed (610/64)"),
        ("stale_model_runpod", 10, "2.0 x 5.0 = 10 against 11.7 (751/64)"), ("stale_obs_runpod", 11.7, "2.0 x 5.0 = 10 against 11.7 (751/64)"),
        ("rate_vast", 0.385, "| Vast 4080 | 0.385 G/s (p10-p90 0.383-0.386) | 0.393 | 98% |"),
        ("probe_vast", 0.393, "| Vast 4080 | 0.385 G/s (p10-p90 0.383-0.386) | 0.393 | 98% |"),
        ("rate_runpod", 0.550, "| RunPod 5080 | 0.550 G/s (0.549-0.551) | 0.561 | 98% |"),
        ("probe_runpod", 0.561, "| RunPod 5080 | 0.550 G/s (0.549-0.551) | 0.561 | 98% |"),
        ("switch_cost_s", 0.02, "the pow at every switch for all 4096 chains is below 0.02 s"),
        ("blackout_max_s", 35, "| **task-end blackouts**, 17-35 s |"), ("blackout_min_s", 17, "| **task-end blackouts**, 17-35 s |"),
        ("solution_share_vast", 7, "messages carry a solution"), ("solution_share_runpod", 6, "messages carry a solution"),
        ("idle_lo_pct", 11, "**11-19% of the GPU's time idle**"), ("idle_hi_pct", 19, "**11-19% of the GPU's time idle**"),
):
    doc(f"p1.run0.{nm}", val, "s" if not nm.startswith(("share", "blackout_vast_pct", "blackout_runpod_pct", "solution", "idle", "rate", "probe", "stale")) else (
        "%" if nm.startswith(("share", "solution", "idle")) or nm.endswith("pct") else ("G tries/s" if nm.startswith(("rate", "probe")) else "messages/swap")),
        "measured" if "model" not in nm else "derived", RUN0, needle)
doc("p1.run0.matches_per_task", "254, 246, 240 (Vast); 271, 269, 241, 249 (RunPod)", "matches", "measured", RUN0,
    "matches, and each task delivered 254, 246, 240 (Vast), 271, 269, 241, 249 (RunPod)")
for nm, val, needle, unit, basis in (
        ("R_run1_lo", 5.0, "Fitted round trip **R = 5.0-5.3 s in run 1, 5.9-6.4 s in run 5**", "s", "derived"),
        ("R_run1_hi", 5.3, "Fitted round trip **R = 5.0-5.3 s in run 1, 5.9-6.4 s in run 5**", "s", "derived"),
        ("R_run5_lo", 5.9, "Fitted round trip **R = 5.0-5.3 s in run 1, 5.9-6.4 s in run 5**", "s", "derived"),
        ("R_run5_hi", 6.4, "Fitted round trip **R = 5.0-5.3 s in run 1, 5.9-6.4 s in run 5**", "s", "derived"),
        ("overlap_pred_run5", 6.65, "predicts a mean of 6.65 s; measured", "s", "derived"),
        ("overlap_obs_run5", 9.4, "predicts a mean of 6.65 s; measured", "s", "measured"),
        ("m07_offset_s", 234, "Run 1 m07's clock is 234 s behind real time", "s", "measured"),
        ("util_run1", 0.950, "| **GPU utilisation** = kernel / (wall + gap) | **0.950** | **0.969** |", "fraction", "measured"),
        ("util_run5", 0.969, "| **GPU utilisation** = kernel / (wall + gap) | **0.950** | **0.969** |", "fraction", "measured"),
        ("idle_per_task_run1", 37.4, "| total idle | 37.4 s | 35.1 s |", "s", "measured"),
        ("idle_per_task_run5", 35.1, "| total idle | 37.4 s | 35.1 s |", "s", "measured"),
        ("run5_rate_vs_probe", -9.3, "| measured vs prediction | -0.3% | **-9.3%** |", "%", "measured"),
        ("run1_rate_vs_probe", -0.3, "| measured vs prediction | -0.3% | **-9.3%** |", "%", "measured"),
        ("run5_late_lo", 584, "then **584, 644, 704, 764 s**", "s", "measured"),
        ("run5_late_hi", 764, "then **584, 644, 704, 764 s**", "s", "measured"),
        ("run1_boot_lo", 80, "| run 1, 4080, 10 hosts | 60 s x6, 90 s x2, 150 s, 210 s (mean 94 s) | 18-56 s, median 28 s | 80-230 s |", "s", "measured"),
        ("run1_boot_hi", 230, "| run 1, 4080, 10 hosts | 60 s x6, 90 s x2, 150 s, 210 s (mean 94 s) | 18-56 s, median 28 s | 80-230 s |", "s", "measured"),
        ("run5_slow_worker_down", 7.5, "**run 5 m01 (cheapest, $0.196) has a down median of 7.5 s**", "s", "measured"),
        ("offers_4080", "2-5", "only 2-5 4080 offers were visible at any time", "offers", "measured"),
        ("run1_m09", -15, "**m09 at 0.326 (-15%)**", "%", "measured"),
):
    doc(f"p1.mid.{nm}", val, unit, basis, MID, needle)
doc("p1.d56.slices_from", "23:03", "UTC", "measured", P1R, "From 23:03 UTC the loop could no longer extend 4 machines' slices")
doc("p1.d56.slices_machines", 4, "machines", "measured", P1R, "From 23:03 UTC the loop could no longer extend 4 machines' slices")
doc("p1.d56.report_last3_exp_min", 46, "min", "estimated", P1R, "At the fleet's rate the last 3 are expected to take about 46 min")
doc("p1.d56.salad_listing_failures", 3, "events", "measured", P1R, "The Salad listing on the watcher failed briefly three times")
doc("p1.report.scale_msgs", 1060, "messages", "measured", P1R, "| scale `20261221-180908-dacfb4` | rotate | 32 x RTX 5080 (Salad batch) | eo | 18.0 min | $3.29 ($0.81 machine time) | 1,060 |")
doc("p1.report.run3_cards", "22 x RTX 5080 (17 Vast, 5 Salad; 30 asked)", "text", "measured", P1R, "22 x RTX 5080 (17 Vast, 5 Salad; 30 asked)")
doc("p1.report.d56_rate", 11.8, "G tries/s", "derived", P1R, "| Search-alone prediction at the measured fleet rate (11.8 G tries/s) |")
doc("p1.report.chain_x", 3.0, "x E[W]", "derived", P1R, "Run 1, in chain mode, needed 26.7e12 verified tries: 3.0x the average for D=52")
doc("p1.report.d56_verified_x", 1.43, "x E[W]", "derived", P1R, "| Verified tries | 204.5e12 (1.43x the D=56 average of 1.43e14) |")
doc("p1.report.up_label", "hit found -> referee", "text", "measured", P1R, "| Up: hit found -> referee |")
doc("p1.report.speedup", "5-8x", "ratio", "derived", P1R, "- 5-8x faster.")
doc("p1.salad.boot_s", 15, "s", "measured", P1R, "Its container starts 15 s after create.")
doc("p1.salad.ramp_min", 14.5, "min", "measured", f"{FB}/build/claims.csv", "B07,Salad ramp before the fix: time to rent 32 machines,14.5")
doc("p1.salad.offers_per_search", 4, "machines", "measured", P1R, "Salad gives 4 cards per search, with a search about every 2 min")
doc("p1.salad.price", 0.15, "USD/h", "assumed", P1R, "At batch priority it costs $0.15/h per RTX 5080")
doc("p1.salad.supply_batch", "46-89", "offers", "measured", P1R, "Salad showed 46-89 RTX 5080s at batch priority and 588 at low priority.")
doc("p1.vast.supply_5080", 18, "offers", "measured", P1R, "Vast had about 18 RTX 5080 offers and very few RTX 4080s.")
doc("p1.runpod.price_5080", "0.38-0.39", "USD/h", "measured", P1R, "RunPod had almost no RTX 4080 or 5080 stock, and its RTX 5080 cost $0.38-0.39/h.")
doc("p1.recheck.min", 18.6, "min", "measured", f"{FB}/build/claims.csv", "B04,Salad re-check run lost to the boot bug,0.1347 USD; 18.6 min")
doc("p1.saladfix.goal_ledger_s", 759, "s", "measured", f"{R20}/spend.md", "SUCCEEDED, goal reached (64/64) in 759 s")
doc("p1.r0b.rate", 0.633, "G tries/s", "measured", f"{R20}/spend.md", "mul_impl=eo at 0.633 G/s in-task (R0 mont32: 0.462)")
doc("p1.r0.rate", 0.462, "G tries/s", "measured", f"{R20}/spend.md", "mul_impl=eo at 0.633 G/s in-task (R0 mont32: 0.462)")
doc("p1.kernel.eo_5080", 28, "%", "measured", f"{R20}/spend.md", "eo +28%, eo16 +29% full")
doc("p1.kernel.eo_4080", 42, "%", "measured", f"{R20}/spend.md", "eo +42% full, eo16 +24%, r28 -8%")
doc("p1.chain.run1_d52_ledger_rate", 0.385, "G tries/s", "measured", f"{R20}/spend.md", "check_chain ok, 0.385 G/s per 4080")
doc("p1.ledger.run5_at_14min", 131, "groups", "measured", LEDGER, "Ruling R-L13: run 5 launched after 14 healthy minutes of run 1")
doc("p1.ledger.pass_capacity", 40, "machines", "estimated", LEDGER, "pass capacity ~40 in-flight machines")
doc("p1.ledger.offer_search_block_s", 19, "s", "measured", LEDGER, "CRITICAL 1: live passes blocked by main-thread tick work")
doc("p1.ledger.run1_offers_at_launch", 5, "offers", "measured", LEDGER, "RUN 1 supply: only 5 eligible Vast RTX 4080 offers at launch")
doc("p1.ledger.vast5080_offers", 17, "offers", "measured", LEDGER, "Vast supply 16:05 UTC (fleet filters, read-only search)")
doc("p1.ledger.salad_supply_1725", 78, "offers", "measured", LEDGER, "Salad supply 17:25 UTC (read-only): RTX 5080 batch 78 @ $0.15")
doc("p1.ledger.rl8_budget", 45, "USD", "projected", LEDGER, "Ruling R-L8: keep run 5 at D=56")
doc("p1.ledger.rl20_alt_h", 2.1, "h", "projected", LEDGER, "Ruling R-L20: start the D=56 run now")
doc("p1.ledger.rl21_quota", 46, "replicas", "measured", LEDGER, "Ruling R-L21: scaling run = D=52 rotate on Salad only")
doc("p1.ledger.phase2_budget", 100, "USD", "measured", LEDGER, "a SECOND $100 budget for experiments")
doc("p1.ledger.watcher_reserve", 3, "USD", "measured", LEDGER, "Concurrent budgets must fit what is left of $100 (minus $3 watcher reserve)")
doc("p1.mid.stale_eff_R_run1", 5.1, "s", "derived", MID, "stale / (accepted x lambda) = **5.1 s**")
doc("p1.mid.stale_eff_R_run5", 6.0, "s", "derived", MID, "| **6.0 s** (5.8-6.5) |")
doc("p1.mid.run5_stale_per_swap", 1.8, "messages/swap", "measured", MID, "Run 5 final: 226 accepted, 397 stale (1.8 per")
doc("p1.mid.clock_ok_hosts", 21, "hosts", "measured", MID, "21 of 22 hosts within +/-0.8 s of R2")
doc("p1.mid.epoch_switch_ms", 16, "ms", "estimated", MID, "about 55 modmults x 131,072 chains at 0.46 G/s = 16 ms (E)")
doc("p1.mid.epoch_switch_pct", 0.05, "%", "estimated", MID, "| epoch switch itself | `pow_all` restarts every chain")
doc("p1.mid.launch_edge_pct", 0.8, "%", "estimated", MID, "at most 0.25 s mean per 30 s epoch = **0.8%**")
doc("p1.mid.handoff_gap_run1", 14.4, "s", "measured", MID, "| hand-off gap | 14.4 s mean (median 12.6, 6.7-28, n=20) |")
doc("p1.arch.c6_already", 35, "messages", "measured", f"{FB}/stats/claims.csv", "C6,\"already_solved verdicts (races inside the feedback window), 4 D=56 runs")
doc("p1.arch.c6_expected", 30.2, "messages", "estimated", f"{FB}/stats/claims.csv", "C6,\"already_solved verdicts (races inside the feedback window), 4 D=56 runs")
doc("p1.endphase.found_to_referee", "3-5", "s", "measured", f"{FB}/build/architecture.md", "investigation measured hit found to referee at a median of 3-5 s and a maximum of 50 s")

# Configured intervals of the live channel (code defaults, from the audited architecture note).
ARCH = f"{FB}/build/architecture.md"
for nm, val, needle in (("launch_s", 0.5, "task launch ~0.5 s (`launch_s`)"), ("scan_s", 1, "worker outbox check 1 s"),
                        ("state_poll_s", 2, "state poll 2 s; loop pass 2 s"), ("pass_s", 2, "state poll 2 s; loop pass 2 s"),
                        ("result_poll_s", 5, "5 s; scheduled tick 30 s; offer search 120 s"),
                        ("tick_s", 30, "5 s; scheduled tick 30 s; offer search 120 s"),
                        ("offer_s", 120, "5 s; scheduled tick 30 s; offer search 120 s"),
                        ("epoch_s", 30, "epoch 30 s (`rotate_s`)")):
    doc(f"p1.cfg.{nm}", val, "s", "measured", ARCH, needle)
doc("p1.cfg.referee_budget_s", 10, "s", "measured", ARCH, "pure, stdlib only, 10 s budget per call")
doc("p1.cfg.line_bytes", 4096, "bytes", "measured", ARCH, "Limits: 4,096 bytes per line")
doc("p1.cfg.max_messages", 1000, "messages", "measured", ARCH, "1,000 messages per attempt")
doc("p1.cfg.io_workers", 8, "reads", "measured", ARCH, "Every `live_poll_s` (2 s) on a fixed rate, with its own R2 client and an 8-wide read pool")
doc("p1.cfg.poll_owner", 2, "s", "measured", SPEC_LT, "**every 2 s** (decided by the user)")
doc("p1.cfg.r2_dates", 15, "headers", "measured", ARCH, "each side takes the median of its last 15 R2 `Date` headers")
doc("p1.cfg.watcher_silence_min", 15, "min", "measured", ARCH, "destroys machines of a loop silent > 15 min")
# expected polling wait inside one round trip: half of each period on the path
half = 0.5 / 2 + 1 / 2 + 2 / 2 + 2 / 2 + 0.5 / 2
fact("p1.cfg.rtt_poll_wait", half, "s", "derived", "sum of half-periods on the round trip: launch 0.5, scan 1, pass 2, state poll 2, launch 0.5")
fact("p1.cfg.rtt_poll_wait_max", 2 * half, "s", "derived", "sum of the full periods on the round trip")
# Costs by workstream (audited build findings, money table).
BF = f"{FB}/build/findings.md"
for nm, needle, vals in (
        ("d56", "| 1 | Phase-1 D=56 rotate run | 24.55 | 23.50 | 0.39 | 0.67 |", (24.55, 23.50, 0.39, 0.67)),
        ("rot52", "| 1 | Rotate D=52 runs (R1, run 3, scale) | 8.53 | 4.31 | 2.87 | 1.35 |", (8.53, 4.31, 2.87, 1.35)),
        ("chain", "| 1 | Chain-mode runs (run 1; run 5, cancelled) | 8.40 | 7.41 | 0 | 0.99 |", (8.40, 7.41, 0, 0.99)),
        ("small", "| 1 | Tiny live runs and Salad checks; first GPU probes; phase-1 kernel probes; rotate tiny runs | 0.98 | 0.39 | 0.17 | 0.42 |", (0.98, 0.39, 0.17, 0.42)),
        ("watcher", "| 1 | Fleet watcher droplet (listed price × 13.3 h) | 0.12 | 0.12 | 0 | 0 |", (0.12, 0.12, 0, 0)),
        ("total", "| 1 | Phase 1 total | 42.58 | 35.72 | 3.42 | 3.44 |", (42.58, 35.72, 3.42, 3.44))):
    for col, v, basis in zip(("accounted", "machine", "salad_tail", "other_tail"), vals, ("derived", "derived", "assumed", "assumed")):
        doc(f"p1.cost.{nm}.{col}", v, "USD", basis, BF, needle)
fact("p1.cost.tails_total", 3.42 + 3.44, "USD", "assumed", "build/findings.md money table: Salad 3.42 + Vast/RunPod 3.44")
fact("p1.cost.share_of_cap", FACTS["p1.money.total_manifests"]["value"] / 100, "fraction", "derived", "phase-1 manifests total / $100 cap")
fact("p1.cost.other_total", FACTS["p1.money.small_runs"]["value"] + 0.12, "USD", "derived", "small runs + watcher")
PM = read_csv(f"{FB}/perf/data/machines.csv")
for key in MAIN:
    lab = BY[key]["perf"]
    dl = [m for m in PM if m["run"] == lab and "dead launch" in (m["end_reason"] or "")]
    fact(f"p1.{key}.dead_launch_usd", sum(float(m["machine_usd"]) for m in dl), "USD", "derived", f"facts/perf/data/machines.csv {lab} machines ended as dead launches, machine_usd")
# rotate-mode already-solved races: lambda_g x w summed over solutions, w assumed 5 s
W_RACE = 5.0
fact("p1.race.w_s", W_RACE, "s", "assumed", "feedback window: hit found -> referee -> publish -> worker -> next launch (about 5 s from the measured medians)")
for key in ("r1", "run3", "scale", "d56"):
    D = BY[key]["D"]
    L_ = FACTS[f"p1.{key}.agg_rate_g"]["value"] * 1e9
    fact(f"p1.{key}.race_expected", L_ * (K_ALL / 1024) / 2 ** D * W_RACE * 1024, "messages", "derived",
         "mean fleet rate x mean group size / 2^D x w x 1,024 (w assumed)")
fact("p1.run1.stale_work_over_ew", FACTS["p1.run1.work_model_over_ew"]["value"] - 1, "x E[W]", "derived", "L N R / E[W]")
fact("p1.speedup.money_r1_share", FACTS["p1.r1.spent"]["value"] / FACTS["p1.run1.spent"]["value"], "fraction", "derived", "R1 / run 1 accounted")
fact("p1.speedup.money_scale_share", FACTS["p1.scale.spent"]["value"] / FACTS["p1.run1.spent"]["value"], "fraction", "derived", "scale / run 1 accounted")
fact("p1.speedup.money_run3_share", FACTS["p1.run3.spent"]["value"] / FACTS["p1.run1.spent"]["value"], "fraction", "derived", "run 3 / run 1 accounted")
fact("p1.speedup.msgs_ratio", FACTS["p1.run1.msgs_per_solution"]["value"] / FACTS["p1.r1.msgs_per_solution"]["value"], "ratio", "derived", "messages per solution run 1 / R1")
fact("p1.proj.r1_vs_obs", FACTS["p1.r1.goal_min"]["value"] / (0.51 * 60) - 1, "relative", "derived", "R1 observed / projected mid - 1")
fact("p1.proj.run3_vs_obs", FACTS["p1.run3.goal_min"]["value"] / (0.31 * 60) - 1, "relative", "derived", "run 3 observed / projected mid - 1")
fact("p1.proj.run1_vs_obs", FACTS["p1.run1.goal_min"]["value"] / ((2.12 + 2.38) / 2 * 60) - 1, "relative", "derived", "run 1 observed / midpoint of 2.12-2.38 h - 1")
fact("p1.d56.obs_over_law", FACTS["p1.d56.goal_min"]["value"] / FACTS["p1.d56.exp_mean_min"]["value"], "ratio", "derived", "observed / law mean for the fleet")
fact("p1.d56.last3_ratio", FACTS["p1.d56.last3_min"]["value"] / FACTS["p1.d56.last3_exp_min"]["value"], "ratio", "derived", "last three groups observed / expected")
fact("p1.run1.model_rel", FACTS["p1.run1.goal_min"]["value"] / FACTS["p1.run1.model_min"]["value"] - 1, "relative", "derived", "observed / chain model - 1")
fact("p1.run1.bins_mid_excess_lo", min(b["iv"] / (R_fit + b["ex"]) - 1 for b in bins if 2 <= b["ex"] < 16), "relative", "derived", "bins with E[X] 2-16 s: observed / additive - 1, minimum")
fact("p1.run1.bins_mid_excess_hi", max(b["iv"] / (R_fit + b["ex"]) - 1 for b in bins if 2 <= b["ex"] < 16), "relative", "derived", "bins with E[X] 2-16 s: observed / additive - 1, maximum")
fact("p1.run1.bins_mid_overlap_short_lo", min(1 - (R_fit + b["ex"] * math.exp(-R_fit / b["ex"])) / b["iv"] for b in bins if 2 <= b["ex"] < 16), "relative", "derived", "bins with E[X] 2-16 s: 1 - overlap / observed, minimum")
fact("p1.run1.bins_mid_overlap_short_hi", max(1 - (R_fit + b["ex"] * math.exp(-R_fit / b["ex"])) / b["iv"] for b in bins if 2 <= b["ex"] < 16), "relative", "derived", "bins with E[X] 2-16 s: 1 - overlap / observed, maximum")
fact("p1.run1.bins_mid_n", sum(b["n"] for b in bins if 2 <= b["ex"] < 16), "swaps", "derived", "swaps in bins with E[X] 2-16 s")
# P1-F2's zone label and last-point callout (round 2c): the gap drawn in the zone is between the plotted
# quantities, time added beyond E[X]: 1 - (overlap model's added time) / (observed added time)
fact("p1.run1.bins_mid_added_gap_lo", min(1 - (R_fit + b["ex"] * math.exp(-R_fit / b["ex"]) - b["ex"]) / (b["iv"] - b["ex"])
                                          for b in bins if 2 <= b["ex"] < 16), "relative", "derived",
     "bins with E[X] 2-16 s: 1 - (overlap model's interval - E[X]) / (observed interval - E[X]), minimum")
fact("p1.run1.bins_mid_added_gap_hi", max(1 - (R_fit + b["ex"] * math.exp(-R_fit / b["ex"]) - b["ex"]) / (b["iv"] - b["ex"])
                                          for b in bins if 2 <= b["ex"] < 16), "relative", "derived",
     "bins with E[X] 2-16 s: 1 - (overlap model's interval - E[X]) / (observed interval - E[X]), maximum")
fact("p1.run1.bins_fit_n", sum(b["n"] for b in bins if b["ex"] < 2), "swaps", "derived",
     "swaps in bins with E[X] < 2 s (the ones R is fitted on)")
_top = [b for b in bins if b["ex"] <= 16][-1]
fact("p1.run1.top_bin.swaps", _top["n"], "swaps", "derived", "P1-F2's last bin (largest E[X] <= 16 s): swaps")
fact("p1.run1.top_bin.added_s", _top["iv"] - _top["ex"], "s", "derived", "P1-F2's last bin: mean interval - mean E[X]")
fact("p1.run1.top_bin.added_lo_s", _top["iv"] - _top["ex"] - 1.96 * _top["ex"] / math.sqrt(_top["n"]), "s", "derived",
     "P1-F2's last bin: 95% range of a mean of exponential searches, low")
fact("p1.run1.top_bin.added_hi_s", _top["iv"] - _top["ex"] + 1.96 * _top["ex"] / math.sqrt(_top["n"]), "s", "derived",
     "P1-F2's last bin: 95% range of a mean of exponential searches, high")

# The planned series (design spec section 5) and other quoted numbers used by the text.
for nm, val, unit, needle in (
        ("run0_usd", 1.50, "USD", "| about $1.50 | $1 each |"), ("run0_budget", 1, "USD", "| about $1.50 | $1 each |"),
        ("run2_usd", 7, "USD", "| 2 | Run 1 again after its fixes | whether the fixes worked | about $7 | $10 |"),
        ("run2_budget", 10, "USD", "| 2 | Run 1 again after its fixes | whether the fixes worked | about $7 | $10 |"),
        ("run1_budget", 10, "USD", "| 2.0-2.2 h, about $7.2 | $10 |"),
        ("run3_h", "1.8–1.9", "h", "| 1.8-1.9 h, about $16 | $22 |"), ("run3_usd", 16, "USD", "| 1.8-1.9 h, about $16 | $22 |"),
        ("run3_budget", 22, "USD", "| 1.8-1.9 h, about $16 | $22 |"), ("run3_traffic", 2.5, "x", "the loop at 2.5x the message traffic"),
        ("run4_usd", 6.5, "USD", "| about $6.5 | $9 |"), ("run4_budget", 9, "USD", "| about $6.5 | $9 |"),
        ("run5_budget", 32, "USD", "| about 7.3 h, $24 | $32 |"), ("run5_hours", 7, "h", "the tail of the swap times over a 7 h run"),
        ("budget_factor", 1.4, "x", "Run budgets are about 1.4x the expected spend"),
        ("first_budget", 10, "USD", "(first $10 for one run, raised by the user to")):
    doc(f"p1.spec.{nm}", val, unit, "projected" if nm.endswith(("_usd", "_h", "hours")) else "measured", SPEC_LT, needle)
doc("p1.mid.host_spread_lo", -12, "%", "measured", MID, "Hosts spread -12% to")
doc("p1.mid.host_spread_hi", 7, "%", "measured", MID, "Hosts spread -12% to")
doc("p1.mid.over_rent", "15–20", "%", "projected", MID, "**Short boot allowance (about 420 s) and over-rent 15-20%.**")
doc("p1.salad.search_every_min", 2, "min", "measured", P1R, "a search about every 2 min")
doc("p1.campaign.slow_d56", "three of the four", "runs", "estimated", f"{FB}/SYNTHESIS.md", "three of the four D=56 runs needed 1.44-1.56x")
doc("p1.d56.last_solution_utc", "23:12:42", "UTC", "measured", f"{FB}/build/timeline.csv", "2026-12-21T23:12:42Z,\"Phase-1 D=56 last solution")
doc("p1.d56.heard_at_goal", "16 of 16", "attempts", "measured", f"{FB}/stats/claims.csv", "per run: P1 16/16, D2 48/48")
doc("p1.check.card_models", 10, "card models", "measured", f"{FB}/stats/claims.csv", "C4,GPU-vs-CPU check-1 comparisons")
claim("p1.check.v05", "build", "V05", unit="text", conv=None)
doc("p1.tail.salad_s", 1860, "s", "assumed", f"{FB}/build/findings.md", "- Salad: 1,860 s. Provisional")
doc("p1.tail.vast_s", 600, "s", "assumed", f"{FB}/build/findings.md", "- Vast: 600 s, and RunPod: 300 s. Lab rules.")
doc("p1.tail.runpod_s", 300, "s", "assumed", f"{FB}/build/findings.md", "- Vast: 600 s, and RunPod: 300 s. Lab rules.")
doc("p1.verify.samples", 64, "tries", "measured", f"{FB}/build/findings.md", "64 tries are then drawn from that commitment")
fact("p1.cfg.chains", int(BY["d56"]["ov"]["chains"]), "chains", "measured", "fleet_spec.json tasks[0].overrides chains (every phase-1 live run)")
assert all(BY[k]["ov"]["chains"] == "4096" for k in LIVE)
fact("p1.cfg.boot_allowance_s", int(BY["d56"]["spec"]["boot_allowance_s"]), "s", "measured", "fleet_spec.json boot_allowance_s (every phase-1 live run)")
assert all(int(BY[k]["spec"]["boot_allowance_s"]) == 1200 for k in LIVE)
fact("p1.cfg.to_2p40", TO_2P40, "x", "derived", "2^40 / 1e12")
for nm, val, unit, needle in (
        ("rl5_usd", 1, "USD", "costs <= $1 of the $100 if the review changes the kernel"),
        ("rl9_usd", 3, "USD", "cost if wrong: <= $3 and a re-run after fixes"),
        ("rl11_h", 1, "h", "saves ~1 h of wall clock; fixes go into runs 2-4"),
        ("rl17_usd", 3, "USD", "cost if wrong: ~$3 on a design the user dropped"),
        ("rl20_slower_h", 0.5, "h", "cost if wrong: ~0.5 h slower D=56 than the fixed fleet could give"),
        ("rl20_cards", 22, "machines", "(1 h + ~2.1 h at 30 cards vs ~2.9 h at ~22 now)"),
        ("rl21_usd", "3–6", "USD", "cost if wrong: ~$3-6 of Salad time"),
        ("rl22_h", 3, "h", "cost if wrong: phase-2 money spent ~3 h earlier"),
        ("unattended_h", 12, "h", "you have 12 hours to run uninterrupted")):
    doc(f"p1.ledger.{nm}", val, unit, "projected" if nm != "unattended_h" else "measured", LEDGER, needle)
for nm, cid in (("tries", "attr.run1->R1.run.tries_needed"), ("machines", "attr.run1->R1.run.machines_rented"),
                ("searching", "attr.run1->R1.run.share_of_rented_time_searching"),
                ("mix", "attr.run1->R1.run.card-vendor_mix_of_searching_time"),
                ("rate", "attr.run1->R1.run.per-card_rate_at_fixed_mix")):
    note = CLAIMS[("perf", cid)]["note"]
    pct = int(re.match(r"\s*(-?\d+)% of the log ratio", note).group(1))
    fact(f"p1.attr.run1_r1_{nm}_pct", pct, "% of log ratio", "derived", f"facts/perf/claims.csv:{cid} (note)")
fact("p1.r0b.gain", FACTS["p1.r0b.rate"]["value"] / FACTS["p1.r0.rate"]["value"] - 1, "relative", "derived", "R0b / R0 in-task rate - 1")
fact("p1.run0.rate_vs_spec_low", 1 - FACTS["p1.run0.rate_vast"]["value"] / FACTS["p1.proj.spec_rate_own"]["value"], "relative", "derived", "1 - run 0 Vast in-task rate / design's low estimate")
fact("p1.run1.model_pm", 1.96 * FACTS["p1.run1.sd_search_min"]["value"], "min", "derived", "1.96 x sd of the search part")
fact("p1.run1.stale_work_share", FACTS["p1.run1.stale_work_over_ew"]["value"] / FACTS["p1.run1.searched_over_ew"]["value"], "fraction", "derived", "model stale work / tries searched")
fact("p1.scale.tail_factor", FACTS["p1.scale.usd2p40_accounted"]["value"] / FACTS["p1.scale.usd2p40_machine"]["value"], "ratio", "derived", "accounted / machine-time cost per try, scale")
for key in ("d56", "run3", "r1", "scale", "run1", "run5"):
    cnt = {}
    for mm in STATE[key]["machines"].values():
        cnt[mm["provider"]] = cnt.get(mm["provider"], 0) + 1
    for prov in ("vast", "salad", "runpod"):
        fact(f"p1.{key}.rented_{prov}", cnt.get(prov, 0), "machines", "measured", f"{BY[key]['wt']}/runs/{BY[key]['id']}/fleet_state.json machines by provider")
diffs = [FACTS[f"p1.{k}.loop_min"]["value"] - FACTS[f"p1.{k}.goal_min"]["value"] for k in FULL]
fact("p1.clock.diff_min", min(diffs), "min", "derived", "loop clock - goal clock, minimum over the five runs that reached the goal")
fact("p1.clock.diff_max", max(diffs), "min", "derived", "loop clock - goal clock, maximum over the five runs that reached the goal")

# log2 forms of rates quoted in G tries/s (the report gives rates as 2^x tries/s).
for fid in ["p1.run0.rate_vast", "p1.run0.probe_vast", "p1.run0.rate_runpod", "p1.run0.probe_runpod",
            "p1.proj.spec_rate", "p1.proj.spec_rate_own", "p1.r0b.rate", "p1.r0.rate", "p1.d56.salad_rate",
            "p1.d56.vast_rate", "p1.r1.vast_rate", "p1.run3.vast_rate", "p1.run3.salad_rate", "p1.d56.last30_rate_g",
            "p1.d56.peak_rate_g", "p1.report.d56_rate", "p1.run5.vast_rate", "p1.d56.salad_rate_lo", "p1.d56.salad_rate_hi",
            "p1.d56.vast_rate_lo", "p1.d56.vast_rate_hi", "p1.r1.vast_rate_lo", "p1.r1.vast_rate_hi", "p1.run3.vast_rate_lo",
            "p1.run3.vast_rate_hi", "p1.run3.salad_rate_lo", "p1.run3.salad_rate_hi", "p1.run5.vast_rate_lo", "p1.run5.vast_rate_hi",
            "p1.run1.agg_rate_g", "p1.r1.agg_rate_g", "p1.run3.agg_rate_g", "p1.scale.agg_rate_g", "p1.run5.agg_rate_g"]:
    if fid.endswith("agg_rate_g"):
        continue
    v = FACTS[fid]
    fact(fid + "_log2", math.log2(float(v["value"]) * 1e9), "log2 tries/s", v["basis"], v["source"] + " (log2 of x 1e9)")
for fid in ["p1.run1.tries_searched", "p1.run1.work_model", "p1.run1.matches_expected"]:
    pass

# Facts used by the text for the rotate runs' predictions.
fact("p1.r1.search_obs_s", FACTS["p1.r1.goal_s"]["value"], "s", "measured", "R1 log.jsonl version 0 -> last solution")
fact("p1.speedup.run1_r1", FACTS["p1.run1.goal_min"]["value"] / FACTS["p1.r1.goal_min"]["value"], "ratio", "derived", "goal clocks run 1 / R1")
fact("p1.speedup.run1_run3", FACTS["p1.run1.goal_min"]["value"] / FACTS["p1.run3.goal_min"]["value"], "ratio", "derived", "goal clocks run 1 / run 3")
fact("p1.speedup.run1_scale", FACTS["p1.run1.goal_min"]["value"] / FACTS["p1.scale.goal_min"]["value"], "ratio", "derived", "goal clocks run 1 / scale")
fact("p1.money.run1_over_r1", FACTS["p1.run1.spent"]["value"] / FACTS["p1.r1.spent"]["value"], "ratio", "derived", "accounted spend run 1 / R1")
fact("p1.tries.run1_over_r1", FACTS["p1.run1.tries_searched"]["value"] / FACTS["p1.r1.tries_searched"]["value"], "ratio", "derived", "tries searched run 1 / R1")
fact("p1.d56.search_alone_corr_min", 12152 / 60, "min", "derived", "facts/stats/claims.csv:M7 (P1 12,152 s)")
fact("p1.d56.proj_vs_obs", FACTS["p1.d56.goal_min"]["value"] / (2.9 * 60), "ratio", "derived", "observed goal clock / 2.9 h")
fact("p1.d56.stats_obs_over_exp", FACTS["p1.d56.goal_min"]["value"] / 217.7, "ratio", "derived", "observed / stats expected 217.7 min")

# --------------------------------------------------------------------------------------------
# Runs table for the timeline and Appendix A.
rows = []
for r in RUNS:
    key = r["key"]
    m = MAN[key]
    f_ = m.get("fleet") or {}
    mach = STATE[key]["machines"].values()
    ev = []
    for mm in mach:
        a = ts(mm["rented_at"])
        b = ts(mm["ended_at"]) if mm.get("ended_at") else ts(m["ended_at"])
        ev += [(a, 1), (b, -1)]
    cur = peak = 0
    for _t, d in sorted(ev, key=lambda x: (x[0], x[1])):
        cur += d
        peak = max(peak, cur)
    provs = sorted({mm["provider"] for mm in mach}) or ["none (nothing rented)"]
    asked = ",".join(r["spec"]["providers"])
    if r["D"] is None:
        goal = "probe: GPU against CPU reference, rate"
    else:
        goal = f"all {int(r['ov']['groups'])} groups solved (D={r['D']})"
    status = m["status"]
    reason = (m.get("end_reason") or "").split(";")[0]
    outcome = f"{status}: {reason}" if reason else status
    rows.append([r["id"], r["label"], 1, m["started_at"][:19] + "Z", m["ended_at"][:19] + "Z", r["D"],
                 r["mode"], r["cards"], f"asked {asked}; rented {','.join(provs)}", peak, goal, outcome,
                 rnd((ts(m["ended_at"]) - ts(m["started_at"])) / 60, 4), rnd(float(f_.get("spent_usd") or 0.0), 4),
                 r["note"]])
rows.append(["lab-fleet-watcher-20261221T150808Z", "fleet watcher droplet", 1, "2026-12-21T15:08:08Z",
             "2026-12-22T04:27:00Z", None, "infrastructure", "s-1vcpu-1gb droplet", "DigitalOcean", 1,
             "heartbeat that lets runs rent Salad", "deleted after the last Salad run (phase 2)", rnd(13.3 * 60, 4), 0.12,
             "listed price x 13.3 h (spend.md); serves phases 1 and 2; deletion time from the ledger (04:27 UTC, minute only)"])
RUNSDS = {"p1_runs": {
    "note": ("Every phase-1 run (2026-12-21, first GPU probe to the end of the phase-1 D=56 rotate run), from each "
             "run's manifest.json (start, end, status, spent_usd), fleet_spec.json (D, budget, providers asked) and "
             "fleet_state.json (machines; peak = most machines rented at once). Spend = the lab's accounting "
             "(billed $/h x time + assumed billing tail). Watcher row from research/20-live-tasks/spend.md."),
    "columns": ["run", "label", "phase", "start_utc", "end_utc", "D", "mode", "cards", "providers",
                "machines_peak", "goal", "outcome", "wall_min", "spend_usd", "notes"],
    "rows": rows,
}}

# Parameters table data (one row per main run + tiny runs).
rows = []
for key in ["run0v", "run0r", "run1", "run5", "saladfix", "r0", "r1", "run3", "r0b", "d56", "scale"]:
    r = BY[key]
    sp = r["spec"]
    ov = r["ov"]
    rows.append([r["label"], r["D"], int(ov["groups"]), ov["group_size"], FACTS["p1.law.keys"]["value"] if ov["groups"] == "1024" else 64 * 64,
                 r["mode"], r["cards"], ",".join(sp["providers"]) + (f" ({sp['salad_priority']})" if "salad" in sp["providers"] else ""),
                 int(sp["machines"]), len(STATE[key]["machines"]), len(sp["tasks"]), rnd(math.log2(int(ov["work"])), 4),
                 float(sp["budget_usd"]), float(sp["live_poll_s"]), int(ov.get("rotate_s", 0)) or None,
                 int(sp["boot_allowance_s"]), int(sp["task_timeout_s"]), MAN[key]["code"]["git_commit"][:7]])
DS["p1_params"] = {
    "note": ("Parameters of every phase-1 live run, from each run's fleet_spec.json (tasks[0].overrides, machines, "
             "providers, budget_usd, live_poll_s, boot_allowance_s, task_timeout_s) and manifest.json (commit). "
             "Every run: prime_seed 1, key_seed 1, chains 4096, image nvidia/cuda:12.8.1-base-ubuntu24.04, fixed "
             "fleet, scheduled tick 30 s."),
    "columns": ["run", "D", "N", "M", "K", "mode", "card", "providers", "machines_asked", "machines_rented",
                "tasks", "work_log2", "budget_usd", "live_poll_s", "epoch_s", "boot_allowance_s",
                "task_timeout_s", "commit"],
    "rows": rows,
}

# --------------------------------------------------------------------------------------------
FX = lambda k: FACTS[k]["value"]
FIGS = [
    {"id": "P1-F2", "type": "lines", "dataset": "p1_chain_excess",
     "title": "Chain mode, run 1: time added to each search",
     "headline": f"Every chain-mode solution paid a {FX('p1.run1.R_fit'):.2f} s round trip on top of its search",
     "reads": ("Each point is the mean time between solutions minus the search time the law expects, for solutions "
               "grouped by expected search time, with its 95% range; the dashed line is the round trip fitted on the "
               "unshaded bins, the grey line is what a model in which search and round trip overlap would give, and "
               f"in the shaded bins, not used for the fit, that model gives "
               f"{FX('p1.run1.bins_mid_added_gap_lo') * 100:.0f}–{FX('p1.run1.bins_mid_added_gap_hi') * 100:.0f}% "
               "less added time than observed."),
     "why": (f"Conclusion 9: the round trip took {FX('p1.run1.rt_share') * 100:.0f}% of chain run 1's "
             f"{FX('p1.run1.goal_min'):.1f} minutes, so chain mode measures the round trip, not the search."),
     "caption": ("Run 1 (D=52, chain mode), swaps after the first 600 s, binned by expected search time "
                 "E[X] = 2^52 ÷ (fleet tries per second × keys in open groups), with the overlap model "
                 "E[max(R, X)] = R + E[X] exp(−R ÷ E[X]) and the 95% range of a mean of exponential searches, "
                 "±1.96 E[X] ÷ √n; the solutions in each bin are in the data table."),
     "source": ("Data: run 1's live message log (`live/log.jsonl`), its fleet's tries per minute "
                "(`fleet_per_minute.csv`) and the 1,024 group sizes."),
     "x": {"col": "expected_search_s", "label": "Expected search time per solution", "unit": "s", "scale": "log2",
           "ticks": "plain", "min": 0.25, "max": 16},
     "y": {"label": "Time added beyond the expected search", "unit": "s", "scale": "linear", "min": 0, "max": 14},
     "roles": {"x": "expected_search_s", "y": "excess_s", "series": "series", "lo": "lo", "hi": "hi"},
     "table_columns": ["swaps"],
     "labels": {"0.25": "0.25", "0.5": "0.5"},
     "colors": {"observed": 4, OVERLAP: 6},
     "highlight": {"series": ["observed"]},
     "column_labels": {"expected_search_s": "Expected search (s)", "excess_s": "Time added (s)",
                       "lo": "95% range, low (s)", "hi": "95% range, high (s)", "swaps": "Solutions in the bin"},
     # the line's label is a callout pinned at the left edge, below the lines: placed by the library it
     # sat on the observed line at 1280 px and on the overlap line at 400 px (round 2c)
     "reference": [{"kind": "y", "value": rnd(FX("p1.run1.R_fit"), 4)}],
     "zones": [{"axis": "x", "from": 2, "to": 16,
                "label": (f"overlap model {FX('p1.run1.bins_mid_added_gap_lo') * 100:.0f}–"
                          f"{FX('p1.run1.bins_mid_added_gap_hi') * 100:.0f}% too low")}],
     "callouts": [{"x": 0.3, "y": rnd(FX("p1.run1.R_fit"), 4), "side": "s", "dx": 4, "dy": 40, "width": 180,
                   "text": f"round trip R = {FX('p1.run1.R_fit'):.2f} s, fitted on {FX('p1.run1.R_fit_n'):,} swaps"},
                  {"series": "observed",
                   "text": (f"{FX('p1.run1.top_bin.swaps'):.0f} solutions: {FX('p1.run1.top_bin.added_s'):.1f} s "
                            f"({FX('p1.run1.top_bin.added_lo_s'):.1f}–{FX('p1.run1.top_bin.added_hi_s'):.1f}), "
                            f"consistent with {FX('p1.run1.R_fit'):.2f}"),
                   "width": 120}],
     "filter": None,
     "facts": ["p1.run1.R_fit", "p1.run1.R_fit_n", "p1.run1.rt_share", "p1.run1.goal_min",
               "p1.run1.bins_mid_added_gap_lo", "p1.run1.bins_mid_added_gap_hi", "p1.run1.bins_mid_n",
               "p1.run1.bins_fit_n", "p1.run1.top_bin.swaps", "p1.run1.top_bin.added_s",
               "p1.run1.top_bin.added_lo_s", "p1.run1.top_bin.added_hi_s"]},
    {"id": "P1-F4", "type": "lines", "dataset": "p1_solved_vs_work_long",
     "title": "Groups solved against tries searched, phase-1 D=52 runs",
     "headline": (f"Chain mode searched {FX('p1.run1.searched_over_ew'):.2f} times the law's mean work; rotate mode "
                  f"{FX('p1.scale.searched_over_ew'):.2f} to {FX('p1.run3.searched_over_ew'):.2f}"),
     "reads": ("Each line is one D=52 run's groups solved against the tries it searched, in units of the law's mean "
               "work: chain run 1 in colour, the three rotate runs in grey, and the law's expected count."),
     "why": (f"Conclusion 9: chain mode searched {FX('p1.run1.searched_over_ew'):.2f} times the law's mean work for "
             f"the same 1,024 groups, {FX('p1.run1.stale_work_over_ew'):.2f} of it under a value already replaced, "
             "so every later run used rotate mode."),
     "caption": (f"Tries searched include an estimated share for attempts with no result (R1 "
                 f"{FX('p1.r1.tries_est_share') * 100:.0f}%, run 3 {FX('p1.run3.tries_est_share') * 100:.0f}%, scale "
                 f"{FX('p1.scale.tries_est_share') * 100:.0f}%, run 1 {FX('p1.run1.tries_est_share') * 100:.0f}%); the "
                 "law's curve is the same for every run of the 1,024 real group sizes, and the data table gives its "
                 "95% band (±1.96 sd of the solved count)."),
     "source": ("Data: each run's live message log (`live/log.jsonl`), its solve times and attempts, and the 1,024 "
                "group sizes."),
     "x": {"col": "tries_over_ew", "label": "Tries searched ÷ the law's mean work", "scale": "linear", "min": 0,
           "max": 3.25},
     "y": {"label": "Groups solved (of 1,024)", "scale": "linear", "min": 0, "max": 1150},
     "roles": {"x": "tries_over_ew", "y": "solved", "series": "series", "lo": "lo", "hi": "hi"},
     "colors": {"chain run 1": 4, "rotate R1": 6, "rotate run 3": 7, "rotate scale": 5, LAW_NAME: 1},
     "highlight": {"series": ["chain run 1"]},
     "direct_labels": False,
     "column_labels": {"tries_over_ew": "Tries searched ÷ the law's mean work", "solved": "Groups solved",
                       "lo": "Law's 95% band, low", "hi": "Law's 95% band, high"},
     "reference": [{"kind": "x", "value": 1, "label": "the law's mean work"}],
     "callouts": [{"series": "chain run 1",
                   "text": (f"chain run 1: {FX('p1.run1.searched_over_ew'):.2f}; {FX('p1.run1.stale_work_over_ew'):.2f} "
                            "of it searched under a value already replaced")},
                  {"series": "rotate run 3", "side": "n", "dy": -6,
                   "text": (f"rotate runs: {FX('p1.scale.searched_over_ew'):.2f} (scale, estimated) to "
                            f"{FX('p1.run3.searched_over_ew'):.2f}")}],
     "filter": None,
     "facts": ["p1.run1.searched_over_ew", "p1.scale.searched_over_ew", "p1.run3.searched_over_ew",
               "p1.r1.searched_over_ew", "p1.run1.stale_work_over_ew", "p1.r1.tries_est_share",
               "p1.run3.tries_est_share", "p1.scale.tries_est_share", "p1.run1.tries_est_share"]},
    {"id": "P1-F3", "type": "timeseries_band", "aspect": 0.9, "dataset": "p1_d56_open_t",
     "title": "The phase-1 D=56 run: groups still open",
     "headline": (f"The phase-1 D=56 run's last three groups took {FX('p1.d56.last3_min'):.1f} min; the law "
                  f"expects {FX('p1.d56.last3_exp_min'):.1f}"),
     "reads": ("The step line counts the groups still unsolved minute by minute, on a log scale, against the law's "
               "expected count and its 95% band; the tinted span is the last three groups, and the dashed line is "
               "where the law's mean puts their end."),
     "why": (f"Conclusion 3: no defect of the current code explains this ending (last group P = "
             f"{FX('p1.d56.last_group_p'):.3f}) and four later runs did not repeat it, so runs are planned at the "
             "law's mean work with a hard budget stop."),
     "caption": ("Groups not yet solved at each whole minute after the run's first published value, against the count "
                 "the law expects for the tries searched by then (4% of them estimated), with ±1.96 sd of a sum of "
                 "independent groups of the 1,024 real sizes; lower panel: machines searching, minute average."),
     "source": ("Data: the phase-1 D=56 run's live message log (`live/log.jsonl`) and its fleet's tries per minute "
                "(`fleet_per_minute.csv`)."),
     "x": {"col": "minute", "label": "Minutes since the run started", "scale": "linear", "min": 0, "max": 320},
     "y": {"label": "Groups still open", "scale": "log2", "ticks": [1, 8, 64, 512], "min": OPEN_FLOOR, "max": 1024,
           "note": "log scale, base 2; 0 is drawn at the floor"},
     "roles": {"x": "minute", "observed": "open", "expected": "expected_open", "lo": "open_lo", "hi": "open_hi",
               "aux": "machines_searching"},
     "aux_axis": {"label": (f"Machines searching; cap {FX('p1.d56.cap20'):.0f} "
                            f"({FX('p1.d56.searching_mean'):.1f} on average)"), "scale": "linear"},
     "observed_label": "Observed", "expected_label": "The law's expected count", "band_label": "The law's 95% band",
     "observed_style": "step",
     "column_labels": {"minute": "Minute", "open": "Open, observed", "expected_open": "Open, law's expectation",
                       "open_lo": "Law's 95% band, low", "open_hi": "Law's 95% band, high",
                       "machines_searching": "Machines searching"},
     "zones": [{"axis": "x", "from": rnd(FX("p1.d56.t1021_min"), 6), "to": rnd(FX("p1.d56.goal_min"), 6),
                "style": "accent",
                "label": (f"last three groups: {FX('p1.d56.last3_min'):.1f} min; law "
                          f"{FX('p1.d56.last3_exp_min'):.1f}")}],
     "reference": [{"kind": "x", "value": rnd(FX("p1.d56.law_end3_min"), 6),
                    "label": "the law's mean end"}],
     "callouts": [{"x": rnd(FX("p1.d56.t1021_min"), 6),
                   "text": f"{FX('p1.d56.solved') - 3:,} solved; the law expected {FX('p1.d56.exp_at_1021'):,.1f}",
                   "side": "nw", "width": 110},
                  {"x": rnd(FX("p1.d56.goal_min"), 6),
                   "text": (f"last group: {FX('p1.d56.last_group_min'):.1f} min, law "
                            f"{FX('p1.d56.last_group_exp_min'):.1f} (P = {FX('p1.d56.last_group_p'):.3f})"),
                   "side": "n", "dx": 0, "dy": -210, "width": 100}],
     "filter": None,
     "facts": ["p1.d56.last3_min", "p1.d56.last3_exp_min", "p1.d56.t1021_min", "p1.d56.goal_min",
               "p1.d56.exp_at_1021", "p1.d56.last_group_min", "p1.d56.last_group_exp_min", "p1.d56.last_group_p",
               "p1.d56.exp_open_end", "p1.d56.cap20", "p1.d56.searching_mean", "p1.d56.law_end3_min"]},
]

# --------------------------------------------------------------------------------------------
def dump(name, obj):
    with open(os.path.join(HERE, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
        f.write("\n")


# typography of the texts readers see (true minus, multiplication sign, plus-minus)
for fig in FIGS:
    for k in ("title", "headline", "caption"):
        fig[k] = (fig[k].replace(" x ", " × ").replace("1.9858e-3", "1.9858 × 10^−3").replace("exp(-R", "exp(−R")
                  .replace("+-", "±").replace("5-95%", "5–95%"))

# validate figure roles against datasets
for fig in FIGS:
    cols = DS[fig["dataset"]]["columns"]
    for role, col in fig["roles"].items():
        assert col in cols, (fig["id"], role, col)
    assert fig["x"]["col"] in cols or fig["type"] in ("interval_dots",), fig["id"]

dump("p1.json", DS)
dump("p1-figures.json", FIGS)
dump("p1-facts.json", dict(sorted(FACTS.items())))
dump("p1-runs.json", RUNSDS)
print(f"datasets {len(DS)}, figures {len(FIGS)}, facts {len(FACTS)}, runs {len(RUNSDS['p1_runs']['rows'])}")
