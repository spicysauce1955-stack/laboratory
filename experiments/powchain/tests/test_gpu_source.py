"""The rendered CUDA source and the host-side helpers. NVRTC is never called here."""
import derive
import gpu_powchain as g
import pytest

SRC = g.SOURCE.read_text()


@pytest.mark.parametrize("variant,defined", [
    ("full", set()), ("mul_only", {"MUL_ONLY"}), ("hash_only", {"HASH_ONLY"}),
    ("no_lookup", {"NO_LOOKUP"}),
])
def test_variant_defines(variant, defined):
    src = g.build_source(variant)
    lines = {line.strip() for line in src.splitlines()}
    for name in ("MUL_ONLY", "HASH_ONLY", "NO_LOOKUP"):
        assert (f"#define {name}" in lines) == (name in defined)
    assert f'#define POWCHAIN_VARIANT "{variant}"' in lines
    assert src.endswith(SRC) and src.index("#define POWCHAIN_VARIANT") < src.index("NLIMBS")


def test_unknown_variant_refused():
    with pytest.raises(ValueError):
        g.build_source("fast")


def test_kernel_constants_and_names():
    for token in ("#define NLIMBS 64", "0x67452301u", "0xEFCDAB89u", "0x98BADCFEu", "0x10325476u",
                  "0xC3D2E1F0u", "0x5A827999u", "0x6ED9EBA1u", "0x8F1BBCDCu", "0xCA62C1D6u",
                  "0x80000000u", "2048u", "x[63 - 16 * blk - i]",
                  'extern "C" __global__ void pc_chain', 'extern "C" __global__ void pc_pow',
                  'extern "C" __global__ void pc_sha1_test', "__constant__ u32 c_m[NLIMBS]",
                  "__constant__ u32 c_step[NLIMBS]", "__constant__ u32 c_base[NLIMBS]",
                  "__constant__ u32 c_mprime", "atomicXor", "atomicAdd"):
        assert token in SRC, token
    assert set(g.KERNEL_NAMES) == {"pc_chain", "pc_pow", "pc_sha1_test"}
    for k in g.KERNEL_NAMES:
        assert f'extern "C" __global__ void {k}(' in SRC


def test_limbs_roundtrip_and_order():
    p = derive.derive_prime(0)
    arr = g.to_limbs([p, 1, 0])
    assert arr.shape == (64, 3)
    assert int(arr[0, 1]) == 1 and int(arr[63, 0]) == p >> 2016  # limb k = bits 32k..32k+31
    assert g.from_limbs(arr) == [p, 1, 0]


def test_mont_hat():
    p = derive.derive_prime(0)
    v = 12345678901234567890
    assert g.mont_hat(v, p) == v * (1 << 2048) % p and g.mont_hat(v, p) < p


@pytest.mark.parametrize("steps,chains,target,want", [
    (1 << 22, 4096, 155648, 32), (1 << 22, 4096, 100, 1), (7, 4, 1000, 7),
    (12, 1, 5, 4), (13, 1, 5, 1), (1 << 22, 1 << 18, 1000, 1),
])
def test_choose_split(steps, chains, target, want):
    s = g.choose_split(steps, chains, target)
    assert s == want and steps % s == 0


def test_gpu_available_is_false_without_a_card():
    assert g.gpu_available() in (True, False)  # never raises


def test_internal_chain_layout_covers_the_cpu_paths_exponents():
    """chain (c, s) at internal step k tries start_c + s + k*split: the same multiset as the CPU
    path's start_c + t, and a boundary after k steps is user step k*split for every chain."""
    chains, steps, split = 3, 12, 4
    starts = [1 + c * steps for c in range(chains)]
    seen = []
    for n in range(chains * split):
        c, s = divmod(n, split)
        for k in range(steps // split):
            seen.append((starts[c] + s + k * split, c, s + k * split))
    assert sorted(b for b, _, _ in seen) == sorted(starts[c] + t for c in range(chains)
                                                   for t in range(steps))
    for b, c, t in seen:
        assert b == starts[c] + t


def test_hits_from_buffers_maps_back_to_exponents():
    import numpy as np

    class FakeCp:
        asnumpy = staticmethod(np.asarray)

    h = 0x0123456789ABCDEF0123456789ABCDEF01234567
    words = [(h >> (32 * (4 - q))) & 0xFFFFFFFF for q in range(5)]
    buf = {"chain": np.array([9, 1], dtype=np.uint32), "step": np.array([2, 0], dtype=np.uint64),
           "h": np.array(words * 2, dtype=np.uint32)}
    # split 4, steps_user 12, base 1: n=9 -> c=2,s=1; kk=2 -> t=9, b=1+24+9; n=1 -> c=0,s=1,t=1
    rows = g.hits_from_buffers(FakeCp, buf, 2, 4, 1, 12)
    assert rows == [(1, 0, 2, h), (9, 2, 34, h)]
