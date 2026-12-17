"""Throughput probe for backend=gpu-own on this machine's GPU. Runs on a rented box, never locally.

1. For each batch size, a fresh autotune (every launchable tpi x block, ~2 s): modmults/s per
   configuration, from CUDA-event timings of the chain kernel alone.
2. One sustained run of about ``seconds`` through the normal entrypoint (``modmult.main``: the
   tuned config, progress metrics, self-check against pow) at the batch whose best tuned rate was
   highest. Its small outputs are copied to ``$LAB_RUN_DIR/sustained/``; the large result.json
   stays on the box and is checked there with ``verify.check``.

Writes ``$LAB_RUN_DIR/probe.json`` and prints one summary line per step.
Usage: ``python gpu_probe.py [batches=1024,16384,65536,262144] [seconds=100]``
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import autotune
import gpu_own
import modmult
import verify
from derive import derive_chain_starts, derive_modulus_and_multiplier


def main(argv: list[str]) -> int:
    opts = dict(t.partition("=")[::2] for t in argv if "=" in t)
    batches = [int(b) for b in opts.get("batches", "1024,16384,65536,262144").split(",")]
    seconds = float(opts.get("seconds", "100"))
    run_dir = Path(os.environ.get("LAB_RUN_DIR", "runs/probe"))
    run_dir.mkdir(parents=True, exist_ok=True)
    if not gpu_own.gpu_available():
        print("no usable CUDA device", file=sys.stderr)
        return 2
    k = gpu_own.kernels()
    out: dict[str, Any] = {
        "device": k.device_name, "cc": k.cc, "arch": k.arch, "sm_count": k.sm_count,
        "nvrtc": k.nvrtc, "driver": k.driver, "cupy": k.cupy_version,
        "compile_s": round(k.compile_s, 3), "kernels": k.kernel_info, "tunes": [],
    }
    print(f"device {k.device_name} sm_{k.cc} built {k.arch} nvrtc {k.nvrtc} "
          f"compile {k.compile_s:.1f}s regs/tpi {[v['regs'] for v in k.kernel_info.values()]}")
    m, a = derive_modulus_and_multiplier(0, 2048)
    for batch in batches:
        starts = derive_chain_starts(0, batch, m)
        k.set_operands(m, a)
        buf = k.cp.asarray(gpu_own.to_limbs(starts))
        k.run(32, 64, buf, batch, 1, gpu_own.Y_R2)
        tune = autotune.tune(k, buf, batch)
        out["tunes"].append(tune)
        rows = sorted((r for r in tune["table"] if "modmults_per_s" in r),
                      key=lambda r: -r["modmults_per_s"])
        print(f"batch={batch} best tpi={tune['tpi']} block={tune['block']} "
              f"{tune['modmults_per_s']:.4g}/s | " +
              " ".join(f"{r['tpi']}x{r['block']}={r['modmults_per_s']:.3g}" for r in rows))
        del buf

    best = max(out["tunes"], key=lambda t: t["modmults_per_s"])
    batch = int(best["batch"])
    x = max(1, int(seconds * best["modmults_per_s"] / batch))
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["LAB_RUN_DIR"] = tmp
        os.environ.setdefault("LAB_SEED", "0")
        t0 = time.monotonic()
        rc = modmult.main([f"work={x * batch}", f"batch={batch}", "backend=gpu-own"])
        wall = time.monotonic() - t0
        sus = run_dir / "sustained"
        sus.mkdir(exist_ok=True)
        for name in ("gpu.json", "verification.json", "metrics.jsonl", "effective_config.json"):
            if (Path(tmp) / name).exists():
                shutil.copy(Path(tmp) / name, sus / name)
        gpu = json.loads((Path(tmp) / "gpu.json").read_text())
        rates = [json.loads(s) for s in (Path(tmp) / "metrics.jsonl").read_text().splitlines()]
        e2e = [r["value"] for r in rates if r["name"] == "modmults_per_s"]
        out["sustained"] = {
            "batch": batch, "x": x, "work": x * batch, "wall_s": round(wall, 2), "exit": rc,
            "self_check": json.loads((Path(tmp) / "verification.json").read_text()),
            "verify_check": verify.check(Path(tmp)),
            "config": gpu["config"], "kernel_modmults_per_s": gpu["kernel_modmults_per_s"],
            "end_to_end_modmults_per_s": e2e[-1] if e2e else None,
        }
    os.environ["LAB_RUN_DIR"] = str(run_dir)
    s = out["sustained"]
    print(f"sustained batch={batch} work={s['work']} wall={s['wall_s']}s "
          f"kernel={s['kernel_modmults_per_s']:.4g}/s end_to_end={s['end_to_end_modmults_per_s']:.4g}/s "
          f"self_check={s['self_check']} verify={s['verify_check']} exit={rc}")
    (run_dir / "probe.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    return 0 if rc == 0 and s["verify_check"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
