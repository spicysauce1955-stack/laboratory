"""Throughput probe for backend=gpu on this machine's GPU. Runs on a rented box, never locally.

1. The device, the build (NVRTC version, arch, registers, local memory) and a fresh autotune of
   every launchable block size x blocks per SM (~2 s): hashes/s per configuration, from
   CUDA-event timings of the scan kernel alone.
2. A sustained scan of about ``seconds`` with the tuned config (kernel-only rate, launches of
   ``batch``), its hits and digest XOR checked against nothing -- this is the rate figure.
3. One small task through the normal entrypoint (``sha1pow.main``, backend=gpu, sized to about
   ``task_seconds``): progress metrics, on-box self-check, then ``verify.check`` on its
   result.json. Its outputs are copied to ``$LAB_RUN_DIR/task/``.

Writes ``$LAB_RUN_DIR/probe.json`` and prints one summary line per step; exit 0 only when the
task self-checked and verified.
Usage: ``python gpu_probe.py [seconds=60] [task_seconds=10] [batch=1073741824] [zero_bytes=4]``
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

import gpu_sha1
import sha1_midstate
import sha1pow
import verify


def main(argv: list[str]) -> int:
    opts = dict(t.partition("=")[::2] for t in argv if "=" in t)
    seconds = float(opts.get("seconds", "60"))
    task_seconds = float(opts.get("task_seconds", "10"))
    batch = int(opts.get("batch", str(1 << 30)))
    zb = int(opts.get("zero_bytes", "4"))
    run_dir = Path(os.environ.get("LAB_RUN_DIR", "runs/probe"))
    run_dir.mkdir(parents=True, exist_ok=True)
    if not gpu_sha1.gpu_available():
        print("no usable CUDA device", file=sys.stderr)
        return 2
    pre = sha1_midstate.precompute(verify.derive_prefix(0))
    k = gpu_sha1.kernels(pre)
    out: dict[str, Any] = {
        "device": k.device_name, "cc": k.cc, "arch": k.arch, "sm_count": k.sm_count,
        "nvrtc": k.nvrtc, "driver": k.driver, "cupy": k.cupy_version,
        "compile_s": round(k.compile_s, 3), "kernels": k.kernel_info,
    }
    print(f"device {k.device_name} sm_{k.cc} ({k.sm_count} SMs) built {k.arch} nvrtc {k.nvrtc} "
          f"driver {k.driver} compile {k.compile_s:.1f}s "
          f"regs scan/sample {k.kernel_info['scan']['regs']}/{k.kernel_info['sample']['regs']} "
          f"local {k.kernel_info['scan']['local_bytes']}B")

    tune = gpu_sha1.tune(k)
    out["tune"] = tune
    rows = sorted((r for r in tune["table"] if "hashes_per_s" in r),
                  key=lambda r: -r["hashes_per_s"])
    print(f"autotune {tune['tune_s']}s best block={tune['block']} per_sm={tune['per_sm']} "
          f"{tune['hashes_per_s'] / 1e9:.3f} GH/s | "
          + " ".join(f"{r['block']}x{r['per_sm']}={r['hashes_per_s'] / 1e9:.3g}" for r in rows))

    config = (int(tune["block"]), int(tune["per_sm"]))
    work = max(1, int(seconds * tune["hashes_per_s"] / batch)) * batch
    details: dict[str, Any] = {}
    t0 = time.monotonic()
    found, _, xor, _, _ = gpu_sha1.scan_gpu(pre, 0, work, batch, zb, lambda t, force: None,
                                            config=config, details=details)
    wall = time.monotonic() - t0
    out["sustained"] = {
        "work": work, "batch": batch, "zero_bytes": zb, "config": details["config"],
        "launches": details["launches"], "kernel_s": details["kernel_s"], "wall_s": round(wall, 3),
        "kernel_hashes_per_s": details["kernel_hashes_per_s"], "end_to_end_hashes_per_s":
        work / wall, "hits_found": found, "digest_xor": xor.hex(),
    }
    s = out["sustained"]
    print(f"sustained work={work} ({s['launches']} launches of {batch}) wall={s['wall_s']}s "
          f"kernel={s['kernel_hashes_per_s'] / 1e9:.3f} GH/s "
          f"end_to_end={s['end_to_end_hashes_per_s'] / 1e9:.3f} GH/s hits={found}")

    task_work = max(1, int(task_seconds * tune["hashes_per_s"] / batch)) * batch
    with tempfile.TemporaryDirectory() as tmp:
        saved = {v: os.environ.get(v) for v in ("LAB_RUN_DIR", "LAB_SEED")}
        os.environ["LAB_RUN_DIR"], os.environ["LAB_SEED"] = tmp, "1"
        try:
            t0 = time.monotonic()
            rc = sha1pow.main([f"work={task_work}", f"batch={batch}", f"zero_bytes={zb}",
                               "backend=gpu"])
            wall = time.monotonic() - t0
        finally:
            for v, val in saved.items():
                if val is None:
                    os.environ.pop(v, None)
                else:
                    os.environ[v] = val
        task_dir = run_dir / "task"
        task_dir.mkdir(exist_ok=True)
        for name in ("result.json", "gpu.json", "verification.json", "metrics.jsonl",
                     "effective_config.json"):
            if (Path(tmp) / name).exists():
                shutil.copy(Path(tmp) / name, task_dir / name)
        res = json.loads((Path(tmp) / "result.json").read_text())
        rates = [json.loads(x) for x in (Path(tmp) / "metrics.jsonl").read_text().splitlines()]
        e2e = [r["value"] for r in rates if r["name"] == "hashes_per_s"]
        out["task"] = {
            "seed": 1, "work": task_work, "batch": batch, "zero_bytes": zb,
            "wall_s": round(wall, 2), "exit": rc,
            "self_check": json.loads((Path(tmp) / "verification.json").read_text()),
            "verify_check": verify.check(Path(tmp)),
            "hits_found": res["hits_found"], "end_to_end_hashes_per_s": e2e[-1] if e2e else None,
        }
    t = out["task"]
    print(f"task seed=1 work={task_work} wall={t['wall_s']}s hits={t['hits_found']} "
          f"end_to_end={(t['end_to_end_hashes_per_s'] or 0) / 1e9:.3f} GH/s "
          f"self_check={t['self_check']} verify={t['verify_check']} exit={rc}")
    (run_dir / "probe.json").write_text(json.dumps(out, indent=1, sort_keys=True))
    return 0 if rc == 0 and t["verify_check"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
