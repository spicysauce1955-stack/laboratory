"""The CUDA source, without running anything on a GPU.

* ``sha1pow_hash`` built as host C++ with g++ (a three-line shim stands in for ``__device__``,
  ``__forceinline__`` and ``__funnelshift_l``) and compared with hashlib: the transcription of the
  reference is checked on the CPU, with the exact constants ``build_source`` generates.
* NVRTC compiles the full source (both kernels) for each target architecture, with the options
  ``cupy.RawModule`` uses, and ptxas reports no local memory (the 16-word schedule must stay in
  registers). NVRTC needs no GPU.

GPU tests (kernels launched) live in ``test_gpu.py`` and are opt-in.
"""

from __future__ import annotations

import hashlib
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import gpu_sha1
import sha1_midstate
import verify

SHIM = """
#include <cstdio>
#define __device__
#define __forceinline__ inline
static inline unsigned int __funnelshift_l(unsigned int lo, unsigned int hi, unsigned int sh) {
    sh &= 31u;
    return sh ? (hi << sh) | (lo >> (32u - sh)) : hi;
}
"""
MAIN = r"""
int main() {
    unsigned long long n;
    while (std::scanf("%llu", &n) == 1) {
        unsigned int d[5];
        sha1pow_hash(n, d);
        std::printf("%08x%08x%08x%08x%08x\n", d[0], d[1], d[2], d[3], d[4]);
    }
    return 0;
}
"""


def host_build(tmp_path: Path, number_seed: int) -> Path:
    gxx = shutil.which("g++")
    if gxx is None:
        pytest.skip("g++ not found")
    pre = sha1_midstate.precompute(verify.derive_prefix(number_seed))
    src = tmp_path / f"host{number_seed}.cpp"
    src.write_text(SHIM + gpu_sha1.build_source(pre) + MAIN)
    exe = tmp_path / f"host{number_seed}"
    subprocess.run([gxx, "-O2", "-std=c++17", "-o", str(exe), str(src)], check=True,
                   capture_output=True)
    return exe


@pytest.mark.parametrize("number_seed", [0, 3, 2**63 - 1])
def test_cuda_hash_built_for_host_equals_hashlib(tmp_path: Path, number_seed: int) -> None:
    exe = host_build(tmp_path, number_seed)
    prefix = verify.derive_prefix(number_seed)
    rng = random.Random(f"host:{number_seed}")
    nonces = [0, 1, 0xFFFFFFFF, 1 << 32, (1 << 64) - 1] + [rng.getrandbits(64) for _ in range(2000)]
    out = subprocess.run([str(exe)], input="\n".join(map(str, nonces)) + "\n", text=True,
                         capture_output=True, check=True).stdout.split()
    assert len(out) == len(nonces)
    for n, got in zip(nonces, out, strict=True):
        assert got == hashlib.sha1(prefix + n.to_bytes(8, "big")).hexdigest(), n


def _nvrtc() -> tuple[object, object]:
    pytest.importorskip("cupy")
    try:
        from cupy._core import core
        from cupy.cuda import nvrtc

        nvrtc.getVersion()
    except Exception as e:  # noqa: BLE001 - no libnvrtc here: nothing to test
        pytest.skip(f"NVRTC unavailable: {e}")
    return core, nvrtc


@pytest.mark.parametrize("arch", ["75", "80", "86", "89", "90", "120"])
def test_kernel_compiles_for(arch: str) -> None:
    """Compile with the options cupy.RawModule uses, including the CUDA toolkit include dir it
    always adds (a stock Vast box failed that lookup until nvidia-cuda-runtime-cu12 was a
    dependency, see experiments/modmult)."""
    core, nvrtc = _nvrtc()
    include = core.add_runtime_include_dirs(())  # type: ignore[attr-defined]
    src = gpu_sha1.build_source(sha1_midstate.precompute(verify.derive_prefix(0)))
    opts = [*include, "-std=c++17", f"-arch=sm_{arch}", "--device-as-default-execution-space",
            "--ptxas-options=-v"]
    prog = nvrtc.createProgram(src, "sha1pow.cu", [], [])  # type: ignore[attr-defined]
    try:
        nvrtc.compileProgram(prog, opts)  # type: ignore[attr-defined]
    except nvrtc.NVRTCError as e:  # type: ignore[attr-defined]
        pytest.fail(f"sm_{arch}: {e}\n{nvrtc.getProgramLog(prog)}")  # type: ignore[attr-defined]
    log = nvrtc.getProgramLog(prog)  # type: ignore[attr-defined]
    assert len(nvrtc.getCUBIN(prog)) > 4_000  # type: ignore[attr-defined]
    stats = re.findall(r"(\d+) bytes stack frame, (\d+) bytes spill stores", log)
    assert stats, log  # ptxas -v reported each kernel
    assert all(frame == "0" and spill == "0" for frame, spill in stats), log
