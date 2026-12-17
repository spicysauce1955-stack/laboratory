"""Start-up autotune for backend=gpu-own: threads-per-number x block size, per device and batch.

Every candidate (TPI in {1, 4, 8, 16, 32} x block in {64, 128, 256, 512}, minus those the compiled
kernel cannot launch) is timed with CUDA events on a scratch copy of the task's own Montgomery-form
chains, for about ``TUNE_BUDGET_S`` in total; the fastest wins. Which one wins depends on the card
(registers, SM count, shuffle cost) and on the batch (TPI=1 needs ~10^4-10^5 chains to fill a big
GPU, TPI=32 fills it with 32x fewer), so the result is cached per device in
``~/.cache/lab-modmult/<device-name>-<cc>.json`` under a key made of the kernel source hash and the
batch rounded up to a power of two. ``MODMULT_CACHE_DIR`` overrides the directory. A cache that
cannot be read or written is ignored: tuning again costs ~2 s, never correctness.

The same tuner serves backend=gpu-cgbn: a kernel object supplies its own ``tpis``/``blocks`` and a
``cache_tag`` (its file is ``<device-name>-<cc>-cgbn.json``).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

TUNE_BUDGET_S = 2.0
STEP_CAP = 1 << 20


def cache_dir() -> Path:
    env = os.environ.get("MODMULT_CACHE_DIR")
    return Path(env) if env else Path.home() / ".cache" / "lab-modmult"


def cache_path(device_name: str, cc: str, tag: str = "") -> Path:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", device_name).strip("_") or "gpu"
    return cache_dir() / (f"{slug}-{cc}-{tag}.json" if tag else f"{slug}-{cc}.json")


def batch_bucket(batch: int) -> int:
    return 1 << max(0, (batch - 1).bit_length())


def cache_key(source_hash: str, batch: int) -> str:
    return f"{source_hash}:b{batch_bucket(batch)}"


def load_entry(path: Path, key: str) -> dict[str, Any] | None:
    try:
        entry = json.loads(path.read_text())["entries"][key]
        int(entry["tpi"]), int(entry["block"])
        return dict(entry)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def store_entry(path: Path, key: str, entry: dict[str, Any], header: dict[str, Any]) -> None:
    try:
        try:
            data = json.loads(path.read_text())
            if not isinstance(data.get("entries"), dict):
                raise ValueError
        except (OSError, ValueError, AttributeError):
            data = {"entries": {}}
        data.update(header)
        data["entries"][key] = entry
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
        os.replace(tmp, path)
    except OSError as e:
        print(f"[modmult] autotune cache not written ({e})", file=sys.stderr)


def tune(k: Any, buf: Any, batch: int, budget_s: float = TUNE_BUDGET_S) -> dict[str, Any]:
    """Time every launchable (tpi, block) on a scratch copy of ``buf``; return the fastest."""
    import gpu_own

    cp = k.cp
    scratch = buf.copy()
    cands = [(t, b) for t in k.tpis for b in k.blocks if k.fits(t, b)]
    per = budget_s / max(1, len(cands))
    start_ev, end_ev = cp.cuda.Event(), cp.cuda.Event()

    def timed(tpi: int, block: int, steps: int) -> float:
        start_ev.record()
        k.run(tpi, block, scratch, batch, steps, gpu_own.Y_A)
        end_ev.record()
        end_ev.synchronize()
        return float(cp.cuda.get_elapsed_time(start_ev, end_ev)) / 1000.0

    t_start = time.monotonic()
    table: list[dict[str, Any]] = []
    for tpi, block in cands:
        if time.monotonic() - t_start > 2 * budget_s:
            table.append({"tpi": tpi, "block": block, "skipped": "over budget"})
            continue
        k.run(tpi, block, scratch, batch, 1, gpu_own.Y_A)  # first launch of this variant
        t1 = timed(tpi, block, 1)
        steps = max(1, min(int(0.6 * per / max(t1, 1e-6)), STEP_CAP))
        t = timed(tpi, block, steps)
        table.append({
            "tpi": tpi, "block": block, "steps": steps, "seconds": round(t, 6),
            "modmults_per_s": batch * steps / t if t > 0 else 0.0,
        })
    skipped = [
        {"tpi": t, "block": b, "skipped": "too many resources"}
        for t in k.tpis for b in k.blocks if not k.fits(t, b)
    ]
    timed_rows = [r for r in table if "modmults_per_s" in r]
    best = max(timed_rows, key=lambda r: r["modmults_per_s"])
    return {
        "tpi": best["tpi"], "block": best["block"], "modmults_per_s": best["modmults_per_s"],
        "batch": batch, "tune_s": round(time.monotonic() - t_start, 3),
        "table": table + skipped,
    }


def choose(k: Any, buf: Any, batch: int) -> dict[str, Any]:
    """The cached choice for (device, kernel source, batch bucket), else a fresh tune."""
    path = cache_path(k.device_name, k.cc, k.cache_tag)
    key = cache_key(k.source_hash, batch)
    hit = load_entry(path, key)
    if hit is not None and k.fits(int(hit["tpi"]), int(hit["block"])):
        hit["source"] = f"cache {path}"
        return hit
    result = tune(k, buf, batch)
    result["tuned_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    store_entry(path, key, result, {"device": k.device_name, "cc": k.cc, "compiler": k.compiler})
    rows = sorted(
        (r for r in result["table"] if "modmults_per_s" in r),
        key=lambda r: -r["modmults_per_s"],
    )
    summary = ", ".join(f"{r['tpi']}x{r['block']}:{r['modmults_per_s']:.3g}" for r in rows)
    print(
        f"[modmult] autotune {k.cache_tag or 'gpu-own'} {k.device_name} sm_{k.cc} batch={batch} "
        f"in {result['tune_s']}s "
        f"-> tpi={result['tpi']} block={result['block']} (tpi x block: modmults/s) {summary}",
        file=sys.stderr,
    )
    result["source"] = "measured"
    return result
