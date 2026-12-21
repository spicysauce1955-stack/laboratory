"""SHA-1 proof-of-work throughput benchmark (a blockchain-style compute test workload).

Each nonce n gives a distinct 2048-bit number: a fixed 248-byte prefix (from ``number_seed``, top
bit set) followed by n as 8 big-endian bytes. A task hashes the numbers for nonces
``[seed * work, (seed + 1) * work)`` with SHA-1 and records every hit -- a digest whose last
``zero_bytes`` bytes are all zero. Parameters (``key=value`` argv): work (nonces, a multiple of
batch), batch (nonces per kernel launch, default 2^30), zero_bytes=4 (1..8), number_seed=0,
backend=auto|cpu|gpu (auto = gpu when a CUDA device is usable, else cpu). Env: LAB_SEED,
LAB_RUN_DIR. Outputs in $LAB_RUN_DIR: result.json (hits + digest XOR + sampled digests),
verification.json, metrics.jsonl (cumulative ``hashes``, final ``hashes_per_s``),
effective_config.json, and for backend=gpu gpu.json (device, arch, launch config, kernel-only
rate). Exit 1 on a bad config (before any work) or a failed self-check. No dependency on ``lab``.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import sys
import time
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from pathlib import Path
from typing import Any

import sha1_midstate
import verify

DEFAULTS: dict[str, str] = {
    "work": str(1 << 34), "batch": str(1 << 30), "zero_bytes": "4", "number_seed": "0",
    "backend": "auto",
}
BACKENDS = ("auto", "cpu", "gpu")
MAX_BATCH = 1 << 36
REPORT_EVERY_S = 5.0  # progress is flushed at least this often (contract: <= 10 s)
CPU_PIECE = 1 << 16  # nonces per CPU work item (~50 ms): progress granularity on the CPU path


def parse_args(argv: list[str]) -> dict[str, str]:
    out = dict(DEFAULTS)
    for tok in argv:
        if "=" not in tok or tok.startswith("-"):
            continue
        k, _, v = tok.partition("=")
        out[k] = v
    return out


def argv_keys(argv: list[str]) -> list[str]:
    return [t.partition("=")[0] for t in argv if "=" in t and not t.startswith("-")]


def _as_int(name: str, raw: str) -> int:
    try:
        return int(raw.strip(), 10)
    except ValueError:
        raise SystemExit(f"{name} must be a decimal integer, got {raw!r}") from None


def validate(cfg: dict[str, str], seed_raw: str) -> dict[str, Any]:
    """Every check before any work: a bad value exits non-zero with a message, nothing runs."""
    work, batch = _as_int("work", cfg["work"]), _as_int("batch", cfg["batch"])
    zb, nseed = _as_int("zero_bytes", cfg["zero_bytes"]), _as_int("number_seed", cfg["number_seed"])
    seed = _as_int("LAB_SEED", seed_raw)
    backend = cfg["backend"]
    if backend not in BACKENDS:
        raise SystemExit(f"backend must be one of {BACKENDS}, got {backend!r}")
    if not 1 <= batch <= MAX_BATCH:
        raise SystemExit(f"batch must be in 1..{MAX_BATCH}, got {batch}")
    if work < batch or work % batch:
        raise SystemExit(f"work must be a positive multiple of batch ({batch}), got {work}")
    if work > verify.MAX_WORK:
        raise SystemExit(f"work must be <= {verify.MAX_WORK} (2^50), got {work}")
    if not verify.MIN_ZERO_BYTES <= zb <= verify.MAX_ZERO_BYTES:
        raise SystemExit(f"zero_bytes must be in 1..8, got {zb}")
    if not 0 <= nseed <= verify.MAX_NUMBER_SEED:
        raise SystemExit(f"number_seed must be in 0..2^63-1, got {nseed}")
    if seed < 0:
        raise SystemExit(f"LAB_SEED must be >= 0, got {seed}")
    if (seed + 1) * work > verify.NONCE_LIMIT:
        raise SystemExit(
            f"nonces [seed*work, (seed+1)*work) = [{seed * work}, {(seed + 1) * work}) "
            "exceed the 64-bit nonce space"
        )
    return {"work": work, "batch": batch, "zero_bytes": zb, "number_seed": nseed, "seed": seed,
            "backend": backend}


# ---- backend=cpu ------------------------------------------------------------------------------

def scan_cpu_piece(args: tuple[bytes, int, int, int]) -> tuple[int, list[tuple[int, bytes]], int]:
    """hashlib over nonces [lo, hi): (hits found, every hit (nonce, digest), digest XOR as int).
    The prefix's hash state is reused (``copy``) so each nonce hashes only its last block."""
    import hashlib

    prefix, lo, hi, zb = args
    base = hashlib.sha1(prefix)
    zeros = bytes(zb)
    acc = 0
    hits: list[tuple[int, bytes]] = []
    for n in range(lo, hi):
        h = base.copy()
        h.update(n.to_bytes(8, "big"))
        d = h.digest()
        acc ^= int.from_bytes(d, "big")
        if d[-zb:] == zeros:
            hits.append((n, d))
    return len(hits), hits, acc


def cpu_cores() -> int:
    return max(1, len(os.sched_getaffinity(0)))


def scan_cpu(
    prefix: bytes, start: int, work: int, zb: int, on_progress: Any
) -> tuple[int, list[tuple[int, bytes]], bytes, str]:
    """The task on the CPU, in pieces of ``CPU_PIECE`` nonces over a process pool (inline when one
    process suffices). Lists the lowest ``HIT_CAP`` hits."""
    pieces = ((prefix, lo, min(lo + CPU_PIECE, start + work), zb)
              for lo in range(start, start + work, CPU_PIECE))  # lazy: 2^18 of them at 2^34
    nproc = min(cpu_cores(), -(-work // CPU_PIECE))
    found, acc, done = 0, 0, 0
    hits: list[tuple[int, bytes]] = []

    def take(part: tuple[int, list[tuple[int, bytes]], int], size: int) -> None:
        nonlocal found, acc, done, hits
        found += part[0]
        acc ^= part[2]
        # the lowest HIT_CAP seen so far: exact whatever order the pieces finish in
        hits = sorted(hits + part[1])[: verify.HIT_CAP]
        done += size
        on_progress(done, force=False)

    if nproc == 1:
        for p in pieces:
            take(scan_cpu_piece(p), p[2] - p[1])
    else:
        ctx = mp.get_context("spawn")
        with ProcessPoolExecutor(nproc, mp_context=ctx) as pool:
            live: dict[Future[Any], int] = {}

            def refill() -> None:
                while len(live) < 2 * nproc:
                    p = next(pieces, None)
                    if p is None:
                        return
                    live[pool.submit(scan_cpu_piece, p)] = p[2] - p[1]

            refill()
            while live:
                finished, _ = wait(live, timeout=REPORT_EVERY_S, return_when=FIRST_COMPLETED)
                for f in finished:
                    take(f.result(), live.pop(f))  # a dead/raising worker raises here
                if not finished:
                    on_progress(done, force=True)
                refill()
    on_progress(work, force=True)
    return found, hits, acc.to_bytes(20, "big"), f"cpu x{nproc}"


def resolve_backend(backend: str) -> str:
    if backend != "auto":
        return backend
    import gpu_sha1

    return "gpu" if gpu_sha1.gpu_available() else "cpu"


# ---- entrypoint -------------------------------------------------------------------------------

class Metrics:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.step = 0

    def log(self, name: str, value: float) -> None:
        with self.path.open("a") as f:
            f.write(json.dumps({"name": name, "value": value, "step": self.step}) + "\n")


def main(argv: list[str]) -> int:
    cfg = parse_args(argv)
    run_dir = Path(os.environ.get("LAB_RUN_DIR", "runs/local-dev"))
    run_dir.mkdir(parents=True, exist_ok=True)
    consumed = {k: cfg[k] for k in argv_keys(argv) if k in DEFAULTS}
    (run_dir / "effective_config.json").write_text(
        json.dumps(consumed, indent=2, sort_keys=True)
    )
    unknown = [k for k in argv_keys(argv) if k not in DEFAULTS]
    if unknown:
        raise SystemExit(f"unknown config key(s): {', '.join(unknown)}")
    c = validate(cfg, os.environ.get("LAB_SEED", "0"))
    seed, work, batch = c["seed"], c["work"], c["batch"]
    zb, nseed = c["zero_bytes"], c["number_seed"]
    resolved = resolve_backend(c["backend"])
    if resolved == "gpu":
        import gpu_sha1

        if not gpu_sha1.gpu_available():
            raise SystemExit("backend gpu needs a usable CUDA device (none found)")

    prefix = verify.derive_prefix(nseed)
    lo, hi = verify.nonce_range(seed, work)
    metrics = Metrics(run_dir / "metrics.jsonl")
    state = {"last": 0.0}

    def on_progress(total: int, force: bool) -> None:
        now = time.monotonic()
        if force or now - state["last"] >= REPORT_EVERY_S:
            state["last"] = now
            metrics.step += 1
            metrics.log("hashes", total)

    t0 = time.monotonic()
    details: dict[str, Any] = {}
    if resolved == "gpu":
        import gpu_sha1

        pre = sha1_midstate.precompute(prefix)
        found, hits, xor, device, k = gpu_sha1.scan_gpu(
            pre, lo, work, batch, zb, on_progress, details=details
        )
    else:
        found, hits, xor, device = scan_cpu(prefix, lo, work, zb, on_progress)
        k = None
    elapsed = max(time.monotonic() - t0, 1e-9)
    metrics.step += 1
    metrics.log("hashes", work)
    metrics.log("hashes_per_s", work / elapsed)

    # Commit to every digest (digest_xor), then sample: indices unknowable before the commitment.
    xor_hex = xor.hex()
    idx = verify.sample_indices(seed, xor_hex, work)
    if k is not None:
        sampled = k.digests([lo + i for i in idx])  # the kernel's own sha1pow_hash
    else:
        sampled = [verify.sha1_nonce(prefix, lo + i) for i in idx]
    res = {
        "seed": seed, "work": work, "batch": batch, "zero_bytes": zb, "number_seed": nseed,
        "nonce_start": lo, "nonce_end": hi, "scanned": work,
        "hits_found": found, "hits_overflow": found > verify.HIT_CAP,
        "hits": [{"nonce": n, "digest": d.hex()} for n, d in hits],
        "digest_xor": xor_hex,
        "sample": {str(i): d.hex() for i, d in zip(idx, sampled, strict=True)},
        "backend": resolved, "device": device,
    }
    if details:
        details["end_to_end_s"] = round(elapsed, 3)
        (run_dir / "gpu.json").write_text(json.dumps(details, indent=1, sort_keys=True))
    # Self-check before publishing: the verifier's own check, hashlib against every listed digest.
    passed = verify.check_result(res)
    (run_dir / "verification.json").write_text(json.dumps({
        "passed": passed, "checked": len(res["hits"]) + len(res["sample"]),
        "hits": len(res["hits"]), "sampled": len(res["sample"]),
    }))
    (run_dir / "result.json").write_text(json.dumps(res))
    if found > verify.HIT_CAP:
        print(f"[sha1pow] {found} hits found, {verify.HIT_CAP} listed (hits_overflow)",
              file=sys.stderr)
    if not passed:
        print("self-check FAILED", file=sys.stderr)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
