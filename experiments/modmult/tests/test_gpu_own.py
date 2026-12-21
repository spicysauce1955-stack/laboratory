"""backend=gpu-own. The GPU tests are skipped without a usable CUDA device: they run on a rented
GPU (``lab submit ... --command "... pytest tests ..."``), never as a local benchmark. The
pure-Python helpers (limb packing, the autotune cache) are tested everywhere at tiny sizes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import autotune
import gpu_cgbn
import gpu_own
import verify
from derive import derive_chain_starts, derive_modulus_and_multiplier

HERE = Path(__file__).resolve().parent.parent
HAVE_GPU = gpu_own.gpu_available()
needs_gpu = pytest.mark.skipif(not HAVE_GPU, reason="no usable CUDA device")


def noop(total: int, force: bool) -> None:
    pass


def expected(m: int, a: int, starts: list[int], x: int) -> list[int]:
    ax = pow(a, x, m)
    return [s * ax % m for s in starts]


# ---- everywhere -------------------------------------------------------------------------------

def test_limb_round_trip() -> None:
    vals = [0, 1, (1 << 2048) - 1, 0xFFFFFFFF << 1000, 12345678901234567890]
    arr = gpu_own.to_limbs(vals)
    assert arr.shape == (64, len(vals)) and arr.dtype.itemsize == 4
    assert int(arr[0, 1]) == 1 and int(arr[63, 2]) == 0xFFFFFFFF
    assert gpu_own.from_limbs(arr) == vals


def test_cache_path_and_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODMULT_CACHE_DIR", str(tmp_path))
    p = autotune.cache_path("NVIDIA GeForce RTX 4090", "89")
    assert p == tmp_path / "NVIDIA_GeForce_RTX_4090-89.json"
    assert [autotune.batch_bucket(b) for b in (1, 2, 33, 4096, 4097)] == [1, 2, 64, 4096, 8192]
    assert autotune.cache_key("abc", 33) == autotune.cache_key("abc", 64) != autotune.cache_key(
        "abd", 64)


def test_cache_store_load_and_corrupt_file(tmp_path: Path) -> None:
    p = tmp_path / "sub" / "dev-89.json"
    assert autotune.load_entry(p, "k") is None
    autotune.store_entry(p, "k", {"tpi": 4, "block": 128}, {"device": "dev"})
    autotune.store_entry(p, "k2", {"tpi": 1, "block": 64}, {"device": "dev"})
    assert autotune.load_entry(p, "k") == {"tpi": 4, "block": 128}
    assert autotune.load_entry(p, "k2") == {"tpi": 1, "block": 64}
    p.write_text("{not json")
    assert autotune.load_entry(p, "k") is None
    autotune.store_entry(p, "k", {"tpi": 8, "block": 256}, {})  # overwrites a corrupt file
    assert autotune.load_entry(p, "k") == {"tpi": 8, "block": 256}


@pytest.mark.parametrize("arch", ["75", "80", "86", "89", "90", "120"])
def test_kernel_compiles_for(arch: str) -> None:
    """NVRTC needs no GPU: compile montmul.cu for each target architecture with the options
    cupy.RawModule uses, including the CUDA toolkit include dir it always adds (on a stock Vast box
    that lookup failed until nvidia-cuda-runtime-cu12 became a dependency)."""
    pytest.importorskip("cupy")
    from cupy._core import core
    from cupy.cuda import nvrtc

    include = core.add_runtime_include_dirs(())  # raises if the headers cannot be found
    opts = [*include, "-std=c++17", f"-arch=sm_{arch}", "--device-as-default-execution-space"]
    prog = nvrtc.createProgram(gpu_own.SOURCE.read_text(), "montmul.cu", [], [])
    for name in gpu_own.KERNEL_NAMES:
        nvrtc.addNameExpression(prog, name)
    try:
        nvrtc.compileProgram(prog, opts)
    except nvrtc.NVRTCError as e:
        pytest.fail(f"sm_{arch}: {e}\n{nvrtc.getProgramLog(prog)}")
    assert len(nvrtc.getCUBIN(prog)) > 10_000  # SASS for that exact architecture


@pytest.mark.skipif(HAVE_GPU, reason="checks the no-GPU path")
def test_without_gpu_auto_is_cpu_and_gpu_own_refuses(tmp_path: Path) -> None:
    import modmult

    assert modmult.resolve_backend("auto", 2048) == "cpu"
    env = {**os.environ, "LAB_RUN_DIR": str(tmp_path / "r"), "LAB_SEED": "0"}
    proc = subprocess.run(
        [sys.executable, str(HERE / "modmult.py"), "work=16", "batch=8", "backend=gpu-own"],
        env=env, cwd=HERE, capture_output=True, text=True,
    )
    assert proc.returncode != 0 and "CUDA" in proc.stderr


# ---- on a GPU ---------------------------------------------------------------------------------

@needs_gpu
@pytest.mark.parametrize("batch", [1, 33, 4096])
@pytest.mark.parametrize("x", [1, 2, 1000])
def test_every_variant_matches_pow(x: int, batch: int) -> None:
    m, a = derive_modulus_and_multiplier(0, 2048)
    starts = derive_chain_starts(7, batch, m)
    want = expected(m, a, starts, x)
    k = gpu_own.kernels()
    for tpi in gpu_own.TPIS:
        for block in gpu_own.BLOCKS:
            if not k.fits(tpi, block):
                continue
            got, label = gpu_own.run_chains_gpu(m, a, starts, x, noop, config=(tpi, block))
            bad = [i for i, (g, w) in enumerate(zip(got, want, strict=True)) if g != w]
            assert not bad, f"tpi={tpi} block={block} x={x} batch={batch}: {len(bad)} wrong"


@needs_gpu
@pytest.mark.parametrize("m", [
    (1 << 2048) - 159,                      # top word set in ~half the products, long carries
    (1 << 2047) + 1,                        # smallest 2048-bit odd modulus
    (1 << 2048) - (1 << 1024) - 1,          # all-ones runs inside the modulus
    derive_modulus_and_multiplier(3, 1024)[0],  # m < R/2: results stay below 2m < R
])
def test_edge_moduli_every_variant(m: int) -> None:
    a = m - 2
    starts = [m - 1, 2, 1 << (m.bit_length() - 1), m // 2, 3, m - 2, (m + 1) // 3]
    want = expected(m, a, starts, 37)
    for tpi in gpu_own.TPIS:
        got, _ = gpu_own.run_chains_gpu(m, a, starts, 37, noop, config=(tpi, 64))
        assert got == want, f"tpi={tpi}"


@needs_gpu
def test_autotune_measures_then_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODMULT_CACHE_DIR", str(tmp_path))
    m, a = derive_modulus_and_multiplier(0, 2048)
    starts = derive_chain_starts(1, 300, m)
    d1: dict[str, object] = {}
    got, _ = gpu_own.run_chains_gpu(m, a, starts, 50, noop, details=d1)
    assert got == expected(m, a, starts, 50)
    tune = d1["tune"]
    assert isinstance(tune, dict) and tune["source"] == "measured"
    timed = [r for r in tune["table"] if "modmults_per_s" in r]
    assert {r["tpi"] for r in timed} == set(gpu_own.TPIS)  # every TPI is launchable at some block
    assert tune["tune_s"] < 6
    k = gpu_own.kernels()
    assert d1["arch"] == f"sm_{k.cc}"
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1 and files[0].name.endswith(f"-{k.cc}.json")
    d2: dict[str, object] = {}
    got2, _ = gpu_own.run_chains_gpu(m, a, starts, 50, noop, details=d2)
    assert got2 == got
    tune2 = d2["tune"]
    assert isinstance(tune2, dict) and str(tune2["source"]).startswith("cache")
    assert (tune2["tpi"], tune2["block"]) == (tune["tpi"], tune["block"])


@needs_gpu
def test_progress_is_cumulative_and_complete() -> None:
    m, a = derive_modulus_and_multiplier(0, 2048)
    starts = derive_chain_starts(2, 64, m)
    seen: list[int] = []
    gpu_own.run_chains_gpu(
        m, a, starts, 500, lambda total, force: seen.append(total), config=(4, 128)
    )
    assert seen and seen == sorted(seen) and seen[-1] == 500 * 64


@needs_gpu
def test_entrypoint_gpu_own_and_auto(tmp_path: Path) -> None:
    env = {**os.environ, "LAB_SEED": "4", "MODMULT_CACHE_DIR": str(tmp_path / "cache")}
    for backend in ("gpu-own", "auto"):
        out = tmp_path / backend
        subprocess.run(
            [sys.executable, str(HERE / "modmult.py"), "work=4096", "batch=128",
             f"backend={backend}"],
            check=True, env={**env, "LAB_RUN_DIR": str(out)}, cwd=HERE,
        )
        res = json.loads((out / "result.json").read_text())
        want = "gpu-own" if backend == "gpu-own" or not gpu_cgbn.usable() else "gpu-cgbn"
        assert res["backend"] == want and want in res["device"]
        assert json.loads((out / "verification.json").read_text())["passed"] is True
        m, a = derive_modulus_and_multiplier(0, 2048)
        starts = derive_chain_starts(4, 128, m)
        want = expected(m, a, starts, 32)
        assert res["results_sha256"] == verify.results_digest(want, 2048)
        assert {int(i): int(h, 16) for i, h in res["sample"].items()} == {
            i: want[i] for i in verify.sample_indices(4, res["results_sha256"], 128)}
        assert verify.check(out) is True
        gpu = json.loads((out / "gpu.json").read_text())
        assert gpu["config"]["tpi"] in gpu_own.TPIS and gpu["kernel_modmults_per_s"] > 0
        assert gpu["compiler"].startswith("nvrtc" if want == "gpu-own" else "nvcc")
        rows = [json.loads(s) for s in (out / "metrics.jsonl").read_text().splitlines()]
        mm = [r["value"] for r in rows if r["name"] == "modmults"]
        assert mm == sorted(mm) and mm[-1] == 4096
        assert any(r["name"] == "modmults_per_s" and r["value"] > 0 for r in rows)


@needs_gpu
def test_cross_backend_digest_equal(tmp_path: Path) -> None:
    """cpu, gpu-own (and gpu-cgbn when buildable) commit to the same results_sha256."""
    digests = {}
    backends = ["cpu", "gpu-own", *(["gpu-cgbn"] if gpu_cgbn.usable() else [])]
    for b in backends:
        out = tmp_path / b
        subprocess.run(
            [sys.executable, str(HERE / "modmult.py"), "work=2048", "batch=64", f"backend={b}"],
            check=True, cwd=HERE,
            env={**os.environ, "LAB_SEED": "5", "LAB_RUN_DIR": str(out),
                 "MODMULT_CACHE_DIR": str(tmp_path / "cache")},
        )
        digests[b] = json.loads((out / "result.json").read_text())["results_sha256"]
    assert len(set(digests.values())) == 1, digests
