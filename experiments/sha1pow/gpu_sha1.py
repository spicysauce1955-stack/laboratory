"""backend=gpu: the SHA-1 kernel (``sha1pow.cu``) driven through CuPy.

The source is ``sha1pow.cu`` behind a header of per-run ``#define``s (:func:`build_source`, from
``sha1_midstate.precompute``), compiled at start-up by NVRTC via ``cupy.RawModule``; CuPy passes
``-arch=sm_XY`` for the current device, so the module is SASS for that exact card (checked after
loading against the function's ``binary_version``). CuPy caches the build per source, so a
run's tasks after the first on a box skip the ~1 s compile.

Flow per task: an autotune (block size x blocks per SM, cached per device) picks the launch
config; nonces ``[start, start + work)`` are scanned in launches of ``batch`` nonces each
(progress is reported after every launch); hits and the digest XOR accumulate on the device and
are read once at the end. The sampled digests are then recomputed by ``sha1pow_sample``, which
calls the same ``sha1pow_hash`` as the scan. Everything that needs CuPy imports it inside
functions, so this module imports on machines without it.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

import sha1_midstate
from verify import HIT_CAP

SOURCE = Path(__file__).with_name("sha1pow.cu")
BLOCKS = (64, 128, 256, 512)  # threads per block (multiples of 32: the warp XOR reduction)
PER_SM = (2, 4, 8, 16, 32)  # blocks per SM: grid = sm_count * per_sm
TUNE_BUDGET_S = 2.0
TUNE_FIRST = 1 << 22  # nonces in a config's first (warm-up + estimate) launch


def gpu_available() -> bool:
    """True when CuPy imports, sees at least one CUDA device and can load NVRTC."""
    try:
        import cupy

        if cupy.cuda.runtime.getDeviceCount() < 1:
            return False
        cupy.cuda.nvrtc.getVersion()
        return True
    except Exception:  # no cupy, no driver, no device, no NVRTC: all mean "not usable"
        return False


def build_source(pre: sha1_midstate.Precomp) -> str:
    """``sha1pow.cu`` with the run's constants prepended as ``#define``s."""
    defs = [f"#define MID{i} 0x{v:08X}u" for i, v in enumerate(pre.mid)]
    defs += [f"#define S14{n} 0x{v:08X}u" for n, v in zip("ABCDE", pre.state14, strict=True)]
    defs += [f"#define W{i:02d} 0x{v:08X}u" for i, v in enumerate(pre.w)]
    return "\n".join(defs) + "\n" + SOURCE.read_text()


def masks(zero_bytes: int) -> tuple[int, int]:
    """(m3, m4): a digest is a hit iff (word3 & m3) == 0 and (word4 & m4) == 0 -- its last
    ``zero_bytes`` bytes are zero (digest words are big-endian, word 4 holds bytes 16..19)."""
    if not 1 <= zero_bytes <= 8:
        raise ValueError("zero_bytes must be 1..8")
    if zero_bytes <= 4:
        return 0, (1 << (8 * zero_bytes)) - 1
    return (1 << (8 * (zero_bytes - 4))) - 1, 0xFFFFFFFF


def template_hash() -> str:
    """The kernel's identity for the tuning cache (the per-run constants do not change speed)."""
    return hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:16]


class Kernels:
    """The compiled module for the current device and one run's constants."""

    def __init__(self, pre: sha1_midstate.Precomp) -> None:
        import cupy as cp

        self.cp = cp
        dev = cp.cuda.Device()
        props = cp.cuda.runtime.getDeviceProperties(dev.id)
        name = props["name"]
        self.device_name = name.decode() if isinstance(name, bytes) else str(name)
        self.cc = str(dev.compute_capability)  # e.g. "89"
        self.sm_count = int(props["multiProcessorCount"])
        src = build_source(pre)
        self.source_hash = hashlib.sha256(src.encode()).hexdigest()[:16]
        self.template_hash = template_hash()
        t0 = time.monotonic()
        self.module = cp.RawModule(code=src, options=("-std=c++17",))
        self.scan = self.module.get_function("sha1pow_scan")
        self.sample = self.module.get_function("sha1pow_sample")
        # Reading the attributes forces the (lazy) compile + load, so it is timed here.
        self.kernel_info = {
            n: {
                "regs": int(k.num_regs),
                "local_bytes": int(k.local_size_bytes),
                "max_threads_per_block": int(k.max_threads_per_block),
                "binary_version": int(k.binary_version),
            }
            for n, k in (("scan", self.scan), ("sample", self.sample))
        }
        self.compile_s = time.monotonic() - t0
        built = {v["binary_version"] for v in self.kernel_info.values()}
        self.arch = "sm_" + "/".join(str(b) for b in sorted(built))
        if built != {int(self.cc)}:
            print(
                f"[sha1pow] warning: kernel built for {self.arch}, device is sm_{self.cc} "
                "(NVRTC older than the card?)",
                file=sys.stderr,
            )
        if self.kernel_info["scan"]["local_bytes"]:
            print(
                f"[sha1pow] warning: scan kernel uses {self.kernel_info['scan']['local_bytes']} "
                "bytes of local memory (the schedule spilled?)",
                file=sys.stderr,
            )
        self.nvrtc = ".".join(str(v) for v in cp.cuda.nvrtc.getVersion())
        self.compiler = f"nvrtc {self.nvrtc}"
        self.driver = cp.cuda.runtime.driverGetVersion()
        self.cupy_version = cp.__version__

    def fits(self, block: int) -> bool:
        return block <= self.kernel_info["scan"]["max_threads_per_block"]

    def buffers(self) -> dict[str, Any]:
        cp = self.cp
        return {
            "count": cp.zeros(1, dtype=cp.uint64),
            "nonce": cp.zeros(HIT_CAP, dtype=cp.uint64),
            "digest": cp.zeros(HIT_CAP * 5, dtype=cp.uint32),
            "xor": cp.zeros(5, dtype=cp.uint32),
        }

    def launch(
        self, grid: int, block: int, start: int, count: int, m3: int, m4: int,
        buf: dict[str, Any],
    ) -> None:
        import numpy as np

        self.scan((grid,), (block,), (
            np.uint64(start), np.uint64(count), np.uint32(m3), np.uint32(m4),
            buf["count"], buf["nonce"], buf["digest"], np.uint32(HIT_CAP), buf["xor"],
        ))

    def digests(self, nonces: list[int]) -> list[bytes]:
        """SHA-1 digests of the numbers for ``nonces``, computed by the kernel's hash."""
        import numpy as np

        cp = self.cp
        if not nonces:
            return []
        dev = cp.asarray(np.array(nonces, dtype=np.uint64))
        out = cp.zeros(len(nonces) * 5, dtype=cp.uint32)
        block = 64
        self.sample(((len(nonces) + block - 1) // block,), (block,),
                    (dev, np.uint32(len(nonces)), out))
        words = cp.asnumpy(out).reshape(len(nonces), 5)
        return [b"".join(int(w).to_bytes(4, "big") for w in row) for row in words]


@functools.cache
def kernels(pre: sha1_midstate.Precomp) -> Kernels:
    return Kernels(pre)


# ---- autotune ---------------------------------------------------------------------------------

def cache_dir() -> Path:
    env = os.environ.get("SHA1POW_CACHE_DIR")
    return Path(env) if env else Path.home() / ".cache" / "lab-sha1pow"


def cache_path(device_name: str, cc: str) -> Path:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", device_name).strip("_") or "gpu"
    return cache_dir() / f"{slug}-{cc}.json"


def load_entry(path: Path, key: str) -> dict[str, Any] | None:
    try:
        entry = json.loads(path.read_text())["entries"][key]
        int(entry["block"]), int(entry["per_sm"])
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
        print(f"[sha1pow] autotune cache not written ({e})", file=sys.stderr)


def tune(k: Kernels, budget_s: float = TUNE_BUDGET_S) -> dict[str, Any]:
    """Time every launchable (block, per_sm) on scratch buffers; return the fastest.

    Each config gets a warm-up launch of ``TUNE_FIRST`` nonces, then one launch sized to about
    its share of the budget, timed with CUDA events. Scratch buffers, so the task's hit list and
    commitment never see tuning nonces."""
    cp = k.cp
    buf = k.buffers()
    m3, m4 = masks(4)
    cands = [(b, s) for b in BLOCKS for s in PER_SM if k.fits(b)]
    per = budget_s / max(1, len(cands))
    start_ev, end_ev = cp.cuda.Event(), cp.cuda.Event()

    def timed(block: int, per_sm: int, count: int) -> float:
        start_ev.record()
        k.launch(k.sm_count * per_sm, block, 0, count, m3, m4, buf)
        end_ev.record()
        end_ev.synchronize()
        return float(cp.cuda.get_elapsed_time(start_ev, end_ev)) / 1000.0

    t_start = time.monotonic()
    table: list[dict[str, Any]] = []
    for block, per_sm in cands:
        if time.monotonic() - t_start > 2 * budget_s:
            table.append({"block": block, "per_sm": per_sm, "skipped": "over budget"})
            continue
        t1 = timed(block, per_sm, TUNE_FIRST)
        count = max(TUNE_FIRST, min(int(0.8 * per * TUNE_FIRST / max(t1, 1e-6)), 1 << 34))
        t = timed(block, per_sm, count)
        table.append({
            "block": block, "per_sm": per_sm, "grid": k.sm_count * per_sm, "nonces": count,
            "seconds": round(t, 6), "hashes_per_s": count / t if t > 0 else 0.0,
        })
    skipped = [{"block": b, "skipped": "too many resources"} for b in BLOCKS if not k.fits(b)]
    rows = [r for r in table if "hashes_per_s" in r]
    best = max(rows, key=lambda r: r["hashes_per_s"])
    return {
        "block": best["block"], "per_sm": best["per_sm"], "hashes_per_s": best["hashes_per_s"],
        "tune_s": round(time.monotonic() - t_start, 3), "table": table + skipped,
    }


def choose(k: Kernels) -> dict[str, Any]:
    """The cached launch config for (device, kernel template), else a fresh tune."""
    path = cache_path(k.device_name, k.cc)
    key = k.template_hash
    hit = load_entry(path, key)
    if hit is not None and k.fits(int(hit["block"])):
        hit["source"] = f"cache {path}"
        return hit
    result = tune(k)
    result["tuned_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    store_entry(path, key, result, {"device": k.device_name, "cc": k.cc, "compiler": k.compiler})
    rows = sorted((r for r in result["table"] if "hashes_per_s" in r),
                  key=lambda r: -r["hashes_per_s"])
    summary = ", ".join(f"{r['block']}x{r['per_sm']}:{r['hashes_per_s']:.3g}" for r in rows)
    print(
        f"[sha1pow] autotune {k.device_name} sm_{k.cc} in {result['tune_s']}s -> "
        f"block={result['block']} per_sm={result['per_sm']} (block x per_sm: hashes/s) {summary}",
        file=sys.stderr,
    )
    result["source"] = "measured"
    return result


# ---- one task ---------------------------------------------------------------------------------

def scan_gpu(
    pre: sha1_midstate.Precomp,
    start: int,
    work: int,
    batch: int,
    zero_bytes: int,
    on_progress: Callable[..., None],
    *,
    config: tuple[int, int] | None = None,
    details: dict[str, Any] | None = None,
) -> tuple[int, list[tuple[int, bytes]], bytes, str, Kernels]:
    """Scan nonces ``[start, start + work)`` in launches of ``batch``.

    Returns (hits found, listed hits as (nonce, digest) sorted by nonce -- at most ``HIT_CAP``,
    an arbitrary subset when more were found -- the 20-byte digest XOR, a device label, the
    kernels). ``config`` = (block, per_sm) skips the autotune. ``details``, if given, is filled
    with what ran, for ``gpu.json``."""
    k = kernels(pre)
    cp = k.cp
    if config is None:
        tune_info = choose(k)
        block, per_sm = int(tune_info["block"]), int(tune_info["per_sm"])
    else:
        block, per_sm = config
        if block not in BLOCKS or per_sm < 1 or not k.fits(block):
            raise SystemExit(f"gpu: config block={block} per_sm={per_sm} is not available")
        tune_info = {"source": "given", "block": block, "per_sm": per_sm}
    grid = k.sm_count * per_sm
    m3, m4 = masks(zero_bytes)
    buf = k.buffers()
    done = launches = 0
    kernel_s = 0.0
    while done < work:
        n = min(batch, work - done)
        t0 = time.monotonic()
        k.launch(grid, block, start + done, n, m3, m4, buf)
        cp.cuda.Stream.null.synchronize()
        kernel_s += time.monotonic() - t0
        launches += 1
        done += n
        on_progress(done, force=False)
    found = int(cp.asnumpy(buf["count"])[0])
    listed = min(found, HIT_CAP)
    nonces = cp.asnumpy(buf["nonce"])[:listed]
    words = cp.asnumpy(buf["digest"]).reshape(HIT_CAP, 5)[:listed]
    hits = sorted(
        (int(n), b"".join(int(w).to_bytes(4, "big") for w in row))
        for n, row in zip(nonces, words, strict=True)
    )
    xor = b"".join(int(w).to_bytes(4, "big") for w in cp.asnumpy(buf["xor"]))
    on_progress(work, force=True)

    label = f"{k.device_name} sm_{k.cc} gpu block={block} grid={grid}"
    if details is not None:
        details.update({
            "device": k.device_name, "cc": k.cc, "arch": k.arch, "sm_count": k.sm_count,
            "compiler": k.compiler, "nvrtc": k.nvrtc, "driver": k.driver, "cupy": k.cupy_version,
            "source_hash": k.source_hash, "template_hash": k.template_hash,
            "compile_s": round(k.compile_s, 3), "kernels": k.kernel_info,
            "config": {"block": block, "per_sm": per_sm, "grid": grid, "batch": batch},
            "tune": tune_info, "launches": launches, "kernel_s": round(kernel_s, 6),
            "kernel_hashes_per_s": (work / kernel_s) if kernel_s > 0 else None,
        })
    return found, hits, xor, label, k
