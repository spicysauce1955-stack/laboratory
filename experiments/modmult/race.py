"""Kernel race on this machine's GPU: gpu-own vs gpu-cgbn. Runs on a rented box, never locally.

For each batch size (``batch``, then ``small_batch``):

1. **Calibrate** each backend with one short run through ``modmult.main`` at the same seed and x
   for both: it builds/loads the kernels, autotunes (cached from then on) and gives the tuned rate
   used to size the timed runs. The two calibration results are compared chain by chain (every
   chain, not a sample): CGBN and our kernel must agree exactly.
2. **Timed runs:** ``rounds`` rounds; each round runs both backends for ~``seconds`` each, the
   order alternating per round (own first, then cgbn first, ...) so clock/thermal drift does not
   favour one. Every run goes through ``modmult.main`` (self-check of 16 chains against ``pow``)
   and then ``verify.check`` (8 more chains, re-derived independently).

Per run it records the kernel-only rate (CUDA-synchronised launch time, ``gpu.json``) and the
end-to-end rate (``modmults_per_s``: upload, conversions, launches, download), the autotune
config and both checks. Prints one JSON document (also written to ``$LAB_RUN_DIR/race.json``);
exit 1 if any check failed. ``hourly_usd=`` (the box's billed $/h, if known) adds $ per 10^12
modmults. Usage: ``python race.py [batch=65536] [small_batch=4096] [rounds=3] [seconds=60]
[small_seconds=20] [hourly_usd=0.40]``
"""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import gpu_cgbn
import gpu_own
import modmult
import race_table
import verify

BACKENDS = ("gpu-own", "gpu-cgbn")
CALIBRATION_X = 64


def smi() -> dict[str, str] | None:
    q = "name,driver_version,clocks.max.sm,power.limit,pcie.link.gen.max,memory.total"
    try:
        out = subprocess.run(
            ["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip().splitlines()
    except (OSError, subprocess.SubprocessError):
        return None
    return dict(zip(q.split(","), (v.strip() for v in out[0].split(",")), strict=False)) \
        if out else None


def runtime_version() -> int | None:
    try:
        import cupy as cp

        return int(cp.cuda.runtime.runtimeGetVersion())
    except Exception:  # informational only
        return None


def one_run(backend: str, batch: int, x: int, seed: int) -> dict[str, Any]:
    """One task through the real entrypoint in a scratch run dir; checks included."""
    saved = {k: os.environ.get(k) for k in ("LAB_RUN_DIR", "LAB_SEED")}
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["LAB_RUN_DIR"] = tmp
        os.environ["LAB_SEED"] = str(seed)
        t0 = time.monotonic()
        try:
            rc = modmult.main([f"work={x * batch}", f"batch={batch}", f"backend={backend}"])
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        wall = time.monotonic() - t0
        d = Path(tmp)
        gpu = json.loads((d / "gpu.json").read_text())
        rows = [json.loads(s) for s in (d / "metrics.jsonl").read_text().splitlines()]
        e2e = [r["value"] for r in rows if r["name"] == "modmults_per_s"]
        res = json.loads((d / "result.json").read_text())
        digest = hashlib.sha256("\n".join(res["results_hex"]).encode()).hexdigest()
        return {
            "backend": backend, "batch": batch, "x": x, "work": x * batch, "seed": seed,
            "wall_s": round(wall, 3), "exit": rc,
            "self_check": json.loads((d / "verification.json").read_text()),
            "verify_check": verify.check(d),
            "config": gpu["config"], "tune_source": str(gpu["tune"].get("source")),
            "launches": gpu["launches"], "kernel_s": gpu["kernel_s"],
            "kernel_modmults_per_s": gpu["kernel_modmults_per_s"],
            "end_to_end_modmults_per_s": e2e[-1] if e2e else None,
            "results_sha256": digest,
            "_tune_rate": float(gpu["tune"].get("modmults_per_s") or 0.0)
            or float(gpu["kernel_modmults_per_s"] or 0.0),
            "_gpu": gpu,
        }


def stats(vals: list[float]) -> dict[str, float]:
    return {
        "mean": statistics.fmean(vals), "min": min(vals), "max": max(vals),
        "stdev": statistics.stdev(vals) if len(vals) > 1 else 0.0,
        "spread_pct": 100.0 * (max(vals) - min(vals)) / statistics.fmean(vals),
    }


def race_batch(batch: int, rounds: int, seconds: float, seed0: int) -> dict[str, Any]:
    out: dict[str, Any] = {"batch": batch, "seconds_per_run": seconds, "calibration": {},
                           "runs": [], "summary": {}}
    rate: dict[str, float] = {}
    for b in BACKENDS:
        r = one_run(b, batch, CALIBRATION_X, seed0)
        rate[b] = r.pop("_tune_rate")
        details = r.pop("_gpu")
        r["tune"] = details["tune"]
        out["calibration"][b] = r
        print(f"[race] calibrate {b} batch={batch}: config={r['config']} tuned "
              f"{rate[b]:.4g}/s checks={r['self_check']['passed']}/{r['verify_check']}",
              file=sys.stderr)
    digests = {out["calibration"][b]["results_sha256"] for b in BACKENDS}
    out["calibration_identical_results"] = len(digests) == 1
    for i in range(rounds):
        order = BACKENDS if i % 2 == 0 else BACKENDS[::-1]
        for b in order:
            x = max(1, int(seconds * rate[b] / batch))
            r = one_run(b, batch, x, seed0 + 1 + i)
            r.pop("_tune_rate")
            r.pop("_gpu")
            r["round"] = i + 1
            out["runs"].append(r)
            print(f"[race] round {i + 1} {b} batch={batch}: kernel "
                  f"{r['kernel_modmults_per_s']:.4g}/s e2e {r['end_to_end_modmults_per_s']:.4g}/s "
                  f"wall {r['wall_s']}s checks={r['self_check']['passed']}/{r['verify_check']}",
                  file=sys.stderr)
    for b in BACKENDS:
        mine = [r for r in out["runs"] if r["backend"] == b]
        out["summary"][b] = {
            "kernel_modmults_per_s": stats([r["kernel_modmults_per_s"] for r in mine]),
            "end_to_end_modmults_per_s": stats([r["end_to_end_modmults_per_s"] for r in mine]),
            "configs": sorted({f"tpi={r['config']['tpi']} block={r['config']['block']}"
                               for r in mine}),
            "all_checks_passed": all(
                r["exit"] == 0 and r["self_check"]["passed"] and r["verify_check"] for r in mine),
        }
    means = {b: out["summary"][b]["kernel_modmults_per_s"]["mean"] for b in BACKENDS}
    win = max(means, key=lambda b: means[b])
    lose = min(means, key=lambda b: means[b])
    out["winner"] = win
    out["winner_margin_pct"] = 100.0 * (means[win] / means[lose] - 1.0)
    return out


def main(argv: list[str]) -> int:
    opts = dict(t.partition("=")[::2] for t in argv if "=" in t)
    batch = int(opts.get("batch", "65536"))
    small = int(opts.get("small_batch", "4096"))
    rounds = int(opts.get("rounds", "3"))
    seconds = float(opts.get("seconds", "60"))
    small_seconds = float(opts.get("small_seconds", "20"))
    hourly = float(opts["hourly_usd"]) if opts.get("hourly_usd") else None
    run_dir = Path(os.environ.get("LAB_RUN_DIR", "runs/race"))
    run_dir.mkdir(parents=True, exist_ok=True)
    if not gpu_own.gpu_available():
        print("no usable CUDA device", file=sys.stderr)
        return 2
    ko = gpu_own.kernels()
    kc = gpu_cgbn.kernels()
    doc: dict[str, Any] = {
        "device": ko.device_name, "cc": ko.cc, "sm_count": ko.sm_count,
        "driver_cuda_version": ko.driver, "runtime_cuda_version": runtime_version(),
        "nvidia_smi": smi(), "cupy": ko.cupy_version,
        "gpu_own": {"compiler": ko.compiler, "arch": ko.arch, "compile_s": round(ko.compile_s, 3),
                    "regs": {str(t): v["regs"] for t, v in ko.kernel_info.items()}},
        "gpu_cgbn": {"compiler": kc.compiler, "arch": kc.arch, "compile_s": round(kc.compile_s, 3),
                     "nvcc_compile_s": round(kc.nvcc_compile_s, 3),
                     "cgbn_commit": gpu_cgbn.build.CGBN_COMMIT,
                     "regs": {str(t): v["regs"] for t, v in kc.kernel_info.items()}},
        "hourly_usd": hourly, "races": [],
    }
    print(f"[race] {ko.device_name} sm_{ko.cc} SMs={ko.sm_count} own={ko.compiler} "
          f"cgbn={kc.compiler}", file=sys.stderr)
    t0 = time.monotonic()
    for i, (b, s) in enumerate(((batch, seconds), (small, small_seconds))):
        doc["races"].append(race_batch(b, rounds, s, seed0=1000 * (i + 1)))
    doc["race_wall_s"] = round(time.monotonic() - t0, 1)
    if hourly:
        for race in doc["races"]:
            for b in BACKENDS:
                mean = race["summary"][b]["kernel_modmults_per_s"]["mean"]
                race["summary"][b]["usd_per_1e12_modmults"] = race_table.usd_per_1e12(hourly, mean)
    ok = all(race["calibration_identical_results"] and all(
        race["summary"][b]["all_checks_passed"] for b in BACKENDS) for race in doc["races"])
    ok = ok and all(c["exit"] == 0 and c["self_check"]["passed"] and c["verify_check"]
                    for race in doc["races"] for c in race["calibration"].values())
    doc["all_checks_passed"] = ok
    (run_dir / "race.json").write_text(json.dumps(doc, indent=1, sort_keys=True))
    print(json.dumps(doc, indent=1, sort_keys=True))
    for race in doc["races"]:
        print(f"[race] batch={race['batch']}: winner {race['winner']} by "
              f"{race['winner_margin_pct']:.1f}% (kernel-only means: " + ", ".join(
                  f"{b} {race['summary'][b]['kernel_modmults_per_s']['mean']:.4g}/s"
                  for b in BACKENDS) + ")", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
