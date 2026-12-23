"""backend=gpu: the powchain kernels (``powchain.cu``) driven through CuPy.

The source is ``powchain.cu`` behind a few variant ``#define``s (:func:`build_source`), compiled at
start-up by NVRTC via ``cupy.RawModule``; CuPy passes ``-arch=sm_XY`` for the current device, so
the module is SASS for that exact card (checked after loading against ``binary_version``).

How a task runs. The task's ``chains`` user chains (step t of chain c tries b = start_c + t) are
cut into ``N = chains * split`` internal chains, one thread each, so a card with 76 SMs is full
even at ``chains=4096``: internal chain (c, s) takes the exponents ``start_c + s + k*split`` for
k = 0, 1, ..., multiplying by ``w = v^split`` per step. A launch advances every internal chain by
the same ``n`` steps, so after k internal steps exactly the user steps ``[0, k*split)`` of every
chain are done, and a switch to a new v at that point is the CPU path's "switch at step
k*split" (``first_step = k*split``): every chain restarts at ``v_new^b`` for its next exponent
(``pc_pow``). The tried exponents, the digests and so the XOR and the hits are therefore exactly
the CPU path's, in a different order.

Launches are sized to ``launch_s`` (default 0.5 s); between launches the hit buffer is read and
its rows are resolved to every (i, j) on the host (``keytable``) and appended to ``LAB_LIVE_OUT``,
and ``LAB_LIVE_IN`` is re-read. A hit-buffer overflow is an error (exit 1), never a silent drop.
``v_mode=rotate`` drives the same switch path from the epoch (``floor(unix_time / rotate_s)``,
read once per launch) instead of ``LAB_LIVE_IN``'s ``swaps``; see ``run_launches``.
Everything that needs CuPy imports it inside functions, so this module imports without it.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import derive
import keytable

SOURCE = Path(__file__).with_name("powchain.cu")
VARIANTS = ("full", "mul_only", "hash_only", "no_lookup")
VARIANT_DEFINES = {"full": None, "mul_only": "MUL_ONLY", "hash_only": "HASH_ONLY",
                   "no_lookup": "NO_LOOKUP"}
KERNEL_NAMES = ("pc_chain", "pc_pow", "pc_sha1_test")
# Multiplication implementations (task parameter ``mul_impl``). All give the same canonical
# y*w mod p bit for bit; they differ only in the schedule and so in speed. Measured on five card
# models of three architectures (RTX 3090 sm_86; RTX 4080, 4090 sm_89; RTX 5080, 5090 sm_120),
# full step vs mont32: eo +28% / +42% (5080 / 4080), r28 +3% / -8%, shoup +50% / +75%; shoup over
# eo: +15% 5080, +22% 4080, +27% 4090, +13% 5090, but -18% on the 3090 (probes, 2026-12-21). The
# default is a measurement, not a property of the arithmetic: on any other card model run
# gpu_probe.py (it compares every impl with mont32 in check2.impls) before relying on it.
#   mont32  64 x 32-bit limbs, MonPro with R = 2^2048 (the original kernel).
#   eo      the same 32-bit MonPro (R = 2^2048) with the accumulator split into two lanes of
#           pair-aligned carry chains, so the compiler need not realign registers every row.
#   eo16    eo with 16 rows per unrolled loop body instead of 8 (fewer back-edge register moves,
#           twice the code).
#   shoup   the chain step as a fixed-multiplier product (w and floor(w*R/p) precomputed per
#           epoch; ~6,300 instead of 8,192 wide multiply-adds, canonical result, no Montgomery R);
#           pc_pow, whose multiplier changes, still uses the eo Montgomery product.
#   shoupf  shoup with both low products accumulated row by row (fewer instructions on sm_89,
#           heavy register spills in ptxas for sm_120).
#   shoupl  shoup with the two low products as one two-pass loop (half the code for the
#           instruction cache; the full step of shoup is ~190 KB of SASS).
#   r28     74 x 28-bit limbs held as 64-bit lazy accumulators (no carry chains in the row loop),
#           MonPro with R = 2^2072; operands are repacked from / to 32-bit limbs around each
#           product, so the stored chain state and the hash input are unchanged.
SHOUP_IMPLS = ("shoup", "shoupf", "shoupl")
IMPLS = ("mont32", "r28", "eo", "eo16", "shoup", "shoupf", "shoupl")
BASELINE_IMPL = "mont32"  # the original kernel: the reference the others are measured against
DEFAULT_IMPL = "shoup"  # measured faster than eo and mont32 on sm_86 / sm_89 / sm_120 cards
# Below sm_86 (unmeasured) eo stays. sm_86 moved to shoup in the lookup round: with the plain
# lookup shoup's full step lost to eo on an RTX 3090 (0.334 vs 0.395 G/s), with its auto lookup
# (pipe_csb_fence) it wins (0.585, its no_lookup ceiling).
AMPERE_IMPL = "eo"
SHOUP_FROM_CC = 86
# ... except on sm_86 with the lookup pinned to one of these: shoup's full step then lost to eo
# (RTX 3090, round 4: plain 0.334 / fence 0.340 vs eo 0.395 / 0.396 G/s), so auto keeps eo
EO_ON_SM86_LOOKUPS = ("plain", "fence")
AUTO_IMPL = "auto"  # the task's default ``mul_impl``: resolve_impl picks per architecture
# Key-table lookup schedules (task parameter ``lookup``; powchain.cu, "the key-table lookup"):
# ``plain`` is the original. The load hint (cs = evict-first loads of the pre-filter word and the
# binary search, csb = of the pre-filter word only), ``pipe`` (the pre-filter word loaded
# before the multiply, tested after it) and ``fence`` (the binary search starts from a 2^16-row
# index of the table: keytable.fence) change only the schedule: every one reports the same hits
# in the same (chain, step, h). ``auto`` (resolve_lookup) is per architecture and impl.
LOOKUP_LOADS = {"plain": 0, "cs": 1, "csb": 2}
LOOKUPS = ("plain", "cs", "csb", "pipe", "pipe_cs", "pipe_csb", "fence", "csb_fence",
           "pipe_fence", "pipe_csb_fence")
# auto below sm_89 (measured on sm_86): the evict-first pre-filter load with the fence index, and
# for shoup the pipelined test as well (only all three reach shoup's no_lookup ceiling there)
AUTO_LOOKUP_SMALL_L2 = {"shoup": "pipe_csb_fence", "shoupf": "csb_fence", "shoupl": "pipe_cs"}
# auto from sm_89 below sm_120 (measured on sm_89): the pipelined test, with the fence index
AUTO_LOOKUP_SM89 = {"shoup": "pipe_fence", "shoupf": "pipe", "shoupl": "pipe_fence"}
DEFAULT_LOOKUP = "plain"
AUTO_LOOKUP = "auto"
NLIMBS = 64
MAX_BITS = NLIMBS * 32  # R = 2^2048
NL28 = 74  # r28 limbs
RADIX28 = 28  # bits per r28 limb
BLOCKS = (64, 128, 256, 512)  # threads per block (multiples of 32: the warp XOR reduction)
PER_SM = (1024, 2048, 4096)  # internal chains (threads) per SM: N = sm_count * per_sm
HIT_CAP = 1 << 18  # hit rows per launch; the host reads and clears them after each launch
MAX_BATCH = 1 << 25  # internal chains: 32-bit indices in the kernel
TUNE_BUDGET_S = 2.0
OCCUPANCY_WARN = 0.75  # warn when a task's internal chains < this x the tuned target
POW_BLOCK = 64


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


def resolve_impl(impl: str, cc: str | int, lookup: str = AUTO_LOOKUP) -> str:
    """``auto`` -> DEFAULT_IMPL from compute capability SHOUP_FROM_CC (86) up, AMPERE_IMPL below,
    and AMPERE_IMPL on sm_86-88 when the task pins ``lookup`` (the requested one, before
    resolve_lookup) to one of EO_ON_SM86_LOOKUPS; any other name is returned unchanged.
    Measured: sm_86 (RTX 3090), sm_89 (RTX 4080, 4090), sm_120 (RTX 5080, 5090). Every other
    architecture (sm_70/75 Turing, sm_80 A100, sm_90 H100, ...) is an extrapolation: run
    gpu_probe.py there before relying on it."""
    if impl != AUTO_IMPL:
        return impl
    if int(cc) < SHOUP_FROM_CC or (int(cc) < 89 and lookup in EO_ON_SM86_LOOKUPS):
        return AMPERE_IMPL
    return DEFAULT_IMPL


def device_cc() -> str:
    """The current device's compute capability (e.g. "86"), without compiling anything."""
    import cupy

    return str(cupy.cuda.Device().compute_capability)


def auto_impl(lookup: str = AUTO_LOOKUP) -> str:
    """What ``mul_impl=auto`` picks on the current device (for a task asking for ``lookup``)."""
    return resolve_impl(AUTO_IMPL, device_cc(), lookup)


def resolve_lookup(lookup: str, cc: str | int, impl: str) -> str:
    """``auto`` -> the lookup schedule measured fastest for ``impl`` (an already resolved
    mul_impl) on this architecture; any other name is returned unchanged. The shoup family:
    below sm_89 AUTO_LOOKUP_SMALL_L2 (RTX 3090, whose 6 MB L2 cannot hold the 32 MB pre-filter:
    shoup pipe_csb_fence 0.585 G/s = its no_lookup ceiling, vs plain 0.334, csb 0.472, pipe_csb
    0.483, pipe_fence 0.472; shoupf csb_fence 0.505 vs plain 0.372; shoupl pipe_cs 0.434 vs
    0.351); from sm_89 the pipelined test (their L2 holds the
    pre-filter and evict-first costs up to 25% there): AUTO_LOOKUP_SM89 below sm_120 (RTX 4090,
    shoup pipe_fence 1.347 vs pipe 1.279 vs plain 1.156 G/s), ``pipe`` from sm_120 (RTX 5080
    0.845 vs 0.807; the fence was not measured there). The other impls keep ``plain`` (eo's
    lookup already costs ~1%; mont32/r28/eo16 were not measured). sm_86/89/120 are measured,
    the rest is extrapolation along the L2 size."""
    if lookup != AUTO_LOOKUP:
        return lookup
    if impl in SHOUP_IMPLS:
        if int(cc) < 89:
            return AUTO_LOOKUP_SMALL_L2[impl]
        return AUTO_LOOKUP_SM89[impl] if int(cc) < 120 else "pipe"
    return DEFAULT_LOOKUP


def auto_lookup(impl: str) -> str:
    """What ``lookup=auto`` picks on the current device for ``impl``."""
    return resolve_lookup(AUTO_LOOKUP, device_cc(), impl)


def lookup_defines(lookup: str) -> list[str]:
    """The ``#define``s of a lookup schedule from its ``_``-joined tokens: ``pipe``, a load hint
    (``cs``/``csb``, else plain) and ``fence`` (see LOOKUPS)."""
    if lookup not in LOOKUPS:
        raise ValueError(f"lookup must be one of {LOOKUPS}, got {lookup!r}")
    tokens = set(lookup.split("_"))
    load = next((t for t in tokens if t in LOOKUP_LOADS), "plain")
    defs = [f"#define PC_LOOKUP_LD {LOOKUP_LOADS[load]}"]
    if "pipe" in tokens:
        defs.append("#define PC_LOOKUP_PIPE")
    if "fence" in tokens:
        defs.append("#define PC_LOOKUP_FENCE")
    return defs


def build_source(variant: str = "full", impl: str = DEFAULT_IMPL,
                 lookup: str = DEFAULT_LOOKUP) -> str:
    """``powchain.cu`` with the variant's, the multiplication impl's and the lookup schedule's
    ``#define``s prepended."""
    if variant not in VARIANTS:
        raise ValueError(f"variant must be one of {VARIANTS}, got {variant!r}")
    if impl not in IMPLS:
        raise ValueError(f"mul_impl must be one of {IMPLS}, got {impl!r}")
    defs = lookup_defines(lookup)
    if VARIANT_DEFINES[variant]:
        defs.append(f"#define {VARIANT_DEFINES[variant]}")
    if impl == "r28":
        defs.append("#define PC_MUL_R28")
    elif impl in SHOUP_IMPLS:
        defs.append("#define PC_MUL_EO")  # pc_pow's Montgomery product
        defs.append("#define PC_MUL_SHOUP")
        if impl == "shoupf":
            defs.append("#define PC_SHOUP_FUSED")
        elif impl == "shoupl":
            defs.append("#define PC_SHOUP_LOOP")
    elif impl in ("eo", "eo16"):
        defs.append("#define PC_MUL_EO")
        if impl == "eo16":
            defs.append("#define EO_U 16")
    defs.append(f'#define POWCHAIN_IMPL "{impl}"')
    defs.append(f'#define POWCHAIN_LOOKUP "{lookup}"')
    defs.append(f'#define POWCHAIN_VARIANT "{variant}"')
    return "\n".join(defs) + "\n" + SOURCE.read_text()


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


def r_bits(impl: str = DEFAULT_IMPL) -> int:
    """log2 of the Montgomery radix R of ``impl``."""
    return NL28 * RADIX28 if impl == "r28" else MAX_BITS


def to_limbs28(values: list[int]) -> Any:
    """``values`` (each < 2^2072) -> uint32 array of shape (74, len(values)), 28 bits per limb."""
    import numpy as np

    mask = (1 << RADIX28) - 1
    return np.array([[(v >> (RADIX28 * i)) & mask for v in values] for i in range(NL28)],
                    dtype=np.uint32).reshape(NL28, len(values))


def from_limbs28(arr: Any) -> list[int]:
    """Inverse of ``to_limbs28`` (host array)."""
    return [sum(int(arr[i, c]) << (RADIX28 * i) for i in range(NL28)) for c in range(arr.shape[1])]


def shoup_constant(w: int, p: int) -> int:
    """floor(w * 2^2048 / p): the precomputed quotient of the fixed-multiplier product (< R for
    w < p)."""
    return (w << MAX_BITS) // p


def mont_hat(v: int, p: int, impl: str = DEFAULT_IMPL) -> int:
    """v * R mod p (R = 2^r_bits(impl)): MonPro(y, v_hat) = y * v mod p."""
    return v * (1 << r_bits(impl)) % p


def choose_split(steps: int, chains: int, target: int) -> int:
    """The largest divisor of ``steps`` (user steps per chain) that is at most
    ``max(1, target // chains)``: internal chains N = chains * split ~ ``target`` threads."""
    d = min(max(1, target // chains), steps)
    while steps % d:
        d -= 1
    return d


class DeviceTable:
    """The key table on the device: pre-filter bitmap and the sorted exact values."""

    def __init__(self, cp: Any, kt: keytable.KeyTable) -> None:
        self.kt = kt
        self.bitmap = cp.asarray(kt.bitmap)
        self.lows = cp.asarray(kt.lows)
        self.nlows = len(kt.lows)
        self.fence = cp.asarray(kt.fence)
        self.fshift = kt.fence_shift
        self.fmask = (1 << kt.f_bits) - 1
        self.lowmask = (1 << kt.difficulty) - 1


class Kernels:
    """The compiled module of one variant for the current device."""

    def __init__(self, variant: str = "full", impl: str = DEFAULT_IMPL,
                 lookup: str = DEFAULT_LOOKUP) -> None:
        import cupy as cp

        self.cp = cp
        self.variant = variant
        self.impl = impl
        self.lookup = lookup
        dev = cp.cuda.Device()
        props = cp.cuda.runtime.getDeviceProperties(dev.id)
        name = props["name"]
        self.device_name = name.decode() if isinstance(name, bytes) else str(name)
        self.cc = str(dev.compute_capability)  # e.g. "89"
        self.sm_count = int(props["multiProcessorCount"])
        # recorded only (gpu.json, probe.json): the L2 size is what splits the lookup schedules
        # (resolve_lookup's classes are keyed on the architecture, measured on three models)
        self.l2_cache_bytes = int(props.get("l2CacheSize", 0))
        self.clock_khz = int(props.get("clockRate", 0))
        self.mem_clock_khz = int(props.get("memoryClockRate", 0))
        src = build_source(variant, impl, lookup)
        self.source_hash = hashlib.sha256(src.encode()).hexdigest()[:16]
        # the key covers powchain.cu's bytes, so any edit of the source misses old cache entries
        # (one retune per card and impl); the original kernel's tag stays empty, the others add
        # their impl name, and a lookup schedule other than plain its name
        tag = variant.encode() + (b"" if impl == BASELINE_IMPL else b"+" + impl.encode())
        tag += b"" if lookup == DEFAULT_LOOKUP else b"/" + lookup.encode()
        self.template_hash = hashlib.sha256(SOURCE.read_bytes() + tag).hexdigest()[:16]
        t0 = time.monotonic()
        self.module = cp.RawModule(code=src, options=("-std=c++17",))
        self.chain = self.module.get_function("pc_chain")
        self.pow = self.module.get_function("pc_pow")
        self.sha = self.module.get_function("pc_sha1_test")
        # Reading the attributes forces the (lazy) compile + load, so it is timed here.
        self.kernel_info = {
            n: {
                "regs": int(k.num_regs),
                "local_bytes": int(k.local_size_bytes),
                "max_threads_per_block": int(k.max_threads_per_block),
                "binary_version": int(k.binary_version),
            }
            for n, k in (("pc_chain", self.chain), ("pc_pow", self.pow), ("pc_sha1_test", self.sha))
        }
        self.compile_s = time.monotonic() - t0
        built = {v["binary_version"] for v in self.kernel_info.values()}
        self.arch = "sm_" + "/".join(str(b) for b in sorted(built))
        if built != {int(self.cc)}:
            print(f"[powchain] warning: kernel built for {self.arch}, device is sm_{self.cc} "
                  "(NVRTC older than the card?)", file=sys.stderr)
        for n, info in self.kernel_info.items():
            if info["local_bytes"]:
                print(f"[powchain] note: {n} ({variant}/{impl}/{lookup}) uses "
                      f"{info['local_bytes']} bytes of local memory (register spill)",
                      file=sys.stderr)
        self.nvrtc = ".".join(str(v) for v in cp.cuda.nvrtc.getVersion())
        self.compiler = f"nvrtc {self.nvrtc}"
        self.driver = cp.cuda.runtime.driverGetVersion()
        self.cupy_version = cp.__version__
        self.p = 0

    def fits(self, block: int) -> bool:
        return block <= self.kernel_info["pc_chain"]["max_threads_per_block"]

    def _put(self, name: str, host: Any) -> None:
        dst = self.cp.ndarray(host.shape, self.cp.uint32, self.module.get_global(name))
        dst.set(host)

    def set_modulus(self, p: int) -> None:
        import numpy as np

        if p % 2 == 0 or p.bit_length() != MAX_BITS:
            raise SystemExit(f"powchain needs an odd {MAX_BITS}-bit modulus (R < 2p)")
        self.p = p
        mprime = (-pow(p, -1, 1 << 32)) % (1 << 32)
        self._put("c_m", to_limbs([p]).reshape(-1))
        self._put("c_mprime", np.array([mprime], dtype=np.uint32))
        if self.impl in SHOUP_IMPLS:
            neg = (1 << (32 * (NLIMBS + 1))) - p  # 2^2080 - p, 65 words
            self._put("c_np", np.array([(neg >> (32 * k)) & 0xFFFFFFFF for k in range(NLIMBS + 1)],
                                       dtype=np.uint32))
        if self.impl == "r28":
            mp28 = (-pow(p, -1, 1 << RADIX28)) % (1 << RADIX28)
            self._put("c_m28", to_limbs28([p]).reshape(-1))
            self._put("c_mp28", np.array([mp28], dtype=np.uint32))

    def set_multiplier(self, v: int, split: int) -> None:
        """c_base = v*R mod p (pc_pow), c_step = v^split * R mod p (the per-step multiplier)."""
        p = self.p
        base_hat = mont_hat(v, p, self.impl)
        step_hat = mont_hat(pow(v, split, p), p, self.impl)
        self._put("c_base", to_limbs([base_hat]).reshape(-1))
        self._put("c_step", to_limbs([step_hat]).reshape(-1))
        self.step_w = pow(v, split, p)  # the plain per-step multiplier (for host-side checks)
        if self.impl in SHOUP_IMPLS:
            self._put("c_ws", to_limbs([self.step_w]).reshape(-1))
            self._put("c_wq", to_limbs([shoup_constant(self.step_w, p)]).reshape(-1))
        if self.impl == "r28":
            self._put("c_b28", to_limbs28([base_hat]).reshape(-1))
            self._put("c_y28", to_limbs28([step_hat]).reshape(-1))

    def pow_all(self, ys: Any, batch: int, base: int, steps_user: int, split: int, k0: int) -> None:
        """ys[:, n] = v^b mod p, b = base + (n // split)*steps_user + n % split + k0*split."""
        import numpy as np

        block = min(POW_BLOCK, self.kernel_info["pc_pow"]["max_threads_per_block"])
        self.pow(((batch + block - 1) // block,), (block,), (
            ys, np.int32(batch), np.uint64(base), np.uint64(steps_user), np.uint32(split),
            np.uint64(k0)))

    def launch(self, block: int, ys: Any, batch: int, t0: int, steps: int, tab: DeviceTable,
               buf: dict[str, Any]) -> None:
        import numpy as np

        self.chain(((batch + block - 1) // block,), (block,), (
            ys, np.int32(batch), np.uint64(t0), np.uint32(steps), tab.bitmap, tab.lows,
            np.uint32(tab.nlows), tab.fence, np.uint32(tab.fshift), np.uint64(tab.lowmask),
            np.uint64(tab.fmask), buf["count"],
            buf["chain"], buf["step"], buf["h"], np.uint32(HIT_CAP), buf["xor"]))

    def buffers(self) -> dict[str, Any]:
        cp = self.cp
        return {
            "count": cp.zeros(1, dtype=cp.uint64),
            "chain": cp.zeros(HIT_CAP, dtype=cp.uint32),
            "step": cp.zeros(HIT_CAP, dtype=cp.uint64),
            "h": cp.zeros(HIT_CAP * 5, dtype=cp.uint32),
            "xor": cp.zeros(5, dtype=cp.uint32),
        }

    def sha1_of(self, values: list[int]) -> list[int]:
        """SHA-1 digests (as ints) of the 256-byte big-endian forms of ``values``, on the GPU."""
        import numpy as np

        cp = self.cp
        n = len(values)
        dev = cp.asarray(to_limbs(values))
        out = cp.zeros(n * 5, dtype=cp.uint32)
        self.sha(((n + 63) // 64,), (64,), (dev, np.int32(n), out))
        words = cp.asnumpy(out).reshape(n, 5)
        return [int("".join(f"{int(w):08x}" for w in row), 16) for row in words]


@functools.cache
def kernels(variant: str = "full", impl: str = DEFAULT_IMPL,
            lookup: str = DEFAULT_LOOKUP) -> Kernels:
    return Kernels(variant, impl, lookup)


# ---- autotune ---------------------------------------------------------------------------------

def cache_dir() -> Path:
    env = os.environ.get("POWCHAIN_CACHE_DIR")
    return Path(env) if env else Path.home() / ".cache" / "lab-powchain"


def cache_path(device_name: str, cc: str) -> Path:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", device_name).strip("_") or "gpu"
    return cache_dir() / f"{slug}-{cc}.json"


def load_entry(path: Path, key: str) -> dict[str, Any] | None:
    try:
        entry = json.loads(path.read_text())["entries"][key]
        int(entry["block"]), int(entry["per_sm"]), float(entry["tries_per_s"])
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
        print(f"[powchain] autotune cache not written ({e})", file=sys.stderr)


def scratch_chains(k: Kernels, batch: int) -> Any:
    """``batch`` arbitrary 2048-bit values below R (x < R is all the kernel needs to run)."""
    import numpy as np

    # Host-generated (numpy): cupy.random needs cuRAND, which a base CUDA image does not have.
    rng = np.random.default_rng(12345)
    return k.cp.asarray(rng.integers(0, 1 << 32, size=(NLIMBS, batch), dtype=np.uint32))


def timed_launch(k: Kernels, block: int, ys: Any, batch: int, steps: int, tab: DeviceTable,
                 buf: dict[str, Any]) -> float:
    cp = k.cp
    a, b = cp.cuda.Event(), cp.cuda.Event()
    a.record()
    k.launch(block, ys, batch, 0, steps, tab, buf)
    b.record()
    b.synchronize()
    return float(cp.cuda.get_elapsed_time(a, b)) / 1000.0


def kernel_rate(k: Kernels, tab: DeviceTable, block: int, batch: int, seconds: float,
                check: dict[str, Any] | None = None) -> float:
    """Tries per second of ``k``'s chain kernel on scratch chains (warm-up, then one launch
    sized to about ``seconds``). The scratch buffers keep tuning out of the task's results.
    With ``check`` (a dict) a sample of the chains' start and final values is stored in it (see
    ``scratch_state_ok``): the timed launch is a full-volume run of the kernel, so it is also a
    free correctness test of the implementation being timed."""
    ys, buf = scratch_chains(k, batch), k.buffers()
    cols = sorted({0, batch - 1, *range(0, batch, max(1, batch // 6))})
    if check is not None:
        check["start"] = from_limbs(k.cp.asnumpy(ys[:, cols]))
    t1 = timed_launch(k, block, ys, batch, 2, tab, buf)
    n = max(2, min(int(seconds * 2 / max(t1, 1e-6)), 1 << 16))
    t = timed_launch(k, block, ys, batch, n, tab, buf)
    if check is not None:
        check.update(p=k.p, w=k.step_w, steps=2 + n, end=from_limbs(k.cp.asnumpy(ys[:, cols])))
    return n * batch / t if t > 0 else 0.0


def scratch_state_ok(check: dict[str, Any]) -> bool:
    """The sampled chains' final values equal start * w^steps mod p (Python integers)."""
    p, w, steps = check["p"], check["w"], check["steps"]
    mult = pow(w, steps, p)
    return len(check["start"]) > 0 and all(
        e == s * mult % p for s, e in zip(check["start"], check["end"], strict=True))


def tune(k: Kernels, tab: DeviceTable, budget_s: float = TUNE_BUDGET_S) -> dict[str, Any]:
    cands = [(b, s) for b in BLOCKS for s in PER_SM if k.fits(b)]
    per = budget_s / max(1, len(cands))
    t_start = time.monotonic()
    table: list[dict[str, Any]] = []
    for block, per_sm in cands:
        if time.monotonic() - t_start > 2 * budget_s:
            table.append({"block": block, "per_sm": per_sm, "skipped": "over budget"})
            continue
        batch = min(k.sm_count * per_sm, MAX_BATCH)
        rate = kernel_rate(k, tab, block, batch, per)
        table.append({"block": block, "per_sm": per_sm, "batch": batch, "tries_per_s": rate})
    rows = [r for r in table if "tries_per_s" in r]
    best = max(rows, key=lambda r: r["tries_per_s"])
    return {"block": best["block"], "per_sm": best["per_sm"], "tries_per_s": best["tries_per_s"],
            "tune_s": round(time.monotonic() - t_start, 3), "table": table}


def choose(k: Kernels, tab: DeviceTable) -> dict[str, Any]:
    """The cached launch config for (device, kernel template), else a fresh tune."""
    path = cache_path(k.device_name, k.cc)
    key = k.template_hash
    hit = load_entry(path, key)
    if hit is not None and k.fits(int(hit["block"])):
        hit["source"] = f"cache {path}"
        return hit
    result = tune(k, tab)
    result["tuned_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    store_entry(path, key, result, {"device": k.device_name, "cc": k.cc, "compiler": k.compiler})
    print(f"[powchain] autotune {k.device_name} sm_{k.cc} in {result['tune_s']}s -> "
          f"block={result['block']} per_sm={result['per_sm']} "
          f"({result['tries_per_s']:.3g} tries/s)", file=sys.stderr)
    result["source"] = "measured"
    return result


# ---- one task ---------------------------------------------------------------------------------

def hits_from_buffers(
    cp: Any, buf: dict[str, Any], count: int, split: int, starts_base: int, steps_user: int
) -> list[tuple[int, int, int, int]]:
    """(user step, user chain, b, h) of each reported row, sorted by (step, chain)."""
    chain = cp.asnumpy(buf["chain"][:count])
    step = cp.asnumpy(buf["step"][:count])
    words = cp.asnumpy(buf["h"][: count * 5]).reshape(count, 5)
    rows = []
    for n, kk, w in zip(chain.tolist(), step.tolist(), words, strict=True):
        c, s = divmod(int(n), split)
        t = int(kk) * split + s
        h = int("".join(f"{int(x):08x}" for x in w), 16)
        rows.append((t, c, starts_base + c * steps_user + t, h))
    rows.sort()
    return rows


def occupancy(steps_user: int, chains: int, target: int) -> dict[str, Any]:
    """The internal-chain count a task really gets against the tuned target (sm_count * per_sm).
    ``choose_split`` only takes divisors of ``steps_user``, so a steps_user with few small
    divisors can leave N = chains * split well short of what the autotune measured."""
    split = choose_split(steps_user, chains, target)
    n = chains * split
    return {"chains": chains, "steps_user": steps_user, "split": split, "internal_chains": n,
            "target": target, "ratio": n / target if target else 0.0,
            "ok": n >= OCCUPANCY_WARN * target}


def recommend_chains(work: int, target: int, prefer: int = 4096) -> int:
    """The power-of-two ``chains`` dividing ``work`` closest to ``prefer`` (in log2) whose task
    reaches the occupancy threshold; if none does, the one with the most internal chains."""
    ok: list[int] = []
    best, best_n = 1, 0
    for e in range(0, 21):
        chains = 1 << e
        if work % chains or chains > MAX_BATCH:
            continue
        n = chains * choose_split(work // chains, chains, target)
        if OCCUPANCY_WARN * target <= n <= MAX_BATCH:
            ok.append(chains)
        if n > best_n:
            best, best_n = chains, n
    if ok:
        return min(ok, key=lambda c: abs(c.bit_length() - prefer.bit_length()) * 2 + (c < prefer))
    return best


_SMI_QUERY = "clocks.sm,clocks.mem,temperature.gpu,power.draw,clocks_throttle_reasons.active"


def _smi_field(raw: str, kind: Callable[[str], Any]) -> Any:
    try:
        v = kind(raw.strip())
    except (ValueError, TypeError):  # "[N/A]", "[Not Supported]", garbage
        return None
    return v if isinstance(v, int) or math.isfinite(v) else None  # nan/inf are not JSON


def read_gpu_telemetry(run: Callable[..., Any] = subprocess.run,
                       timeout_s: float = 2.0) -> dict[str, Any] | None:
    """One ``nvidia-smi`` read of the first GPU: ``{"sm_mhz", "mem_mhz", "temp_c", "power_w",
    "throttle", "read_s"}`` (throttle = the active-reasons bitmask; ``read_s`` the read's own
    duration, s), a field that is ``[N/A]`` or unparsable null (nan/inf too, so the line stays
    valid JSON). None when the binary is missing, it times out or hangs (even in uninterruptible
    sleep: the read runs in an abandoned daemon thread), exits non-zero, or prints nothing
    parsable. Reads GPU 0 (no ``-i``): the benchmark uses one GPU, and on a multi-GPU host this is
    not ``CUDA_VISIBLE_DEVICES``-aware.
    Never raises: telemetry must not stop the search, and it costs at most ``timeout_s``. The
    search never waits for it: :func:`start_gpu_telemetry` runs it in its own thread."""
    cmd = ["nvidia-smi", f"--query-gpu={_SMI_QUERY}", "--format=csv,noheader,nounits"]
    box: list[Any] = []

    def work() -> None:
        try:
            box.append(run(cmd, capture_output=True, text=True, timeout=timeout_s, check=False))
        except Exception:  # noqa: BLE001 - missing binary, timeout, odd OS error
            pass

    # subprocess.run waits on the child after killing it, which blocks forever on a process in
    # uninterruptible driver sleep: the bound is the join, and a stuck thread is abandoned.
    t0 = time.monotonic()
    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(timeout_s)
    read_s = time.monotonic() - t0
    if th.is_alive() or not box or box[0].returncode != 0:
        return None
    lines = str(box[0].stdout).strip().splitlines()
    if not lines:
        return None
    f = lines[0].split(",") + [""] * 5
    out = {"sm_mhz": _smi_field(f[0], int), "mem_mhz": _smi_field(f[1], int),
           "temp_c": _smi_field(f[2], int), "power_w": _smi_field(f[3], float),
           "throttle": _smi_field(f[4], lambda x: int(x, 16))}
    if all(v is None for v in out.values()):
        return None
    out["read_s"] = round(read_s, 3)
    return out


def start_gpu_telemetry(read: Callable[[], dict[str, Any] | None] = read_gpu_telemetry,
                        ) -> Callable[[], dict[str, Any] | None]:
    """Start one telemetry read in a daemon thread and return at once (measure mode, at an epoch
    switch). The returned getter gives the read's result if it has finished and None if it has
    not (or failed); it never waits, so the search never idles for ``nvidia-smi``."""
    box: list[dict[str, Any] | None] = []

    def work() -> None:
        try:
            box.append(read())
        except Exception:  # noqa: BLE001 - never stops the search
            box.append(None)

    threading.Thread(target=work, daemon=True).start()
    return lambda: box[0] if box else None


def _telemetry_start(rotate: dict[str, Any]) -> Callable[[], Any] | None:
    """Start this epoch's read (``rotate["telemetry"]``, a :func:`start_gpu_telemetry`-like
    starter returning a getter); None when there is none or it fails."""
    fn = rotate.get("telemetry")
    if fn is None:
        return None
    try:
        return fn()  # type: ignore[no-any-return]
    except Exception:  # noqa: BLE001 - never stops the search
        return None


def _telemetry_take(pending: Callable[[], Any] | None) -> dict[str, Any] | None:
    """The result of the read started at the last switch, if it has finished; never waits."""
    if pending is None:
        return None
    try:
        got = pending()
    except Exception:  # noqa: BLE001 - never stops the search
        return None
    return got if isinstance(got, dict) else None


def run_launches(
    *, k: Any, cp: Any, pc: Any, tab: Any, kt: keytable.KeyTable, ys: Any, buf: dict[str, Any],
    block: int, batch: int, split: int, total_k: int, base: int, steps_user: int,
    difficulty: int, p: int, n_steps: int, launch_s: float, live_in: str | None, swaps: int,
    v: int, switches: list[dict[str, Any]], out: Any, metrics: Any,
    rotate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The launch loop of a task (no CuPy of its own: ``k``/``cp`` are the kernels and the module,
    so tests drive it with fakes). Per launch: re-read LAB_LIVE_IN and, on a higher ``swaps``,
    record the switch at ``first_step = done * split`` and restart every chain with ``pow_all`` at
    ``k0 = done``; launch ``n`` internal steps; read the hit rows (count > HIT_CAP is fatal, == is
    fine), resolve each to every (i, j) (a row in no table row is fatal), append to ``out`` and
    clear the counter. ``pc`` is the powchain module (read_live, switch_record, hit_record).

    ``rotate`` = ``{"v_of": epoch -> v, "rotate_s": int, "clock": () -> unix time}`` is rotate mode:
    ``swaps`` is then the epoch, the re-read per launch is the epoch from ``clock`` (a higher one
    is a switch to ``v_of(e)``, recorded and restarted exactly as above; ``LAB_LIVE_IN``
    is read only by ``pc.read_solved``), hit lines carry ``epoch`` and a hit on a group the
    referee has solved is not written (it is still counted by the kernel and the XOR).

    Rotate mode also writes one ``stat`` line per epoch searched in (``pc.EpochStats``, every
    ``rotate["stat_every"]`` epochs, default 1): the exact tries (``n * batch`` per launch, under
    the epoch the launch ran in), the kernel rows read, the owners they resolved to, those
    written, and the owners skipped as solved (``[b, i, j]``, capped, count exact); the skipped
    owners' hit records are returned as ``solved_matches``. The result also carries
    ``rows_total``, ``owners_total`` and ``owners_solved_total`` (all launches, any mode).

    ``rotate["measure"]`` true is measure mode (``mode=measure``): ``LAB_LIVE_IN`` is never read
    (no solved mask), no hit line is written, and every owner goes into ``matches`` and into its
    epoch's stat line (``EpochStats(measure=True)``: ``matches`` capped, ``matches_n`` exact).
    GPU telemetry (``rotate["telemetry"]``, a starter returning a getter) is read without
    waiting: a read starts at each epoch switch and the next stat line written carries its result
    if it has finished (else null), so the first line's ``gpu`` is null."""
    field = "epoch" if rotate else "swaps"
    measure = bool(rotate and rotate.get("measure"))
    solved = pc.read_solved(live_in) if rotate and not measure else 0
    stats = (pc.EpochStats(swaps, out, rotate.get("stat_every", 1), measure=measure)
             if rotate else None)
    matches: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    gpu_read: Callable[[], Any] | None = None  # the telemetry read started at the last switch
    done = launches = n_hits = rows_total = owners_total = owners_solved = 0
    kernel_s = 0.0
    last_report = time.monotonic()
    while done < total_k:
        if done:
            if rotate:
                if not measure:
                    solved = pc.read_solved(live_in)
                e = derive.epoch_of(rotate["clock"](), rotate["rotate_s"])
                news = (e, rotate["v_of"](e)) if e > swaps else None
            else:
                news = pc.read_live(live_in, p)
            if news is not None and news[0] > swaps:
                swaps, v = news
                if stats is not None:
                    if measure:  # the read started as the epoch it leaves began; no wait
                        stats.gpu = _telemetry_take(gpu_read)
                        gpu_read = _telemetry_start(rotate or {})
                    stats.switch(swaps)
                switches.append(pc.switch_record(swaps, v, done * split, field))
                k.set_multiplier(v, split)
                k.pow_all(ys, batch, base, steps_user, split, done)
                cp.cuda.Stream.null.synchronize()
        n = min(n_steps, total_k - done)
        t0 = time.monotonic()
        k.launch(block, ys, batch, done, n, tab, buf)
        cp.cuda.Stream.null.synchronize()
        dt = time.monotonic() - t0
        kernel_s += dt
        launches += 1
        done += n
        if stats is not None:  # this launch ran under the epoch in force, with this mask
            stats.tries += n * batch
            stats.solved_view = solved.bit_count()
        count = int(cp.asnumpy(buf["count"])[0])
        if count > HIT_CAP:
            raise SystemExit(
                f"hit buffer overflow: {count} hits in one launch of {n} steps (capacity "
                f"{HIT_CAP}); lower launch_s or raise difficulty")
        if count:
            rows_total += count
            l_owners = l_open = 0
            for _t, _chain, b, h in hits_from_buffers(cp, buf, count, split, base, steps_user):
                owners = kt.resolve(h & ((1 << difficulty) - 1))
                if not owners:
                    raise SystemExit(
                        f"kernel reported a hit (b={b}) that is in no table row: the GPU "
                        "and the host table disagree")
                l_owners += len(owners)
                for i, j in owners:
                    if solved >> (i - 1) & 1:
                        owners_solved += 1
                        assert stats is not None
                        stats.skipped(b, i, j)
                        if len(skipped) < pc.MAX_SOLVED_MATCHES:
                            skipped.append(pc.hit_record(swaps, b, i, j, h, field))
                        continue
                    m = pc.hit_record(swaps, b, i, j, h, field)
                    matches.append(m)
                    n_hits += 1
                    if measure:  # counted in its stat line, never written as a hit
                        assert stats is not None
                        stats.matched(b, i, j)
                        continue
                    l_open += 1
                    if out:
                        out.write(json.dumps(m) + "\n")
            owners_total += l_owners
            if stats is not None:
                stats.hit_rows(count, l_owners, l_open)
            if out:
                out.flush()
            buf["count"].fill(0)
        now = time.monotonic()
        if now - last_report >= pc.REPORT_EVERY_S:
            last_report = now
            metrics.step += 1
            metrics.log("tries", done * batch)
        n_steps = max(1, min(int(n * launch_s / max(dt, 1e-6)), 4 * n))
    if stats is not None:
        if measure:
            stats.gpu = _telemetry_take(gpu_read)
        stats.close()  # the search ended: the last epoch's line
    return {"matches": matches, "launches": launches, "kernel_s": kernel_s, "hits": n_hits,
            "done": done, "solved_matches": skipped, "rows_total": rows_total,
            "owners_total": owners_total, "owners_solved_total": owners_solved}


def scan_gpu(
    c: dict[str, Any], r: derive.Run, live_in: str | None, live_out: str | None, metrics: Any,
    run_dir: Path, *, config: tuple[int, int] | None = None, variant: str = "full",
    density_shift: int = 5, clock: Callable[[], float] | None = None, impl: str | None = None,
    lookup: str | None = None,
) -> dict[str, Any]:
    """The task on the GPU. Returns what ``powchain.scan_cpu`` returns (digest_xor, matches,
    switches, started_live) and writes ``gpu.json``. ``config`` = (block, per_sm) skips the
    autotune."""
    import powchain  # the shared helpers: read_live, hit_record, start_state, REPORT_EVERY_S

    p, d = r.p, c["difficulty"]
    work, chains, seed = c["work"], c["chains"], c["seed"]
    steps_user = work // chains
    base = 1 + seed * work
    import cupy

    cc = cupy.cuda.Device().compute_capability
    asked = lookup or c.get("lookup", AUTO_LOOKUP)  # the impl choice may depend on it (sm_86)
    impl = resolve_impl(impl or c.get("mul_impl", AUTO_IMPL), cc, asked)
    if impl in ("shoupf", "shoupl") and int(cc) >= 120:
        print(f"[powchain] warning: mul_impl={impl} spills heavily on sm_120 (0.04-0.6 G/s "
              "measured on an RTX 5080); use shoup or auto", file=sys.stderr)
    lookup = resolve_lookup(asked, cc, impl)
    k = kernels(variant, impl, lookup)
    cp = k.cp
    kt = keytable.build_fast(r.prime_seed, r.key_seed, r.groups, r.group_size, r.difficulty,
                             density_shift)
    tab = DeviceTable(cp, kt)
    k.set_modulus(p)
    k.set_multiplier(r.v0, 1)  # placeholder constants so tuning (scratch values) can run

    if config is None:
        tune_info = choose(k, tab)
        block, per_sm = int(tune_info["block"]), int(tune_info["per_sm"])
    else:
        block, per_sm = config
        if block not in BLOCKS or per_sm < 1 or not k.fits(block):
            raise SystemExit(f"gpu: config block={block} per_sm={per_sm} is not available")
        tune_info = {"source": "given", "block": block, "per_sm": per_sm}
    target = min(k.sm_count * per_sm, MAX_BATCH)
    occ = occupancy(steps_user, chains, target)
    split = occ["split"]
    batch = chains * split
    if not occ["ok"]:
        rec = recommend_chains(work, target)
        print(f"[powchain] warning: this task runs {batch} internal chains, {occ['ratio']:.0%} of "
              f"the {target} the launch config was tuned for (steps per chain {steps_user} has no "
              f"divisor near {max(1, target // chains)}); throughput will be below the tuned "
              f"rate. chains={rec} would reach the target.", file=sys.stderr)
    if batch > MAX_BATCH:
        raise SystemExit(f"gpu: chains={chains} exceeds the {MAX_BATCH} internal-chain limit")
    total_k = steps_user // split  # internal steps every chain takes
    rate = float(tune_info.get("tries_per_s") or 0.0)
    n_steps = max(1, int(c["launch_s"] * rate / batch)) if rate > 0 else 1

    rotate: dict[str, Any] | None = None
    if c.get("v_mode") == "rotate":  # the epoch, once per launch, from this clock
        clock = clock or powchain.wall_clock
        swaps, v, switches = powchain.rotate_start(c, r, clock)
        started_live = False
        rotate = {"v_of": lambda e: derive.derive_v(c["key_seed"], e, p),
                  "rotate_s": c["rotate_s"], "clock": clock,
                  "stat_every": c.get("stat_every", 1), "measure": c.get("mode") == "measure"}
        if rotate["measure"]:  # one nvidia-smi read per epoch, in a thread, measure mode only
            rotate["telemetry"] = start_gpu_telemetry
    else:
        swaps, v, started_live, switches = powchain.start_state(live_in, r)
    k.set_multiplier(v, split)
    ys = cp.zeros((NLIMBS, batch), dtype=cp.uint32)
    k.pow_all(ys, batch, base, steps_user, split, 0)
    buf = k.buffers()
    out = open(live_out, "a") if live_out else None  # noqa: SIM115 - closed in finally
    try:
        ran = run_launches(
            k=k, cp=cp, pc=powchain, tab=tab, kt=kt, ys=ys, buf=buf, block=block, batch=batch,
            split=split, total_k=total_k, base=base, steps_user=steps_user, difficulty=d, p=p,
            n_steps=n_steps, launch_s=c["launch_s"], live_in=live_in, swaps=swaps, v=v,
            switches=switches, out=out, metrics=metrics, rotate=rotate)
    finally:
        if out:
            out.close()
    matches, launches, kernel_s, n_hits = (
        ran["matches"], ran["launches"], ran["kernel_s"], ran["hits"])
    xor = "".join(f"{int(w):08x}" for w in cp.asnumpy(buf["xor"]))

    details = {
        "device": k.device_name, "cc": k.cc, "arch": k.arch, "sm_count": k.sm_count,
        "l2_cache_bytes": k.l2_cache_bytes,
        "clock_khz": k.clock_khz, "mem_clock_khz": k.mem_clock_khz, "compiler": k.compiler,
        "driver": k.driver, "cupy": k.cupy_version, "source_hash": k.source_hash,
        "compile_s": round(k.compile_s, 3), "kernels": k.kernel_info, "variant": variant,
        "mul_impl": impl, "lookup": lookup,
        "config": {"block": block, "per_sm": per_sm, "chains": chains, "split": split,
                   "internal_chains": batch, "launch_s": c["launch_s"],
                   "f_bits": kt.f_bits, "table_entries": int(len(kt.lows))},
        "tune": tune_info, "launches": launches, "kernel_s": round(kernel_s, 6),
        "kernel_tries_per_s": (total_k * batch / kernel_s) if kernel_s > 0 else None,
        "hits_resolved": n_hits, "occupancy": occ, "rows_total": ran["rows_total"],
        "owners_total": ran["owners_total"], "owners_solved_total": ran["owners_solved_total"],
    }
    (run_dir / "gpu.json").write_text(json.dumps(details, indent=1))
    res = {"digest_xor": xor, "matches": matches, "switches": switches,
           "started_live": started_live}
    if rotate and not rotate["measure"]:  # measure mode skips nothing
        res["solved_matches"] = ran["solved_matches"]
    return res


def selftest(k: Kernels, p: int, seed: int = 0) -> dict[str, Any]:
    """The kernel's pieces against Python: SHA-1 of 2048-bit numbers (incl. edge values), pc_pow
    for a range of exponents, one step of the chain kernel. Returns {check: bool, ...}."""
    import random

    cp = k.cp
    rnd = random.Random(seed)
    r_ = 1 << MAX_BITS
    k.set_modulus(p)
    vals = [0, 1, p - 1, r_ - 1, 1 << 2047, *[rnd.randrange(r_) for _ in range(61)]]
    sha_ok = k.sha1_of(vals) == [derive.digest(y) for y in vals]
    v = rnd.randrange(2, p - 1)
    split, steps_user, base = 3, 1 << 20, 1 + 5 * (1 << 20)
    k.set_multiplier(v, split)
    n_pow = 97
    ys = cp.zeros((NLIMBS, n_pow), dtype=cp.uint32)
    k.pow_all(ys, n_pow, base, steps_user, split, 7)
    got = from_limbs(cp.asnumpy(ys))
    want = [pow(v, base + (n // split) * steps_user + n % split + 7 * split, p)
            for n in range(n_pow)]
    pow_ok = got == want
    # one chain step on those values: y -> y * v^split mod p, XOR of the 97 digests
    kt_run = derive.run(0, 0, 1, "1", 64)  # a 1-entry table: a hit is essentially impossible
    tab = DeviceTable(cp, keytable.build(kt_run))
    buf = k.buffers()
    steps = 4
    k.launch(64, ys, n_pow, 0, steps, tab, buf)
    cp.cuda.Stream.null.synchronize()
    got2 = from_limbs(cp.asnumpy(ys))
    w = pow(v, split, p)
    want2 = [y * pow(w, steps, p) % p for y in want]
    x_want = 0
    for y in want:
        for t in range(steps):
            x_want ^= derive.digest(y * pow(w, t, p) % p)
    x_got = int("".join(f"{int(q):08x}" for q in cp.asnumpy(buf["xor"])), 16)
    chain_ok = got2 == want2 and x_got == x_want
    edges_ok = chain_edges_ok(k, p, tab, buf)
    k.set_multiplier(v, split)
    return {"sha1": sha_ok, "pow": pow_ok, "chain": chain_ok, "edges": edges_ok}


def selftest_edge_values(p: int) -> list[int]:
    """Chain values at the edges of the kernel's input range (x < R, not only x < p)."""
    return [0, 1, p - 1, (1 << MAX_BITS) - 1, 1 << 2047]


def selftest_edge_multipliers(p: int) -> list[int]:
    return [1, p - 1, 1 << 2040]


def chain_edges_ok(k: Kernels, p: int, tab: DeviceTable, buf: dict[str, Any]) -> bool:
    """Two chain steps of the edge values under the edge multipliers, against Python. Tiny: three
    launches of five chains."""
    cp = k.cp
    vals = selftest_edge_values(p)
    ok = True
    for w in selftest_edge_multipliers(p):
        k.set_multiplier(w, 1)  # w = w^1
        ys = cp.asarray(to_limbs(vals))
        k.launch(64, ys, len(vals), 0, 2, tab, buf)
        cp.cuda.Stream.null.synchronize()
        ok = ok and from_limbs(cp.asnumpy(ys)) == [y * w * w % p for y in vals]
    return ok
