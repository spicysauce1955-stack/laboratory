"""backend=gpu-own: our own 2048-bit Montgomery CUDA kernel (``montmul.cu``) driven through CuPy.

The kernel source is compiled at start-up by NVRTC via ``cupy.RawModule``; CuPy passes
``-arch=sm_XY`` for the current device, so the module is SASS for that exact card (checked after
loading against the function's ``binary_version``). See ``montmul.cu`` for the algorithm.

Flow per task: upload the chain starts as 64x32-bit limbs (limb-major), convert them to
Montgomery form on the device (one product with R^2 mod m), run the x steps in launches sized to
~``LAUNCH_TARGET_S`` each (progress is reported after every launch), convert back (one product
with 1, then one conditional subtraction) and download. The kernel configuration
(threads-per-number x block size) comes from ``autotune``. Everything that needs CuPy imports it
inside functions, so this module imports on machines without it.
"""

from __future__ import annotations

import functools
import hashlib
import sys
import time
from pathlib import Path
from typing import Any, Callable

import autotune

NLIMBS = 64
LIMB_BITS = 32
MAX_BITS = NLIMBS * LIMB_BITS  # 2048: R = 2^2048
TPIS = (1, 4, 8, 16, 32)  # threads per number
BLOCKS = (64, 128, 256, 512)  # threads per block
Y_A, Y_R2, Y_ONE = 0, 1, 2  # c_y rows: a*R mod m, R^2 mod m, 1
SOURCE = Path(__file__).with_name("montmul.cu")
KERNEL_NAMES = tuple(f"chain_kernel<{t}>" for t in TPIS) + tuple(
    f"finalize_kernel<{t}>" for t in TPIS
)
LAUNCH_TARGET_S = 0.5  # each chain launch is sized to about this long
MAX_BATCH = 1 << 25  # kernel indices are 32-bit: 64 limbs x batch and batch x 32 lanes must fit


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


def to_limbs(values: list[int]) -> Any:
    """``values`` (each < 2^2048) -> uint32 array of shape (64, len(values)), limb-major."""
    import numpy as np

    raw = b"".join(v.to_bytes(4 * NLIMBS, "little") for v in values)
    return np.ascontiguousarray(np.frombuffer(raw, dtype="<u4").reshape(len(values), NLIMBS).T)


def from_limbs(arr: Any) -> list[int]:
    """Inverse of ``to_limbs`` (host array)."""
    import numpy as np

    rows = np.ascontiguousarray(arr.T.astype("<u4"))
    return [int.from_bytes(r.tobytes(), "little") for r in rows]


class Kernels:
    """The compiled module for the current device, plus its constant operands."""

    tpis = TPIS  # the autotune's candidates
    blocks = BLOCKS
    cache_tag = ""  # autotune cache file <device>-<cc>.json

    def __init__(self) -> None:
        import cupy as cp

        self.cp = cp
        dev = cp.cuda.Device()
        props = cp.cuda.runtime.getDeviceProperties(dev.id)
        name = props["name"]
        self.device_name = name.decode() if isinstance(name, bytes) else str(name)
        self.cc = str(dev.compute_capability)  # e.g. "89"
        self.sm_count = int(props["multiProcessorCount"])
        src = SOURCE.read_text()
        self.source_hash = hashlib.sha256(src.encode()).hexdigest()[:16]
        t0 = time.monotonic()
        self.module = cp.RawModule(
            code=src, options=("-std=c++17",), name_expressions=list(KERNEL_NAMES)
        )
        self.chain = {t: self.module.get_function(f"chain_kernel<{t}>") for t in TPIS}
        self.final = {t: self.module.get_function(f"finalize_kernel<{t}>") for t in TPIS}
        # Reading the attributes forces the (lazy) compile + load, so it is timed here.
        self.kernel_info = {
            t: {
                "regs": int(k.num_regs),
                "local_bytes": int(k.local_size_bytes),
                "max_threads_per_block": int(k.max_threads_per_block),
                "binary_version": int(k.binary_version),
            }
            for t, k in self.chain.items()
        }
        self.compile_s = time.monotonic() - t0
        built = {v["binary_version"] for v in self.kernel_info.values()}
        self.arch = "sm_" + "/".join(str(b) for b in sorted(built))
        if built != {int(self.cc)}:
            print(
                f"[modmult] warning: kernel built for {self.arch}, device is sm_{self.cc} "
                "(NVRTC older than the card?)",
                file=sys.stderr,
            )
        self.nvrtc = ".".join(str(v) for v in cp.cuda.nvrtc.getVersion())
        self.compiler = f"nvrtc {self.nvrtc}"
        self.driver = cp.cuda.runtime.driverGetVersion()
        self.cupy_version = cp.__version__

    def fits(self, tpi: int, block: int) -> bool:
        return block <= self.kernel_info[tpi]["max_threads_per_block"]

    def set_operands(self, m: int, a: int) -> None:
        """Load m, m' = -m^-1 mod 2^32 and the y operands (a*R, R^2, 1, all mod m)."""
        import numpy as np

        if m % 2 == 0 or not 2 < m < 1 << MAX_BITS:
            raise SystemExit(f"gpu-own needs an odd modulus of at most {MAX_BITS} bits")
        r = 1 << MAX_BITS
        mprime = (-pow(m, -1, 1 << LIMB_BITS)) % (1 << LIMB_BITS)
        ys = to_limbs([a * r % m, r * r % m, 1]).T.reshape(-1)  # row-major: [y0 limbs, y1, y2]
        self._put("c_m", to_limbs([m]).reshape(-1))
        self._put("c_y", np.ascontiguousarray(ys))
        self._put("c_mprime", np.array([mprime], dtype=np.uint32))

    def _put(self, name: str, host: Any) -> None:
        cp = self.cp
        dst = cp.ndarray(host.shape, cp.uint32, self.module.get_global(name))
        dst.set(host)

    def run(self, tpi: int, block: int, buf: Any, batch: int, steps: int, ysel: int) -> None:
        """Advance every chain in ``buf`` (shape (64, batch)) by ``steps`` products with y_ysel."""
        import numpy as np

        grid = (batch * tpi + block - 1) // block
        self.chain[tpi](
            (grid,), (block,), (buf, np.int32(batch), np.int32(steps), np.int32(ysel))
        )

    def finalize(self, tpi: int, block: int, buf: Any, batch: int) -> None:
        import numpy as np

        grid = (batch * tpi + block - 1) // block
        self.final[tpi]((grid,), (block,), (buf, np.int32(batch)))


@functools.cache
def kernels() -> Kernels:
    return Kernels()


def run_chains_gpu(
    m: int,
    a: int,
    starts: list[int],
    x: int,
    on_progress: Callable[..., None],
    *,
    config: tuple[int, int] | None = None,
    details: dict[str, Any] | None = None,
) -> tuple[list[int], str]:
    """Run ``len(starts)`` chains of ``x`` steps r <- r*a mod m on the GPU.

    ``config`` = (threads per number, block size) skips the autotune (tests use it to exercise
    every variant). ``details``, if given, is filled with what ran (device, arch, tuning table,
    kernel-only rate) for ``gpu.json``.
    """
    batch = len(starts)
    if batch < 1 or x < 0:
        raise SystemExit("gpu-own needs at least one chain")
    if batch > MAX_BATCH:
        raise SystemExit(f"gpu-own supports batch <= {MAX_BATCH} (32-bit kernel indexing)")
    k = kernels()
    cp = k.cp
    k.set_operands(m, a)
    buf = cp.asarray(to_limbs(starts))
    k.run(TPIS[-1], BLOCKS[0], buf, batch, 1, Y_R2)  # into Montgomery form (any variant works)

    if config is None:
        tune = autotune.choose(k, buf, batch)
        tpi, block = int(tune["tpi"]), int(tune["block"])
    else:
        tpi, block = config
        if tpi not in TPIS or block not in BLOCKS or not k.fits(tpi, block):
            raise SystemExit(f"gpu-own: config tpi={tpi} block={block} is not available")
        tune = {"source": "given", "tpi": tpi, "block": block}

    rate = float(tune.get("modmults_per_s") or 0.0)
    steps = max(1, int(LAUNCH_TARGET_S * rate / batch)) if rate > 0 else 1
    done = launches = 0
    kernel_s = 0.0
    while done < x:
        n = min(steps, x - done)
        t0 = time.monotonic()
        k.run(tpi, block, buf, batch, n, Y_A)
        cp.cuda.Stream.null.synchronize()
        dt = time.monotonic() - t0
        kernel_s += dt
        launches += 1
        done += n
        on_progress(done * batch, force=False)
        steps = max(1, min(int(n * LAUNCH_TARGET_S / max(dt, 1e-6)), 4 * n))
    k.run(tpi, block, buf, batch, 1, Y_ONE)  # out of Montgomery form
    k.finalize(tpi, block, buf, batch)
    results = from_limbs(cp.asnumpy(buf))
    on_progress(x * batch, force=True)

    label = f"{k.device_name} sm_{k.cc} gpu-own tpi={tpi} block={block}"
    if details is not None:
        details.update({
            "device": k.device_name, "cc": k.cc, "arch": k.arch, "sm_count": k.sm_count,
            "compiler": k.compiler, "nvrtc": k.nvrtc, "driver": k.driver, "cupy": k.cupy_version,
            "source_hash": k.source_hash, "compile_s": round(k.compile_s, 3),
            "kernels": {str(t): v for t, v in k.kernel_info.items()},
            "config": {"tpi": tpi, "block": block}, "tune": tune,
            "launches": launches, "kernel_s": round(kernel_s, 6),
            "kernel_modmults_per_s": (x * batch / kernel_s) if kernel_s > 0 else None,
        })
    return results, label
