"""The kernel's algorithm, proved in pure Python: midstate after blocks 0..2, the precomputed
rounds 0..13 of block 3, rounds 14..79 per nonce and the constant padding block equal
``hashlib.sha1`` of the 256-byte number. CPU only."""

from __future__ import annotations

import hashlib
import random

import pytest

import gpu_sha1
import sha1_midstate as ref
import verify

EDGE_NONCES = [0, 1, 0xFF, 0xFFFFFFFF, 1 << 32, (1 << 32) + 1, (1 << 63), (1 << 64) - 2,
               (1 << 64) - 1]


def want(prefix: bytes, nonce: int) -> bytes:
    return hashlib.sha1(prefix + nonce.to_bytes(8, "big")).digest()


@pytest.mark.parametrize("number_seed", [0, 1, 7, 2**63 - 1])
def test_reference_equals_hashlib_random_and_edge_nonces(number_seed: int) -> None:
    prefix = verify.derive_prefix(number_seed)
    pre = ref.precompute(prefix)
    rng = random.Random(f"test:{number_seed}")
    for n in EDGE_NONCES + [rng.getrandbits(64) for _ in range(300)]:
        assert ref.hash_nonce(pre, n) == want(prefix, n), n


def test_reference_on_arbitrary_prefixes() -> None:
    """Not only the derived prefixes: all-zero, all-ones and random 248-byte prefixes."""
    rng = random.Random("prefixes")
    prefixes = [bytes(248), b"\xff" * 248] + [rng.randbytes(248) for _ in range(20)]
    for prefix in prefixes:
        pre = ref.precompute(prefix)
        for n in EDGE_NONCES[:3] + [rng.getrandbits(64) for _ in range(10)]:
            assert ref.hash_nonce(pre, n) == want(prefix, n)


def test_compress_and_padding_equal_hashlib() -> None:
    """Five plain compressions (four data blocks + the PAD_WORDS block) are SHA-1 of 256 bytes."""
    rng = random.Random("compress")
    for _ in range(20):
        msg = rng.randbytes(256)
        h = ref.H_INIT
        for i in range(4):
            h = ref.compress(h, msg[64 * i : 64 * (i + 1)])
        pad = b"".join(w.to_bytes(4, "big") for w in ref.PAD_WORDS)
        assert pad == b"\x80" + bytes(55) + (2048).to_bytes(8, "big")
        h = ref.compress(h, pad)
        assert b"".join(x.to_bytes(4, "big") for x in h) == hashlib.sha1(msg).digest()


def test_state14_is_rounds_0_to_13_from_the_midstate() -> None:
    prefix = verify.derive_prefix(0)
    pre = ref.precompute(prefix)
    mid = ref.H_INIT
    for i in range(3):
        mid = ref.compress(mid, prefix[64 * i : 64 * (i + 1)])
    assert pre.mid == mid
    assert pre.w == tuple(ref.words(prefix[192:248] + bytes(8))[:14])
    w = ref.schedule([*pre.w, 0x12345678, 0x9ABCDEF0])
    assert pre.state14 == ref.rounds(mid, w, 0, 14)  # nonce words are not read before round 14
    full = ref.rounds(mid, w, 0, 80)
    assert ref.add(mid, ref.rounds(pre.state14, w, 14, 80)) == ref.add(mid, full)


def test_nonce_out_of_range_refused() -> None:
    pre = ref.precompute(verify.derive_prefix(0))
    for n in (-1, 1 << 64):
        with pytest.raises(ValueError):
            ref.hash_nonce(pre, n)


def test_derived_number_is_2048_bits_and_differs_per_seed() -> None:
    p0, p1 = verify.derive_prefix(0), verify.derive_prefix(1)
    assert len(p0) == 248 and p0[0] & 0x80 and p0 != p1
    assert int.from_bytes(verify.number_bytes(p0, 0), "big").bit_length() == 2048
    assert verify.number_bytes(p0, 0x0102030405060708)[-8:] == bytes(range(1, 9))


@pytest.mark.parametrize("zb", range(1, 9))
def test_kernel_masks_match_trailing_zero_bytes(zb: int) -> None:
    """The kernel's (word3 & m3, word4 & m4) test is exactly verify.is_hit."""
    m3, m4 = gpu_sha1.masks(zb)
    rng = random.Random(f"masks:{zb}")
    for _ in range(2000):
        d = bytearray(rng.randbytes(20))
        cut = rng.randrange(0, 10)  # zero 0..9 trailing bytes
        d[20 - cut :] = bytes(cut)
        w3, w4 = int.from_bytes(d[12:16], "big"), int.from_bytes(d[16:20], "big")
        assert (((w3 & m3) | (w4 & m4)) == 0) == verify.is_hit(bytes(d), zb)


def test_masks_refuse_out_of_range() -> None:
    for zb in (0, 9):
        with pytest.raises(ValueError):
            gpu_sha1.masks(zb)


def test_build_source_defines_every_constant() -> None:
    pre = ref.precompute(verify.derive_prefix(0))
    src = gpu_sha1.build_source(pre)
    for name in [f"MID{i}" for i in range(5)] + [f"S14{c}" for c in "ABCDE"] + [
            f"W{i:02d}" for i in range(14)]:
        assert f"#define {name} 0x" in src
    assert f"#define MID0 0x{pre.mid[0]:08X}u" in src
