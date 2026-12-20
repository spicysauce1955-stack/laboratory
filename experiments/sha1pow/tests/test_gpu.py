"""backend=gpu, launched for real. Opt-in: these run only with ``SHA1POW_GPU_TESTS=1`` on a box
with a usable CUDA device (a rented GPU: ``SHA1POW_GPU_TESTS=1 uv run --project
experiments/sha1pow pytest experiments/sha1pow/tests/test_gpu.py``), never as a local benchmark;
without the variable the device is not even queried. The pure-Python helpers (tuning cache) are
tested everywhere."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import gpu_sha1
import sha1_midstate
import verify

HERE = Path(__file__).resolve().parent.parent
OPT_IN = os.environ.get("SHA1POW_GPU_TESTS") == "1"
needs_gpu = pytest.mark.skipif(
    not (OPT_IN and gpu_sha1.gpu_available()),
    reason="GPU tests are opt-in: SHA1POW_GPU_TESTS=1 on a box with a usable CUDA device",
)


def noop(total: int, force: bool) -> None:
    pass


def brute(prefix: bytes, lo: int, hi: int, zb: int) -> tuple[list[int], bytes]:
    hits, acc = [], 0
    for n in range(lo, hi):
        d = hashlib.sha1(prefix + n.to_bytes(8, "big")).digest()
        acc ^= int.from_bytes(d, "big")
        if d[-zb:] == bytes(zb):
            hits.append(n)
    return hits, acc.to_bytes(20, "big")


# ---- everywhere -------------------------------------------------------------------------------

def test_cache_path_and_store_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHA1POW_CACHE_DIR", str(tmp_path))
    p = gpu_sha1.cache_path("NVIDIA GeForce RTX 4090", "89")
    assert p == tmp_path / "NVIDIA_GeForce_RTX_4090-89.json"
    assert gpu_sha1.load_entry(p, "k") is None
    gpu_sha1.store_entry(p, "k", {"block": 256, "per_sm": 8}, {"device": "d"})
    gpu_sha1.store_entry(p, "k2", {"block": 64, "per_sm": 2}, {"device": "d"})
    assert gpu_sha1.load_entry(p, "k") == {"block": 256, "per_sm": 8}
    p.write_text("{not json")
    assert gpu_sha1.load_entry(p, "k") is None
    gpu_sha1.store_entry(p, "k", {"block": 128, "per_sm": 4}, {})
    assert gpu_sha1.load_entry(p, "k") == {"block": 128, "per_sm": 4}


def test_backend_gpu_without_device_refused(tmp_path: Path) -> None:
    if OPT_IN and gpu_sha1.gpu_available():
        pytest.skip("checks the no-GPU path")
    env = {**os.environ, "LAB_RUN_DIR": str(tmp_path / "r"), "LAB_SEED": "0"}
    if not OPT_IN:  # never let the child touch a developer's GPU: hide every device
        env["CUDA_VISIBLE_DEVICES"] = ""
    p = subprocess.run([sys.executable, str(HERE / "sha1pow.py"), "work=64", "batch=64",
                        "backend=gpu"], env=env, cwd=HERE, capture_output=True, text=True)
    assert p.returncode != 0 and "CUDA" in p.stderr
    assert not (tmp_path / "r" / "result.json").exists()


# ---- on a GPU ---------------------------------------------------------------------------------

@needs_gpu
@pytest.mark.parametrize("lo", [0, (1 << 32) - 3000, (1 << 64) - 6000])
def test_scan_matches_hashlib_every_config(lo: int) -> None:
    """Every launch config, a range crossing the 2^32 word boundary and the top of the space;
    batch 1000 so launches end mid-grid."""
    prefix = verify.derive_prefix(1)
    pre = sha1_midstate.precompute(prefix)
    want_hits, want_xor = brute(prefix, lo, lo + 6000, 1)
    k = gpu_sha1.kernels(pre)
    for block in gpu_sha1.BLOCKS:
        if not k.fits(block):
            continue
        for per_sm in (1, 2, 8):
            found, hits, xor, _, _ = gpu_sha1.scan_gpu(
                pre, lo, 6000, 1000, 1, noop, config=(block, per_sm))
            assert xor == want_xor, (block, per_sm)
            assert found == len(want_hits) and [n for n, _ in hits] == want_hits
            assert all(verify.sha1_nonce(prefix, n) == d for n, d in hits)


@needs_gpu
def test_sample_kernel_equals_hashlib() -> None:
    prefix = verify.derive_prefix(0)
    k = gpu_sha1.kernels(sha1_midstate.precompute(prefix))
    nonces = [0, 1, (1 << 32) - 1, 1 << 32, (1 << 64) - 1] + list(range(10**9, 10**9 + 59))
    assert k.digests(nonces) == [verify.sha1_nonce(prefix, n) for n in nonces]


@needs_gpu
def test_overflow_counts_all_lists_cap() -> None:
    prefix = verify.derive_prefix(0)
    pre = sha1_midstate.precompute(prefix)
    want_hits, want_xor = brute(prefix, 0, 1 << 19, 1)
    found, hits, xor, _, _ = gpu_sha1.scan_gpu(pre, 0, 1 << 19, 1 << 16, 1, noop)
    assert found == len(want_hits) > verify.HIT_CAP and len(hits) == verify.HIT_CAP
    assert xor == want_xor and {n for n, _ in hits} <= set(want_hits)


@needs_gpu
def test_progress_is_cumulative_and_complete() -> None:
    pre = sha1_midstate.precompute(verify.derive_prefix(0))
    seen: list[int] = []
    gpu_sha1.scan_gpu(pre, 0, 1 << 20, 1 << 17, 4, lambda t, force: seen.append(t),
                      config=(256, 4))
    assert seen and seen == sorted(seen) and seen[-1] == 1 << 20


@needs_gpu
def test_autotune_measures_then_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHA1POW_CACHE_DIR", str(tmp_path))
    pre = sha1_midstate.precompute(verify.derive_prefix(0))
    d1: dict[str, object] = {}
    gpu_sha1.scan_gpu(pre, 0, 1 << 20, 1 << 20, 4, noop, details=d1)
    tune = d1["tune"]
    assert isinstance(tune, dict) and tune["source"] == "measured" and tune["tune_s"] < 8
    d2: dict[str, object] = {}
    gpu_sha1.scan_gpu(pre, 0, 1 << 20, 1 << 20, 4, noop, details=d2)
    tune2 = d2["tune"]
    assert isinstance(tune2, dict) and str(tune2["source"]).startswith("cache")
    assert (tune2["block"], tune2["per_sm"]) == (tune["block"], tune["per_sm"])
    k = gpu_sha1.kernels(pre)
    assert d1["arch"] == f"sm_{k.cc}" and k.kernel_info["scan"]["local_bytes"] == 0


@needs_gpu
def test_entrypoint_gpu_auto_and_cpu_agree(tmp_path: Path) -> None:
    """The same task on gpu, auto and cpu: identical commitment, hits and sample; all verify."""
    results = {}
    for backend in ("gpu", "auto", "cpu"):
        out = tmp_path / backend
        subprocess.run(
            [sys.executable, str(HERE / "sha1pow.py"), "work=262144", "batch=65536",
             "zero_bytes=2", f"backend={backend}"],
            check=True, cwd=HERE,
            env={**os.environ, "LAB_SEED": "7", "LAB_RUN_DIR": str(out),
                 "SHA1POW_CACHE_DIR": str(tmp_path / "cache")},
        )
        res = json.loads((out / "result.json").read_text())
        assert verify.check(out) is True
        assert json.loads((out / "verification.json").read_text())["passed"] is True
        results[backend] = res
    assert results["auto"]["backend"] == "gpu"
    for key in ("digest_xor", "hits", "hits_found", "sample"):
        assert results["gpu"][key] == results["cpu"][key] == results["auto"][key], key
    gpu = json.loads((tmp_path / "gpu" / "gpu.json").read_text())
    assert gpu["kernel_hashes_per_s"] > 0 and gpu["config"]["batch"] == 65536
    assert gpu["compiler"].startswith("nvrtc")
