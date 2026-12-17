"""backend=gpu-cgbn: 2048-bit Montgomery chains on NVIDIA's CGBN library, driven through CuPy.

``chain.cu`` (our three kernels, written on the vendored CGBN headers in ``cgbn/``) is compiled
at start-up by **nvcc** into a cubin for the device's own ``sm_XY`` (``build.py``: finds or
fetches nvcc, caches the cubin), and the cubin is loaded with ``cupy.RawModule(path=...)``. So the
launches, buffers, CUDA-event timing and autotune are the same machinery as gpu-own's; only the
arithmetic is CGBN's.

Flow per task (same semantics as gpu-own): upload the chain starts (instance-major
``cgbn_mem_t<2048>``: 64 little-endian uint32 limbs per chain), convert them and ``a`` into
Montgomery form with CGBN's ``cgbn_bn2mont`` (R = 2^2048; ``aR`` and ``np0`` are cross-checked
against Python), run x ``cgbn_mont_mul`` steps per chain in launches of ~``LAUNCH_TARGET_S``,
convert back with ``cgbn_mont2bn`` and download. Threads per number (TPI in {4, 8, 16, 32}) x
block size is chosen by ``autotune`` (cached per device, kernel hash and batch bucket, in
``<cache>/<device>-<cc>-cgbn.json``). CuPy is imported inside functions.
"""

from __future__ import annotations

import functools
import sys
import time
from typing import Any, Callable

import autotune
import gpu_own
from gpu_cgbn import build

NLIMBS = gpu_own.NLIMBS
MAX_BITS = gpu_own.MAX_BITS
TPIS = (4, 8, 16, 32)  # CGBN's supported threads per instance
BLOCKS = gpu_own.BLOCKS
CONVERT_TPI, CONVERT_BLOCK = 32, 128  # bn2mont exists only at TPI=32 (see chain.cu)
LAUNCH_TARGET_S = gpu_own.LAUNCH_TARGET_S
MAX_BATCH = gpu_own.MAX_BATCH


def usable() -> bool:
    """A CUDA device is usable and nvcc for its architecture is present (or fetchable, see
    ``build.find_nvcc``); builds and loads the cubin as a side effect.

    *Any* failure to build or load the cubin -- a missing nvcc or g++, a failed or truncated
    fetch, an nvcc timeout, a driver error at module load -- returns False with the reason on
    stderr, so ``backend=auto`` falls back to gpu-own instead of costing the task.
    """
    if not gpu_own.gpu_available():
        return False
    try:
        kernels()
        return True
    except Exception as e:  # noqa: BLE001 - auto must survive whatever CGBN's build throws
        msg = str(e).strip().splitlines()[0][:300] if str(e).strip() else ""
        print(f"[modmult] gpu-cgbn not usable ({type(e).__name__}: {msg})", file=sys.stderr)
        return False


def instance_major(values: list[int]) -> Any:
    """``values`` -> uint32 array of shape (len(values), 64): one cgbn_mem_t<2048> per value."""
    import numpy as np

    return np.ascontiguousarray(gpu_own.to_limbs(values).T)


def from_instance_major(arr: Any) -> list[int]:
    return gpu_own.from_limbs(arr.T)


class Kernels:
    """The CGBN cubin for the current device, loaded into CuPy (same interface as gpu-own's)."""

    tpis = TPIS
    blocks = BLOCKS
    cache_tag = "cgbn"

    def __init__(self) -> None:
        import cupy as cp

        self.cp = cp
        dev = cp.cuda.Device()
        props = cp.cuda.runtime.getDeviceProperties(dev.id)
        name = props["name"]
        self.device_name = name.decode() if isinstance(name, bytes) else str(name)
        self.cc = str(dev.compute_capability)
        self.sm_count = int(props["multiProcessorCount"])
        t0 = time.monotonic()
        built = build.build(self.cc)
        self.cubin = built.cubin
        self.nvcc = built.nvcc
        self.nvcc_compile_s = built.compile_s
        self.source_hash = built.key
        self.compiler = f"nvcc {built.nvcc.version} ({built.nvcc.origin})"
        self.module = cp.RawModule(path=str(built.cubin))
        self.chain = {t: self.module.get_function(f"cgbn_chain_{t}") for t in TPIS}
        self.final = {t: self.module.get_function(f"cgbn_from_mont_{t}") for t in TPIS}
        self.to_mont = self.module.get_function(f"cgbn_to_mont_{CONVERT_TPI}")
        ptxas = build.ptxas_resources(built.ptxas_log)
        self.kernel_info = {
            t: {
                "regs": int(k.num_regs),
                "local_bytes": int(k.local_size_bytes),
                "max_threads_per_block": int(k.max_threads_per_block),
                "binary_version": int(k.binary_version),
                "spill_store_bytes": ptxas.get(f"cgbn_chain_{t}", {}).get("spill_store_bytes"),
            }
            for t, k in self.chain.items()
        }
        self.compile_s = time.monotonic() - t0  # nvcc (0 if cached) + module load
        archs = {v["binary_version"] for v in self.kernel_info.values()}
        self.arch = "sm_" + "/".join(str(b) for b in sorted(archs))
        if archs != {int(self.cc)}:
            print(f"[modmult] warning: cubin is {self.arch}, device is sm_{self.cc}",
                  file=sys.stderr)
        self.driver = cp.cuda.runtime.driverGetVersion()
        self.cupy_version = cp.__version__
        self._np0 = 0
        self._consts: Any = None

    def fits(self, tpi: int, block: int) -> bool:
        return block <= self.kernel_info[tpi]["max_threads_per_block"]

    def _convert(self, buf: Any, batch: int) -> int:
        """In place: every value in ``buf`` (shape (batch, 64)) -> its Montgomery form."""
        import numpy as np

        cp = self.cp
        np0_out = cp.zeros(1, dtype=cp.uint32)
        grid = (batch * CONVERT_TPI + CONVERT_BLOCK - 1) // CONVERT_BLOCK
        self.to_mont((grid,), (CONVERT_BLOCK,), (buf, self._consts, np0_out, np.int32(batch)))
        return int(np0_out.get()[0])

    def set_operands(self, m: int, a: int) -> None:
        """consts = [m, aR] with aR from CGBN's bn2mont; both cross-checked in Python."""
        if m % 2 == 0 or not 2 < m < 1 << MAX_BITS or not 0 <= a < m:
            raise SystemExit(f"gpu-cgbn needs an odd modulus of at most {MAX_BITS} bits, a < m")
        cp = self.cp
        self._consts = cp.asarray(instance_major([m, 0]))
        abuf = cp.asarray(instance_major([a]))
        np0 = self._convert(abuf, 1)
        a_mont = from_instance_major(cp.asnumpy(abuf))[0]
        want_np0 = (-pow(m, -1, 1 << 32)) % (1 << 32)
        if a_mont != a * (1 << MAX_BITS) % m or np0 != want_np0:
            raise SystemExit("gpu-cgbn: CGBN's Montgomery constants disagree with Python's "
                             f"(R = 2^{MAX_BITS} assumed)")
        self._np0 = np0
        self._consts = cp.asarray(instance_major([m, a_mont]))

    def to_montgomery(self, buf: Any, batch: int) -> None:
        self._convert(buf, batch)

    def run(self, tpi: int, block: int, buf: Any, batch: int, steps: int, ysel: int = 0) -> None:
        """Advance every chain in ``buf`` by ``steps`` Montgomery products with aR."""
        import numpy as np

        if ysel != gpu_own.Y_A:
            raise ValueError("gpu-cgbn chains only multiply by a")
        grid = (batch * tpi + block - 1) // block
        self.chain[tpi]((grid,), (block,), (
            buf, self._consts, np.uint32(self._np0), np.int32(batch), np.int32(steps)))

    def finalize(self, tpi: int, block: int, buf: Any, batch: int) -> None:
        """Out of Montgomery form (canonical, < m)."""
        import numpy as np

        grid = (batch * tpi + block - 1) // block
        self.final[tpi]((grid,), (block,), (
            buf, self._consts, np.uint32(self._np0), np.int32(batch)))


@functools.cache
def kernels() -> Kernels:
    return Kernels()


def run_chains_cgbn(
    m: int,
    a: int,
    starts: list[int],
    x: int,
    on_progress: Callable[..., None],
    *,
    config: tuple[int, int] | None = None,
    details: dict[str, Any] | None = None,
) -> tuple[list[int], str]:
    """Run ``len(starts)`` chains of ``x`` steps r <- r*a mod m with CGBN on the GPU.

    ``config`` = (threads per instance, block size) skips the autotune; ``details`` is filled
    for gpu.json (device, arch, nvcc, tuning table, kernel-only rate).
    """
    batch = len(starts)
    if batch < 1 or x < 0:
        raise SystemExit("gpu-cgbn needs at least one chain")
    if batch > MAX_BATCH:
        raise SystemExit(f"gpu-cgbn supports batch <= {MAX_BATCH} (32-bit kernel indexing)")
    k = kernels()
    cp = k.cp
    k.set_operands(m, a)
    buf = cp.asarray(instance_major(starts))
    k.to_montgomery(buf, batch)

    if config is None:
        tune = autotune.choose(k, buf, batch)
        tpi, block = int(tune["tpi"]), int(tune["block"])
    else:
        tpi, block = config
        if tpi not in TPIS or block not in BLOCKS or not k.fits(tpi, block):
            raise SystemExit(f"gpu-cgbn: config tpi={tpi} block={block} is not available")
        tune = {"source": "given", "tpi": tpi, "block": block}

    rate = float(tune.get("modmults_per_s") or 0.0)
    steps = max(1, int(LAUNCH_TARGET_S * rate / batch)) if rate > 0 else 1
    done = launches = 0
    kernel_s = 0.0
    while done < x:
        n = min(steps, x - done)
        t0 = time.monotonic()
        k.run(tpi, block, buf, batch, n)
        cp.cuda.Stream.null.synchronize()
        dt = time.monotonic() - t0
        kernel_s += dt
        launches += 1
        done += n
        on_progress(done * batch, force=False)
        steps = max(1, min(int(n * LAUNCH_TARGET_S / max(dt, 1e-6)), 4 * n))
    k.finalize(tpi, block, buf, batch)
    results = from_instance_major(cp.asnumpy(buf))
    on_progress(x * batch, force=True)

    label = f"{k.device_name} sm_{k.cc} gpu-cgbn tpi={tpi} block={block}"
    if details is not None:
        details.update({
            "device": k.device_name, "cc": k.cc, "arch": k.arch, "sm_count": k.sm_count,
            "compiler": k.compiler, "nvcc_path": str(k.nvcc.path), "driver": k.driver,
            "cupy": k.cupy_version, "cgbn_commit": build.CGBN_COMMIT,
            "source_hash": k.source_hash, "compile_s": round(k.compile_s, 3),
            "nvcc_compile_s": round(k.nvcc_compile_s, 3),
            "kernels": {str(t): v for t, v in k.kernel_info.items()},
            "config": {"tpi": tpi, "block": block}, "tune": tune,
            "launches": launches, "kernel_s": round(kernel_s, 6),
            "kernel_modmults_per_s": (x * batch / kernel_s) if kernel_s > 0 else None,
        })
    return results, label
