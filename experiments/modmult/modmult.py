"""2048-bit modular-multiplication throughput benchmark (a general compute test workload).

A task runs ``batch`` independent chains, each ``x = work // batch`` sequential steps of
``r = r * a % m``. Parameters (``key=value`` argv): work, batch=1024, bits=2048, modulus_seed=0,
backend=auto|cpu|gpu-own|gpu-cgbn (auto = gpu-cgbn when a CUDA device is usable, bits <= 2048 and
its cubin can be built, else gpu-own on a GPU, else cpu). Env: LAB_SEED, LAB_RUN_DIR. Outputs in
$LAB_RUN_DIR: result.json (digest + sampled chains, not every chain), verification.json, metrics.jsonl (cumulative ``modmults``,
``modmults_per_s``), effective_config.json, and for GPU backends gpu.json (device, arch, tuning
table, kernel-only rate). Exit non-zero if the self-check fails. No dependency on ``lab``.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import random
import sys
import time
from concurrent.futures import FIRST_EXCEPTION, ProcessPoolExecutor, wait
from pathlib import Path
from typing import Any

from derive import derive_chain_starts, derive_modulus_and_multiplier
from verify import results_digest, sample_indices

DEFAULTS: dict[str, str] = {
    "work": "1048576", "batch": "1024", "bits": "2048", "modulus_seed": "0", "backend": "auto",
}
BACKENDS = ("auto", "cpu", "gpu-own", "gpu-cgbn")
REPORT_EVERY_S = 5.0  # progress is flushed at least this often (contract: <= 10 s)
SLICE = 256  # steps between progress checks inside a worker


def parse_args(argv: list[str]) -> dict[str, str]:
    out = dict(DEFAULTS)
    for tok in argv:
        if "=" not in tok or tok.startswith("-"):
            continue
        k, _, v = tok.partition("=")
        out[k] = v
    return out


def _worker(args: tuple[int, int, list[int], int, Any]) -> list[int]:
    """Advance ``starts`` by x steps each; report (steps_done_this_slice * len) to the queue."""
    m, a, starts, x, q = args
    import gmpy2

    mm, aa = gmpy2.mpz(m), gmpy2.mpz(a)
    rs = [gmpy2.mpz(s) for s in starts]
    done = 0
    while done < x:
        n = min(SLICE, x - done)
        for _ in range(n):
            rs = [(r * aa) % mm for r in rs]
        done += n
        q.put(n * len(rs))
    return [int(r) for r in rs]


def cpu_cores() -> int:
    return max(1, len(os.sched_getaffinity(0)))


def run_chains_cpu(
    m: int, a: int, starts: list[int], x: int, on_progress: Any
) -> list[int]:
    nproc = min(cpu_cores(), len(starts))
    parts = [starts[i::nproc] for i in range(nproc)]
    ctx = mp.get_context("spawn")
    total = 0
    last = time.monotonic()
    with ctx.Manager() as mgr:
        q = mgr.Queue()
        with ProcessPoolExecutor(nproc, mp_context=ctx) as pool:
            futs = [pool.submit(_worker, (m, a, p, x, q)) for p in parts]
            while True:
                done, pending = wait(futs, timeout=0.5, return_when=FIRST_EXCEPTION)
                while not q.empty():
                    total += q.get()
                    on_progress(total, force=False)
                for f in done:
                    f.result()  # a dead/raising worker raises here: fail fast, no spinning
                if not pending:
                    break
                if time.monotonic() - last >= REPORT_EVERY_S:
                    on_progress(total, force=True)
                    last = time.monotonic()
            out = [f.result() for f in futs]
        while not q.empty():
            total += q.get()
        on_progress(total, force=True)
    results = [0] * len(starts)
    for i, chunk in enumerate(out):
        results[i::nproc] = chunk
    return results


def resolve_backend(backend: str, bits: int) -> str:
    """``auto`` -> the GPU kernel that won the race when a CUDA device is usable (and bits fit
    the 2048-bit limbs), else ``cpu``.

    The race (research/18-vast-fleet/kernel-race.md, 2026-12-17) had one winner on every card:
    gpu-cgbn beat gpu-own on Turing, Ampere, Ada and Blackwell at batch 65536 and 4096. So auto
    takes gpu-cgbn whenever its cubin can be built (nvcc found or fetched, a host g++), and falls
    back to gpu-own -- which needs neither -- when it cannot.
    """
    if backend != "auto":
        return backend
    if bits <= 2048:
        import gpu_own

        if gpu_own.gpu_available():
            import gpu_cgbn

            if gpu_cgbn.usable():
                return "gpu-cgbn"
            print("[modmult] auto: gpu-cgbn unavailable here, using gpu-own", file=sys.stderr)
            return "gpu-own"
    return "cpu"


def run_chains(
    m: int, a: int, starts: list[int], x: int, backend: str, on_progress: Any,
    details: dict[str, Any] | None = None,
) -> tuple[list[int], str]:
    """Backend dispatch point. Returns (final values, device label). GPU backends plug in here;
    they fill ``details`` (written to gpu.json) when it is given."""
    backend = resolve_backend(backend, m.bit_length())
    if backend == "cpu":
        return run_chains_cpu(m, a, starts, x, on_progress), f"cpu x{cpu_cores()}"
    if backend == "gpu-own":
        import gpu_own

        if m.bit_length() > gpu_own.MAX_BITS:
            raise SystemExit(f"backend gpu-own supports bits <= {gpu_own.MAX_BITS}")
        if not gpu_own.gpu_available():
            raise SystemExit("backend gpu-own needs a usable CUDA device (none found)")
        return gpu_own.run_chains_gpu(m, a, starts, x, on_progress, details=details)
    if backend == "gpu-cgbn":
        import gpu_cgbn
        import gpu_own

        if m.bit_length() > gpu_cgbn.MAX_BITS:
            raise SystemExit(f"backend gpu-cgbn supports bits <= {gpu_cgbn.MAX_BITS}")
        if not gpu_own.gpu_available():
            raise SystemExit("backend gpu-cgbn needs a usable CUDA device (none found)")
        try:
            gpu_cgbn.kernels()
        except gpu_cgbn.build.BuildError as e:
            raise SystemExit(f"backend gpu-cgbn cannot build its CUDA kernels: {e}") from e
        return gpu_cgbn.run_chains_cgbn(m, a, starts, x, on_progress, details=details)
    raise SystemExit(f"backend {backend!r} is not available in this build")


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
    seed = int(os.environ.get("LAB_SEED", "0"))
    work, batch, bits = int(cfg["work"]), int(cfg["batch"]), int(cfg["bits"])
    mseed, backend = int(cfg["modulus_seed"]), cfg["backend"]
    if backend not in BACKENDS:
        raise SystemExit(f"backend must be one of {BACKENDS}")
    if batch < 1 or work < batch or work % batch:
        raise SystemExit("work must be a positive multiple of batch")
    x = work // batch

    m, a = derive_modulus_and_multiplier(mseed, bits)
    starts = derive_chain_starts(seed, batch, m)
    metrics = Metrics(run_dir / "metrics.jsonl")
    t0 = time.monotonic()
    state = {"last": 0.0}

    def on_progress(total: int, force: bool) -> None:
        now = time.monotonic()
        if force or now - state["last"] >= REPORT_EVERY_S:
            state["last"] = now
            metrics.step += 1
            metrics.log("modmults", total)

    resolved = resolve_backend(backend, bits)
    details: dict[str, Any] = {}
    results, device = run_chains(m, a, starts, x, resolved, on_progress, details)
    elapsed = max(time.monotonic() - t0, 1e-9)
    metrics.step += 1
    metrics.log("modmults", work)
    metrics.log("modmults_per_s", work / elapsed)
    if details:
        details["end_to_end_s"] = round(elapsed, 3)
        (run_dir / "gpu.json").write_text(json.dumps(details, indent=1, sort_keys=True))
    # The one place results are serialised (every backend): commit to all of them, then sample.
    digest = results_digest(results, bits)
    sample = {str(i): format(results[i], "x") for i in sample_indices(seed, digest, batch)}
    (run_dir / "result.json").write_text(json.dumps({
        "bits": bits, "x": x, "batch": batch, "modulus_seed": mseed, "seed": seed,
        "backend": resolved, "device": device, "results_sha256": digest, "sample": sample,
    }))
    k = min(16, batch)
    picks = random.Random(f"selfcheck:{seed}").sample(range(batch), k)
    ax = pow(a, x, m)
    passed = all(results[i] == starts[i] * ax % m for i in picks)
    (run_dir / "verification.json").write_text(json.dumps({"passed": passed, "checked": k}))
    if not passed:
        print("self-check FAILED", file=sys.stderr)
    return 0 if passed else 1


def argv_keys(argv: list[str]) -> list[str]:
    return [t.partition("=")[0] for t in argv if "=" in t and not t.startswith("-")]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
