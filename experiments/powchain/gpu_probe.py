"""First run of the GPU kernel on a rented card (a fleet task):

    LAB_RUN_DIR=... uv run --project experiments/powchain python experiments/powchain/gpu_probe.py

Writes ``$LAB_RUN_DIR/probe.json`` after every check (a crash leaves what finished) and exits 1
if check 1 fails. Nothing here is a benchmark of the lab; it answers "is the kernel right, and how
fast is each part of it":

1. correctness (strict, no tolerance): the kernel's pieces against Python (SHA-1 of 2048-bit
   numbers incl. edge values, the exponentiation kernel, one chain launch with its XOR), then a
   small task at D=16 on the GPU and on the CPU path, with a switch of v forced mid-range at a
   launch boundary: every hit (b, group, key, digest, swaps), the switch log, digest_xor and the 64
   samples must be equal;
   Check 1 runs once per multiplication implementation (``mul_impl``: gpu_powchain.IMPLS); the
   top-level ``check1`` is the default impl's, ``check1_impls`` has every impl's, and the exit
   status is non-zero when any impl fails check 1 or a timed run's sampled final chain states
   differ from Python (``check2.impls.<impl>.state_ok``, ``rates_state_ok``); the selftest also
   runs chain edge cases (values 0, p-1, R-1; multipliers 1, p-1, 2^2040);
2. tries/s at D=52, groups=1024, group_size=3072-5120, for each kernel variant (full, mul_only,
   hash_only, no_lookup), on scratch chains at the full variant's tuned launch config; then per
   multiplication implementation the full and mul_only rates, each at that impl's own tuned
   launch config (``check2.impls``);
   ``check2.lookup``: per multiplication implementation, the planned key-table lookup
   schedules (gpu_powchain.LOOKUPS: the evict-first load hints cs/csb, the pre-filter test
   pipelined behind the multiply, and the fence index that narrows the exact search; see
   lookup_plan) at that impl's tuned config, timed interleaved, with its no_lookup ceiling and
   the sampled final states checked; ``check1_lookups`` runs check 1 for each of those schedules
   (pairs check1_impls already ran are skipped), on a table whose fence buckets hold several rows
   (CHECK1_FENCE_BITS). Since the lookup round, ``check2.impls`` times each impl at its own
   ``lookup=auto`` schedule (recorded as its ``lookup``), so its ``speedup_vs_baseline`` mixes
   the lookup gain into the multiply comparison; probe.json files before that round timed every
   impl at ``plain``;
3. the pre-filter's measured false-positive rate on that table (host numpy only, no GPU);
4. device name, clocks (nvidia-smi if present), launch config.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

import derive
import gpu_powchain
import keytable
import powchain

CHECK1 = {"work": 8 * 4096, "chains": 8, "difficulty": 16, "groups": 8, "group_size": "16",
          "prime_seed": 0, "key_seed": 0, "seed": 0, "launch_s": 0.5, "backend": "gpu"}
SWITCH_AT_CALL = 5  # read_live call number (1 = the start) at which v changes; with launches of
# 1, 4, 16, 64 internal steps that is after 85 of 128: well inside, hits on both sides
SMALL_PER_SM = 4  # check 1: few internal chains per SM, so the task takes several launches


MAX_CHECK1_SMS = 511  # with 1 per SM, 512 SMs cut the task into only 64 steps again
# Check 1's table (8 groups of 16 keys at D=16) would have one value per fence bucket at the
# default keytable.FENCE_BITS (16): the fence schedules' in-bucket search would decide nothing.
# With 4 bits: 16 buckets of ~8 rows (fence_shift 12), so the search decides every hit.
CHECK1_FENCE_BITS = 4


def small_per_sm(sm_count: int) -> int:
    """per_sm for check 1: 4 on cards up to 96 SMs, else 1. With 4 per SM a 128-SM card cuts the
    task into 64 internal steps (launches 1, 4, 16, 43): only four read_live calls, so the forced
    switch (the 5th) never happened and check 1 failed on RTX 4090 / 5090 for that reason alone.
    Holds up to MAX_CHECK1_SMS SMs; a bigger card needs a bigger CHECK1 task, so it is refused."""
    if sm_count > MAX_CHECK1_SMS:
        raise ValueError(f"check 1 is sized for at most {MAX_CHECK1_SMS} SMs, got {sm_count}")
    return SMALL_PER_SM if sm_count <= 96 else 1


def strip(res: dict[str, Any]) -> dict[str, Any]:
    """result.json without wall-clock fields and the backend label."""
    out = {k: v for k, v in res.items() if k not in ("matches", "switches", "backend")}
    out["matches"] = sorted(
        ({k: v for k, v in m.items() if k != "found_at"} for m in res["matches"]),
        key=lambda m: (m["b"], m["group"], m["key"]))
    out["switches"] = [{k: v for k, v in s.items() if k != "at"} for s in res["switches"]]
    return out


def run_task(backend: str, v1: int, switch_step: int | None, d: Path,
             impl: str = gpu_powchain.DEFAULT_IMPL,
             lookup: str = gpu_powchain.DEFAULT_LOOKUP) -> dict[str, Any]:
    """One CHECK1 task through powchain's own ending (write_result). The GPU run switches when
    the read_live hook says so (call SWITCH_AT_CALL); the CPU run switches at the step the GPU
    run reported, one read_live call per step (CPU_CHECK_STEPS = 1)."""
    c = dict(CHECK1, mul_impl=impl, lookup=lookup)
    r = derive.run(c["prime_seed"], c["key_seed"], c["groups"], c["group_size"], c["difficulty"])
    d.mkdir(parents=True, exist_ok=True)
    out = d / "live_out.jsonl"
    metrics = powchain.Metrics(d / "metrics.jsonl")
    calls = [0]
    real_read, real_every = powchain.read_live, powchain.CPU_CHECK_STEPS

    def hooked(path: str | None, p: int | None = None) -> tuple[int, int] | None:
        calls[0] += 1
        if backend == "gpu":
            return (2, v1) if calls[0] >= SWITCH_AT_CALL else (1, r.v0)
        # call 1 is the start, call t + 1 is the re-read at step t
        return (2, v1) if switch_step is not None and calls[0] > switch_step else (1, r.v0)

    powchain.read_live, powchain.CPU_CHECK_STEPS = hooked, 1
    real_fence_bits, keytable.FENCE_BITS = keytable.FENCE_BITS, CHECK1_FENCE_BITS
    try:
        t0 = time.monotonic()
        if backend == "gpu":
            scan = gpu_powchain.scan_gpu(c, r, "x", str(out), metrics, d,
                                         config=(64, small_per_sm(gpu_powchain.kernels(
                                             "full", impl, lookup).sm_count)))
        else:
            scan = powchain.scan_cpu(c, r, "x", str(out), metrics)
        powchain.write_result(c, r, scan, backend, d, metrics, time.monotonic() - t0)
    finally:
        powchain.read_live, powchain.CPU_CHECK_STEPS = real_read, real_every
        keytable.FENCE_BITS = real_fence_bits
    res = json.loads((d / "result.json").read_text())
    lines = [json.loads(x) for x in out.read_text().splitlines()] if out.exists() else []
    res["_live_out_lines"] = len(lines)
    return res


def check1(work: Path, impl: str = gpu_powchain.DEFAULT_IMPL,
           lookup: str | None = None) -> dict[str, Any]:
    """Check 1 for ``impl`` under ``lookup`` (None: what ``lookup=auto`` picks for it)."""
    lookup = lookup or gpu_powchain.auto_lookup(impl)
    out: dict[str, Any] = {"mul_impl": impl, "lookup": lookup}
    r = derive.run(0, 0, 1, "1", 64)
    k = gpu_powchain.kernels("full", impl, lookup)
    out["selftest"] = gpu_powchain.selftest(k, r.p)
    run = derive.run(CHECK1["prime_seed"], CHECK1["key_seed"], CHECK1["groups"],
                     CHECK1["group_size"], CHECK1["difficulty"])
    v1 = (run.v0 * 7919 + 12345) % (run.p - 3) + 2
    gpu = run_task("gpu", v1, None, work / "gpu", impl, lookup)
    sw = gpu["switches"]
    out["gpu_switches"] = [{"swaps": s["swaps"], "first_step": s["first_step"]} for s in sw]
    if len(sw) != 2:
        out["error"] = f"expected exactly one switch on the GPU run, got {len(sw)}"
        out["ok"] = False
        return out
    cpu = run_task("cpu", v1, sw[1]["first_step"], work / "cpu", impl, lookup)
    a, b = strip(gpu), strip(cpu)
    out["tries"] = a["tries"]
    out["hits_gpu"], out["hits_cpu"] = len(a["matches"]), len(b["matches"])
    out["live_out_lines_gpu"] = gpu["_live_out_lines"]
    out["equal"] = {key: a[key] == b[key] for key in sorted(set(a) | set(b))
                    if not key.startswith("_")}
    out["swaps_seen"] = sorted({m["swaps"] for m in a["matches"]})
    out["ok"] = (all(out["equal"].values()) and out["swaps_seen"] == [1, 2]
                 and all(out["selftest"].values())
                 and len(a["matches"]) > 0 and out["live_out_lines_gpu"] == len(a["matches"])
                 and a["started_live"] == b["started_live"])
    return out


def attempt(out: dict[str, Any], key: str, fn: Any) -> Any:
    """out[key] = fn(); an exception becomes out[key] = {"error", "trace"} so the other
    measurements still run."""
    try:
        out[key] = fn()
        return out[key]
    except BaseException as e:  # noqa: BLE001 - one failure must not hide the others
        out[key] = {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}
        return None


def guard(out: dict[str, Any], fn: Any) -> Any:
    """fn(); an exception is recorded in out["error"]/out["trace"] and fn's result is None."""
    try:
        return fn()
    except BaseException as e:  # noqa: BLE001 - the probe must leave its evidence
        out["error"] = f"{type(e).__name__}: {e}"
        out["trace"] = traceback.format_exc()
        return None


def check3(out: dict[str, Any]) -> tuple[derive.Run, keytable.KeyTable] | None:
    """The D=52 table and the pre-filter's false-positive rate: host (numpy) only, no GPU."""
    t0 = time.monotonic()
    run = derive.run(0, 0, 1024, "3072-5120", 52)
    kt = keytable.build(run)
    out["table"] = {"entries": int(len(kt.lows)), "f_bits": kt.f_bits,
                    "bitmap_mb": round(len(kt.bitmap) * 4 / 2**20, 1),
                    "build_s": round(time.monotonic() - t0, 1)}
    out["false_positive_rate"] = {"sample": 1 << 22, "rate": kt.false_positive_rate(1 << 22)}
    return run, kt


def check2(out: dict[str, Any], run: derive.Run, kt: keytable.KeyTable,
           save: Any = lambda: None) -> None:
    """tries/s per kernel variant at the tuned config (of the impl and lookup schedule ``auto``
    picks on this card); every sub-measurement is its own try/except; ``save`` after each."""
    headline = gpu_powchain.auto_impl()
    hl_lookup = gpu_powchain.auto_lookup(headline)
    out["headline_impl"], out["headline_lookup"] = headline, hl_lookup
    full = gpu_powchain.kernels("full", headline, hl_lookup)
    cp = full.cp
    full.set_modulus(run.p)
    full.set_multiplier(run.v0, 1)
    tab = gpu_powchain.DeviceTable(cp, kt)
    cfg = gpu_powchain.choose(full, tab)
    block, per_sm = int(cfg["block"]), int(cfg["per_sm"])
    batch = full.sm_count * per_sm
    out["config"] = {"block": block, "per_sm": per_sm, "batch": batch,
                     "tune": cfg.get("table"), "tune_source": cfg.get("source")}

    def occupancy() -> dict[str, Any]:
        # What the POC task shapes get: internal chains N = chains * split vs the tuned batch.
        shapes = {"D52 work=2^38 chains=4096": (1 << 38, 4096),
                  "D56 work=2^39 chains=4096": (1 << 39, 4096)}
        res = {}
        for name, (w, ch) in shapes.items():
            occ = gpu_powchain.occupancy(w // ch, ch, batch)
            occ["recommended_chains"] = gpu_powchain.recommend_chains(w, batch)
            res[name] = occ
        return res

    attempt(out, "occupancy", occupancy)

    def variant_rate(variant: str) -> dict[str, Any]:
        k = gpu_powchain.kernels(variant, headline, hl_lookup)
        k.set_modulus(run.p)
        k.set_multiplier(run.v0, 1)
        rate = gpu_powchain.kernel_rate(k, tab, block, batch, 1.0)
        return {"tries_per_s": rate, "regs": k.kernel_info["pc_chain"]["regs"],
                "local_bytes": k.kernel_info["pc_chain"]["local_bytes"]}

    out["rates"] = {}
    for variant in gpu_powchain.VARIANTS:
        attempt(out["rates"], variant, lambda v=variant: variant_rate(v))
    save()
    out["lookup"] = {}
    for impl, lookups in lookup_plan(full.cc):
        attempt(out["lookup"], impl, lambda i=impl, lk=lookups: lookup_rates(i, run, tab, lk))
        save()
    attempt(out, "lookup_density", lambda: lookup_density(out["lookup"], run, cp))
    save()

    def density7() -> dict[str, Any]:
        # Pre-filter density: the full variant at density_shift 5 (above) against 7 (4x sparser).
        kt7 = keytable.build(run, 7)
        rate7 = gpu_powchain.kernel_rate(full, gpu_powchain.DeviceTable(cp, kt7), block, batch, 1.0)
        return {"shift5": {"f_bits": kt.f_bits,
                           "tries_per_s": out["rates"].get("full", {}).get("tries_per_s")},
                "shift7": {"f_bits": kt7.f_bits, "tries_per_s": rate7,
                           "false_positive_rate": kt7.false_positive_rate(1 << 22)}}

    attempt(out, "density", density7)
    save()
    out["impls"] = {}
    for impl in gpu_powchain.IMPLS:
        attempt(out["impls"], impl, lambda i=impl: impl_rates(i, run, tab))
        save()
    summarize_impls(out["impls"])


LOOKUP_IMPLS = ("shoup", "eo")  # the density section's impls
DENSITY_SHIFTS = (3, 7)  # F = 26 (8 MB bitmap) and F = 30 (128 MB) at the D=52 table


def check1_lookup_pairs(cc: str | int, check1_impls: dict[str, Any]) -> list[tuple[str, str]]:
    """The (impl, lookup) pairs of lookup_plan(cc) that check1_lookups runs: all but those
    check1_impls already ran (each impl at its auto schedule; an errored entry names none)."""
    done = {(impl, r.get("lookup")) for impl, r in check1_impls.items() if isinstance(r, dict)}
    return [(impl, lk) for impl, lookups in lookup_plan(cc) for lk in lookups
            if (impl, lk) not in done]


def lookup_plan(cc: str | int) -> list[tuple[str, tuple[str, ...]]]:
    """(impl, lookup schedules) the probe measures on a card of compute capability ``cc``: for
    shoup the plain schedule and the measured candidates of this L2 class with and without the
    fence; for eo plain and fence (its lookup costs ~1%); below sm_120 also shoupf and shoupl
    (they spill heavily on sm_120) at plain and their auto schedule. Every list holds what
    ``lookup=auto`` picks there."""
    if int(cc) < 89:  # small L2: the evict-first pre-filter load
        shoup = ("plain", "csb", "pipe_csb", "pipe", "fence", "csb_fence", "pipe_csb_fence",
                 "pipe_fence")
    else:  # L2 holds the pre-filter: the pipelined test
        shoup = ("plain", "pipe", "fence", "pipe_fence", "csb", "pipe_csb", "pipe_csb_fence")
    plan = [("shoup", shoup), ("eo", ("plain", "fence"))]
    if int(cc) < 120:
        for impl in ("shoupf", "shoupl"):
            auto = gpu_powchain.resolve_lookup(gpu_powchain.AUTO_LOOKUP, cc, impl)
            fenced = (auto + "_fence",) if auto + "_fence" in gpu_powchain.LOOKUPS else ()
            plan.append((impl, ("plain", auto, *fenced)))
    return plan


def lookup_rates(impl: str, run: derive.Run, tab: gpu_powchain.DeviceTable,
                 lookups: tuple[str, ...], reps: int = 3) -> dict[str, Any]:
    """One multiplication implementation under each lookup schedule: the launch config is tuned
    once on the plain full kernel, then every schedule's full kernel is timed at it, ``reps``
    rounds that each time every schedule once (interleaved, so a drift of the card's clock
    spreads over all of them; the max is reported), the sampled final chain states checked
    against Python; the impl's no_lookup kernel gives the ceiling a schedule can approach."""
    base = gpu_powchain.kernels("full", impl, gpu_powchain.DEFAULT_LOOKUP)
    base.set_modulus(run.p)
    base.set_multiplier(run.v0, 1)
    cfg = gpu_powchain.tune(base, tab)
    block, per_sm = int(cfg["block"]), int(cfg["per_sm"])
    batch = base.sm_count * per_sm
    res: dict[str, Any] = {"config": {"block": block, "per_sm": per_sm, "batch": batch,
                                      "tune": cfg["table"]}, "rates": {}}

    def timed_once(variant: str, lookup: str, into: dict[str, Any]) -> dict[str, Any]:
        k = gpu_powchain.kernels(variant, impl, lookup)
        k.set_modulus(run.p)
        k.set_multiplier(run.v0, 1)
        check: dict[str, Any] = {}
        rate = gpu_powchain.kernel_rate(k, tab, block, batch, 1.0, check=check)
        into.setdefault("all", []).append(rate)
        into["tries_per_s"] = max(into["all"])
        into["regs"] = k.kernel_info["pc_chain"]["regs"]
        into["local_bytes"] = k.kernel_info["pc_chain"]["local_bytes"]
        into["state_ok"] = into.get("state_ok", True) and gpu_powchain.scratch_state_ok(check)
        return into

    for _ in range(reps):
        for lookup in lookups:
            prev = res["rates"].get(lookup, {})
            if "error" not in prev:
                attempt(res["rates"], lookup,
                        lambda lk=lookup, d=prev: timed_once("full", lk, d))
    attempt(res, "no_lookup", lambda: timed_once("no_lookup", gpu_powchain.DEFAULT_LOOKUP, {}))
    ok = {lk: r for lk, r in res["rates"].items() if isinstance(r, dict) and "tries_per_s" in r}
    if ok:
        res["best"] = max(ok, key=lambda lk: ok[lk]["tries_per_s"])
        plain = ok.get(gpu_powchain.DEFAULT_LOOKUP, {}).get("tries_per_s")
        if plain:
            res["speedup_vs_plain"] = {lk: r["tries_per_s"] / plain for lk, r in ok.items()}
    res["state_ok"] = len(ok) == len(lookups) and all(r["state_ok"] for r in ok.values())
    return res


def lookup_density(lookup: dict[str, Any], run: derive.Run, cp: Any) -> dict[str, Any]:
    """The pre-filter's size against the lookup schedule: for shoup and eo, the plain schedule and
    the best one at each DENSITY_SHIFTS table (F = log2 entries + shift bits; 5 is the default),
    at the impl's lookup_rates config."""
    out: dict[str, Any] = {}
    for shift in DENSITY_SHIFTS:
        kt = keytable.build(run, shift)
        tab = gpu_powchain.DeviceTable(cp, kt)
        row: dict[str, Any] = {"f_bits": kt.f_bits,
                               "bitmap_mb": round(len(kt.bitmap) * 4 / 2**20, 1)}
        for impl in LOOKUP_IMPLS:
            res = lookup.get(impl)
            if not isinstance(res, dict) or "best" not in res:
                continue
            cfg = res["config"]
            for lk in dict.fromkeys((gpu_powchain.DEFAULT_LOOKUP, res["best"])):
                k = gpu_powchain.kernels("full", impl, lk)
                k.set_modulus(run.p)
                k.set_multiplier(run.v0, 1)
                row[f"{impl}/{lk}"] = gpu_powchain.kernel_rate(
                    k, tab, cfg["block"], cfg["batch"], 1.0)
        out[f"shift{shift}"] = row
        del tab
    return out


def summarize_impls(impls: dict[str, Any]) -> None:
    """Add, to each impl's result, its speedups over the baseline impl and (next to them) the
    registers and local-memory bytes it costs against the baseline's."""
    base = impls.get(gpu_powchain.BASELINE_IMPL, {})
    for res in impls.values():
        if isinstance(res, dict) and "rates" in res and "rates" in base:
            for v, r in res["resources"].items():
                if v in base["resources"]:
                    r["baseline_regs"] = base["resources"][v]["regs"]
                    r["baseline_local_bytes"] = base["resources"][v]["local_bytes"]
            res["speedup_vs_baseline"] = {
                v: res["rates"][v]["tries_per_s"] / base["rates"][v]["tries_per_s"]
                for v in res["rates"] if v in base["rates"]}


def impl_rates(impl: str, run: derive.Run, tab: gpu_powchain.DeviceTable,
               reps: int = 2) -> dict[str, Any]:
    """One multiplication implementation: tune the full kernel's launch config (its own: block and
    per_sm differ with the register count), then tries/s of the full and mul_only kernels at that
    config, ``reps`` back-to-back measurements each (the spread is the noise)."""
    lookup = gpu_powchain.auto_lookup(impl)
    full = gpu_powchain.kernels("full", impl, lookup)
    full.set_modulus(run.p)
    full.set_multiplier(run.v0, 1)
    cfg = gpu_powchain.tune(full, tab)  # always fresh: an old cache entry is not a measurement
    block, per_sm = int(cfg["block"]), int(cfg["per_sm"])
    batch = full.sm_count * per_sm
    res: dict[str, Any] = {"lookup": lookup, "config": {
        "block": block, "per_sm": per_sm, "batch": batch, "tune": cfg["table"]}, "rates": {}}
    for variant in ("full", "mul_only"):
        k = gpu_powchain.kernels(variant, impl, lookup)
        k.set_modulus(run.p)
        k.set_multiplier(run.v0, 1)
        checks: list[dict[str, Any]] = [{} for _ in range(reps)]
        rates = [gpu_powchain.kernel_rate(k, tab, block, batch, 1.0, check=c) for c in checks]
        res["rates"][variant] = {
            "tries_per_s": max(rates), "all": rates,
            "regs": k.kernel_info["pc_chain"]["regs"],
            "local_bytes": k.kernel_info["pc_chain"]["local_bytes"],
            # sampled final chain states of the timed (full-volume) launches against Python
            "state_ok": all(gpu_powchain.scratch_state_ok(c) for c in checks),
            "state_sample": len(checks[0].get("start", []))}
    res["state_ok"] = all(r["state_ok"] for r in res["rates"].values())
    res["resources"] = {v: {"regs": r["regs"], "local_bytes": r["local_bytes"]}
                        for v, r in res["rates"].items()}
    return res


def device_info() -> dict[str, Any]:
    k = gpu_powchain.kernels("full")
    info: dict[str, Any] = {"device": k.device_name, "cc": k.cc, "arch": k.arch,
                            "sm_count": k.sm_count, "l2_cache_bytes": k.l2_cache_bytes,
                            "clock_khz": k.clock_khz,
                            "mem_clock_khz": k.mem_clock_khz, "compiler": k.compiler,
                            "driver": k.driver, "cupy": k.cupy_version,
                            "compile_s": round(k.compile_s, 3), "kernels": k.kernel_info}
    if shutil.which("nvidia-smi"):
        try:
            q = "name,clocks.sm,clocks.max.sm,clocks.mem,power.draw,temperature.gpu,driver_version"
            cp = subprocess.run(["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader"],
                                capture_output=True, text=True, timeout=30)
            info["nvidia_smi"] = cp.stdout.strip()
        except (OSError, subprocess.SubprocessError) as e:
            info["nvidia_smi"] = f"unavailable: {e}"
    return info


def main() -> int:
    run_dir = Path(os.environ.get("LAB_RUN_DIR", "runs/local-dev"))
    run_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    def save() -> None:
        (run_dir / "probe.json").write_text(json.dumps(result, indent=1, default=str))

    if not gpu_powchain.gpu_available():
        result["error"] = "no usable CUDA device"
        save()
        return 1
    save()
    ok = False
    with tempfile.TemporaryDirectory() as tmp:
        try:
            result["device"] = device_info()
            save()
            headline = gpu_powchain.auto_impl()
            result["headline_impl"] = headline
            result["headline_lookup"] = gpu_powchain.auto_lookup(headline)
            result["check1"] = check1(Path(tmp), headline)
            ok = bool(result["check1"].get("ok"))
        except BaseException as e:  # noqa: BLE001 - the probe must leave its evidence
            result["check1"] = {"ok": False, "error": f"{type(e).__name__}: {e}",
                                "trace": traceback.format_exc()}
        save()
        headline = result.get("headline_impl", gpu_powchain.DEFAULT_IMPL)
        result["check1_impls"] = {headline: result["check1"]}
        for impl in gpu_powchain.IMPLS:
            if impl == headline:
                continue
            attempt(result["check1_impls"], impl,
                    lambda i=impl: check1(Path(tmp) / i, i))
            save()
        result["check1_lookups"] = {}
        cc = guard(result["check1_lookups"], gpu_powchain.device_cc)  # no compile here
        for impl, lookup in check1_lookup_pairs(cc, result["check1_impls"]) if cc else []:
            attempt(result["check1_lookups"], f"{impl}/{lookup}",
                    lambda i=impl, lk=lookup: check1(Path(tmp) / i / lk, i, lk))
            save()
        result["check1_all_ok"] = all(
            isinstance(r, dict) and r.get("ok")
            for part in ("check1_impls", "check1_lookups") for r in result[part].values())
        result["check3"] = {}
        table = guard(result["check3"], lambda: check3(result["check3"]))
        save()
        result["check2"] = {}
        if table is not None:
            guard(result["check2"], lambda: check2(result["check2"], *table, save=save))
        else:
            result["check2"]["error"] = "skipped: the table could not be built"
        save()
    result["check1_ok"] = ok
    save()
    timed = [*result.get("check2", {}).get("impls", {}).values(),
             *result.get("check2", {}).get("lookup", {}).values()]
    state_ok = all(r.get("state_ok", True) for r in timed if isinstance(r, dict))
    result["rates_state_ok"] = state_ok
    save()
    all_ok = ok and bool(result["check1_all_ok"]) and state_ok
    print(json.dumps({"check1_ok": ok, "check1_all_ok": result["check1_all_ok"],
                      "rates_state_ok": state_ok}), file=sys.stderr)
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
