"""backend=gpu-cgbn (NVIDIA's CGBN, built with nvcc). The GPU tests are skipped without a usable
CUDA device *and* an nvcc for it (found or fetched by ``gpu_cgbn.build``): they run on a rented
GPU, never as a local benchmark. Compile-only tests run wherever an nvcc is found without
fetching (``MODMULT_NVCC=/path/to/nvcc`` points at one); the pure helpers run everywhere."""

from __future__ import annotations

import http.client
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
from gpu_cgbn import build

HERE = Path(__file__).resolve().parent.parent
HAVE_GPU = gpu_own.gpu_available()
HAVE_CGBN = HAVE_GPU and gpu_cgbn.usable()
needs_cgbn = pytest.mark.skipif(not HAVE_CGBN, reason="no CUDA device with nvcc for it")


def noop(total: int, force: bool) -> None:
    pass


def expected(m: int, a: int, starts: list[int], x: int) -> list[int]:
    ax = pow(a, x, m)
    return [s * ax % m for s in starts]


def local_nvcc(cc: str) -> build.Nvcc | None:
    try:
        return build.find_nvcc(cc, fetch=False)
    except build.BuildError:
        return None


# ---- everywhere -------------------------------------------------------------------------------

def test_instance_major_round_trip() -> None:
    vals = [0, 1, (1 << 2048) - 1, 0xFFFFFFFF << 1000, 12345678901234567890]
    arr = gpu_cgbn.instance_major(vals)
    assert arr.shape == (len(vals), 64) and arr.flags["C_CONTIGUOUS"]
    assert int(arr[1, 0]) == 1 and int(arr[2, 63]) == 0xFFFFFFFF
    assert gpu_cgbn.from_instance_major(arr) == vals


def test_cgbn_tune_cache_is_its_own_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODMULT_CACHE_DIR", str(tmp_path))
    own = autotune.cache_path("NVIDIA GeForce RTX 4090", "89")
    cgbn = autotune.cache_path("NVIDIA GeForce RTX 4090", "89", gpu_cgbn.Kernels.cache_tag)
    assert own.name == "NVIDIA_GeForce_RTX_4090-89.json"
    assert cgbn.name == "NVIDIA_GeForce_RTX_4090-89-cgbn.json"
    assert gpu_own.Kernels.cache_tag == "" and gpu_cgbn.TPIS == (4, 8, 16, 32)


def test_vendored_cgbn_is_complete_for_the_cuda_path() -> None:
    names = {p.relative_to(build.CGBN_DIR).as_posix() for p in build.CGBN_DIR.rglob("*")}
    for need in ("cgbn.h", "cgbn.cu", "cgbn_cuda.h", "impl_cuda.cu", "core/core.cu",
                 "core/core_mont_wmad.cu", "arith/arith.h", "LICENSE"):
        assert need in names


def test_ptxas_resources_parse() -> None:
    log = (
        "ptxas info    : Compiling entry function 'cgbn_chain_8' for 'sm_89'\n"
        "ptxas info    : Function properties for cgbn_chain_8\n"
        "    0 bytes stack frame, 0 bytes spill stores, 0 bytes spill loads\n"
        "ptxas info    : Used 72 registers, used 0 barriers, 380 bytes cmem[0]\n"
    )
    assert build.ptxas_resources(log) == {
        "cgbn_chain_8": {"spill_store_bytes": 0, "spill_load_bytes": 0, "regs": 72}
    }


def test_find_nvcc_picks_one_that_targets_the_arch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = tmp_path / "bin" / "nvcc"
    fake.parent.mkdir()
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "Cuda compilation tools, release 12.4, V12.4.131";'
        ' else echo "compute_75 compute_86 compute_89"; fi\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("MODMULT_NVCC", str(fake))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("CUDA_HOME", raising=False)
    monkeypatch.delenv("CUDA_PATH", raising=False)
    monkeypatch.setenv("MODMULT_NVCC_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(build, "SYSTEM_NVCC", tmp_path / "none" / "nvcc")
    got = build.find_nvcc("86", fetch=False)
    assert (got.path, got.version, got.origin) == (fake, "12.4.131", "MODMULT_NVCC")
    with pytest.raises(build.BuildError, match="sm_120"):  # 12.4 cannot target Blackwell
        build.find_nvcc("120", fetch=False)


@pytest.mark.parametrize(
    ("gpu", "cgbn", "bits", "want"),
    [
        (True, True, 2048, "gpu-cgbn"),  # the race winner on every card raced
        (True, False, 2048, "gpu-own"),  # no nvcc / no g++: the nvrtc kernel still runs
        (False, False, 2048, "cpu"),
        (True, True, 2049, "cpu"),  # past the 2048-bit limbs
    ],
)
def test_auto_prefers_cgbn_and_falls_back(
    gpu: bool, cgbn: bool, bits: int, want: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import modmult

    monkeypatch.setattr(gpu_own, "gpu_available", lambda: gpu)
    monkeypatch.setattr(gpu_cgbn, "usable", lambda: cgbn)
    assert modmult.resolve_backend("auto", bits) == want
    assert modmult.resolve_backend("gpu-own", bits) == "gpu-own"  # explicit is never rewritten


class CUDADriverError(RuntimeError):
    """Stands in for cupy_backends' CUDADriverError (a driver refusing the cubin at load)."""


@pytest.mark.parametrize(
    "exc",
    [
        subprocess.TimeoutExpired(["nvcc", "-cubin"], 900),
        http.client.IncompleteRead(b"partial", 81_000_000),
        CUDADriverError("CUDA_ERROR_INVALID_SOURCE: device kernel image is invalid"),
        build.BuildError("nvcc needs a host compiler (g++/gcc) on PATH, even for -cubin"),
        OSError(28, "No space left on device"),
        ValueError(""),
    ],
    ids=lambda e: type(e).__name__,
)
def test_auto_falls_back_to_gpu_own_on_any_cgbn_failure(
    exc: Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import modmult

    def broken() -> None:
        raise exc

    monkeypatch.setattr(gpu_own, "gpu_available", lambda: True)
    monkeypatch.setattr(gpu_cgbn, "kernels", broken)
    assert gpu_cgbn.usable() is False
    assert modmult.resolve_backend("auto", 2048) == "gpu-own"
    err = capsys.readouterr().err
    assert f"gpu-cgbn not usable ({type(exc).__name__}" in err
    assert "using gpu-own" in err


def test_failed_nvcc_fetch_is_remembered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODMULT_NVCC_HOME", str(tmp_path))
    opened: list[object] = []

    def truncated(*args: object, **kwargs: object) -> object:
        opened.append(args)
        raise http.client.IncompleteRead(b"x" * 10, 81_000_000)

    monkeypatch.setattr(build.urllib.request, "urlopen", truncated)
    for _ in range(3):  # three tasks on one box: one download attempt
        with pytest.raises(build.BuildError):
            build.fetch_nvcc()
    assert len(opened) == 1
    marker = build.fetch_failed_marker()
    rec = json.loads(marker.read_text())
    assert "IncompleteRead" in rec["reason"]
    with pytest.raises(build.BuildError, match="not retrying"):
        build.fetch_nvcc()
    assert len(opened) == 1
    rec["t"] -= build.FETCH_RETRY_AFTER_S + 1  # past the window, the next task tries again
    marker.write_text(json.dumps(rec))
    with pytest.raises(build.BuildError):
        build.fetch_nvcc()
    assert len(opened) == 2
    marker.write_text("not json")  # a broken marker never blocks a fetch
    with pytest.raises(build.BuildError):
        build.fetch_nvcc()
    assert len(opened) == 3


def test_source_key_depends_on_nvcc_version() -> None:
    a = build.source_key(build.Nvcc(Path("/x/nvcc"), "12.8.93", "PATH"))
    b = build.source_key(build.Nvcc(Path("/y/nvcc"), "12.8.93", "fetched"))
    c = build.source_key(build.Nvcc(Path("/x/nvcc"), "12.9.86", "PATH"))
    assert a == b != c


@pytest.mark.parametrize("arch", ["75", "86", "89", "120"])
def test_cgbn_compiles_without_spills_for(arch: str, tmp_path: Path) -> None:
    """nvcc needs no GPU: build the cubin for each raced architecture. Upstream CGBN compiles on
    CUDA 12.x unmodified; this pins it (and that no chain variant spills)."""
    if local_nvcc(arch) is None:
        pytest.skip(f"no local nvcc for sm_{arch} (set MODMULT_NVCC)")
    built = build.build(arch, fetch=False, out_dir=tmp_path)
    assert built.cubin.stat().st_size > 50_000
    res = build.ptxas_resources(built.ptxas_log)
    for tpi in gpu_cgbn.TPIS:
        info = res[f"cgbn_chain_{tpi}"]
        assert info["spill_store_bytes"] == 0 and info["regs"] > 0
    assert {"cgbn_to_mont_32", "cgbn_from_mont_4"} <= set(res)
    again = build.build(arch, fetch=False, out_dir=tmp_path)
    assert again.cubin == built.cubin and again.compile_s == 0.0  # cached


@pytest.mark.skipif(HAVE_GPU, reason="checks the no-GPU path")
def test_without_gpu_gpu_cgbn_refuses(tmp_path: Path) -> None:
    env = {**os.environ, "LAB_RUN_DIR": str(tmp_path / "r"), "LAB_SEED": "0"}
    proc = subprocess.run(
        [sys.executable, str(HERE / "modmult.py"), "work=16", "batch=8", "backend=gpu-cgbn"],
        env=env, cwd=HERE, capture_output=True, text=True,
    )
    assert proc.returncode != 0 and "CUDA" in proc.stderr


# ---- on a GPU ---------------------------------------------------------------------------------

@needs_cgbn
@pytest.mark.parametrize("batch", [1, 33, 4096])
@pytest.mark.parametrize("x", [1, 2, 1000])
def test_every_variant_matches_pow(x: int, batch: int) -> None:
    m, a = derive_modulus_and_multiplier(0, 2048)
    starts = derive_chain_starts(7, batch, m)
    want = expected(m, a, starts, x)
    k = gpu_cgbn.kernels()
    for tpi in gpu_cgbn.TPIS:
        for block in gpu_cgbn.BLOCKS:
            if not k.fits(tpi, block):
                continue
            got, label = gpu_cgbn.run_chains_cgbn(m, a, starts, x, noop, config=(tpi, block))
            bad = [i for i, (g, w) in enumerate(zip(got, want, strict=True)) if g != w]
            assert not bad, f"tpi={tpi} block={block} x={x} batch={batch}: {len(bad)} wrong"
            assert "gpu-cgbn" in label


@needs_cgbn
@pytest.mark.parametrize("m", [
    (1 << 2048) - 159,                      # top word set, long carries
    (1 << 2047) + 1,                        # smallest 2048-bit odd modulus
    (1 << 2048) - (1 << 1024) - 1,          # all-ones runs inside the modulus
    derive_modulus_and_multiplier(3, 1024)[0],  # m < R/2 (CGBN's bn2mont shifts by clz)
])
def test_edge_moduli_every_tpi(m: int) -> None:
    a = m - 2
    starts = [m - 1, 2, 1 << (m.bit_length() - 1), m // 2, 3, m - 2, (m + 1) // 3]
    want = expected(m, a, starts, 37)
    for tpi in gpu_cgbn.TPIS:
        got, _ = gpu_cgbn.run_chains_cgbn(m, a, starts, 37, noop, config=(tpi, 64))
        assert got == want, f"tpi={tpi}"


@needs_cgbn
def test_x_zero_is_identity() -> None:
    m, a = derive_modulus_and_multiplier(0, 2048)
    starts = derive_chain_starts(5, 40, m)
    got, _ = gpu_cgbn.run_chains_cgbn(m, a, starts, 0, noop, config=(8, 128))
    assert got == starts  # into and out of Montgomery form only


@needs_cgbn
def test_autotune_measures_then_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODMULT_CACHE_DIR", str(tmp_path))
    m, a = derive_modulus_and_multiplier(0, 2048)
    starts = derive_chain_starts(1, 300, m)
    d1: dict[str, object] = {}
    got, _ = gpu_cgbn.run_chains_cgbn(m, a, starts, 50, noop, details=d1)
    assert got == expected(m, a, starts, 50)
    tune = d1["tune"]
    assert isinstance(tune, dict) and tune["source"] == "measured"
    timed = [r for r in tune["table"] if "modmults_per_s" in r]
    assert {r["tpi"] for r in timed} == set(gpu_cgbn.TPIS)
    k = gpu_cgbn.kernels()
    assert d1["arch"] == f"sm_{k.cc}" and str(d1["compiler"]).startswith("nvcc ")
    files = [p.name for p in tmp_path.glob("*.json")]
    assert files == [autotune.cache_path(k.device_name, k.cc, "cgbn").name]
    d2: dict[str, object] = {}
    got2, _ = gpu_cgbn.run_chains_cgbn(m, a, starts, 50, noop, details=d2)
    assert got2 == got
    tune2 = d2["tune"]
    assert isinstance(tune2, dict) and str(tune2["source"]).startswith("cache")
    assert (tune2["tpi"], tune2["block"]) == (tune["tpi"], tune["block"])


@needs_cgbn
def test_progress_is_cumulative_and_complete() -> None:
    m, a = derive_modulus_and_multiplier(0, 2048)
    starts = derive_chain_starts(2, 64, m)
    seen: list[int] = []
    gpu_cgbn.run_chains_cgbn(
        m, a, starts, 500, lambda total, force: seen.append(total), config=(4, 128)
    )
    assert seen and seen == sorted(seen) and seen[-1] == 500 * 64


@needs_cgbn
def test_same_results_as_gpu_own() -> None:
    m, a = derive_modulus_and_multiplier(2, 2048)
    starts = derive_chain_starts(9, 2048, m)
    own, _ = gpu_own.run_chains_gpu(m, a, starts, 300, noop, config=(8, 128))
    cgbn, _ = gpu_cgbn.run_chains_cgbn(m, a, starts, 300, noop, config=(16, 128))
    assert own == cgbn == expected(m, a, starts, 300)


@needs_cgbn
def test_entrypoint_gpu_cgbn(tmp_path: Path) -> None:
    env = {**os.environ, "LAB_SEED": "4", "MODMULT_CACHE_DIR": str(tmp_path / "cache")}
    out = tmp_path / "run"
    subprocess.run(
        [sys.executable, str(HERE / "modmult.py"), "work=4096", "batch=128", "backend=gpu-cgbn"],
        check=True, env={**env, "LAB_RUN_DIR": str(out)}, cwd=HERE,
    )
    res = json.loads((out / "result.json").read_text())
    assert res["backend"] == "gpu-cgbn" and "gpu-cgbn" in res["device"]
    assert json.loads((out / "verification.json").read_text())["passed"] is True
    m, a = derive_modulus_and_multiplier(0, 2048)
    starts = derive_chain_starts(4, 128, m)
    want = expected(m, a, starts, 32)
    assert res["results_sha256"] == verify.results_digest(want, 2048)
    assert {int(i): int(h, 16) for i, h in res["sample"].items()} == {
        i: want[i] for i in verify.sample_indices(4, res["results_sha256"], 128)}
    assert verify.check(out) is True
    gpu = json.loads((out / "gpu.json").read_text())
    assert gpu["config"]["tpi"] in gpu_cgbn.TPIS and gpu["kernel_modmults_per_s"] > 0
    assert gpu["cgbn_commit"] == build.CGBN_COMMIT
    rows = [json.loads(s) for s in (out / "metrics.jsonl").read_text().splitlines()]
    mm = [r["value"] for r in rows if r["name"] == "modmults"]
    assert mm == sorted(mm) and mm[-1] == 4096
    assert any(r["name"] == "modmults_per_s" and r["value"] > 0 for r in rows)
