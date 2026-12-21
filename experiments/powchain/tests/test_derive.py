import derive
import pytest

PIN_P = 852173413213
PIN_V0 = 840092256514
PIN_KEY = "0a15fa0b7abf6c915c2b318900adae4fc79189b4"
PIN_SIZES = [3135, 4149, 3883, 3927]
PIN_V5 = 271855396973


def test_prime_is_prime_and_2048_bits():
    p = derive.derive_prime(0)
    assert p.bit_length() == 2048 and p % 2 == 1
    assert derive.is_probable_prime(p)
    assert derive.derive_prime(0) == p
    assert derive.derive_prime(1) != p


def test_miller_rabin_agrees_on_small_numbers():
    primes = {n for n in range(2, 5000) if all(n % d for d in range(2, int(n**0.5) + 1))}
    assert {n for n in range(5000) if derive.is_probable_prime(n)} == primes
    assert not derive.is_probable_prime(561)  # Carmichael


def test_known_answers():  # self-pinned regression values (computed once with this code)
    p = derive.derive_prime(0)
    assert p % 10**12 == PIN_P
    assert derive.derive_v0(0, p) % 10**12 == PIN_V0
    assert f"{derive.key(0, 1, 1):040x}" == PIN_KEY
    assert derive.group_sizes(0, 4, "3072-5120") == PIN_SIZES


def test_group_sizes_spec_forms():
    assert derive.group_sizes(0, 3, "7") == [7, 7, 7]
    sizes = derive.group_sizes(5, 50, "10-20")
    assert all(10 <= s <= 20 for s in sizes) and len(set(sizes)) > 1
    assert sizes == derive.group_sizes(5, 50, "10-20")


def test_v0_range_and_helpers():
    p = derive.derive_prime(0)
    assert 2 <= derive.derive_v0(3, p) <= p - 2
    assert len(derive.to_bytes256(5)) == 256
    assert derive.low(0b101101, 3) == 0b101
    assert derive.digest(1) == int.from_bytes(
        __import__("hashlib").sha1(b"\0" * 255 + b"\1").digest()
    )


def test_chain_start_partitions_the_range():
    work, chains = 64, 4
    starts = [derive.chain_start(2, work, chains, c) for c in range(chains)]
    assert starts == [129, 145, 161, 177]
    assert starts[-1] + work // chains == 1 + 3 * work


def test_run_index_covers_every_key():
    r = derive.run(0, 0, 3, "4", 8)
    assert sum(len(v) for v in r.index.values()) == 12
    assert r.index[derive.low(derive.key(0, 2, 3), 8)].count((2, 3)) == 1
    assert derive.run(0, 0, 3, "4", 8) is r


# ---- rotate mode: the v list and the epoch ----------------------------------------------------

import hashlib  # noqa: E402


def test_v_list_is_deterministic_and_starts_at_v0():
    p = derive.derive_prime(0)
    vs = derive.v_list(0, p, 16)
    assert len(vs) == 16 and vs[0] == derive.derive_v0(0, p)
    assert vs == derive.v_list(0, p, 16) and derive.v_list(0, p, 4) == vs[:4]
    assert derive.v_list(0, p, 1) == [vs[0]]
    assert len(set(vs)) == 16 and all(2 <= v <= p - 2 for v in vs)
    assert vs != derive.v_list(1, p, 16) and vs[1:] != derive.v_list(1, p, 16)[1:]
    raw = hashlib.shake_256(b"powchain-v:0:3").digest(256)  # the spec's formula, written out
    assert vs[3] == 2 + int.from_bytes(raw) % (p - 3) == derive.derive_v(0, 3, p)
    assert derive.derive_v(0, 0, p) == derive.derive_v0(0, p)
    assert vs[5] % 10**12 == PIN_V5  # self-pinned regression value


def test_v_list_bounds():
    p = derive.derive_prime(0)
    for bad in (0, -1, derive.MAX_V_COUNT + 1):
        with pytest.raises(ValueError):
            derive.v_list(0, p, bad)
    assert len(derive.v_list(0, p, derive.MAX_V_COUNT)) == derive.MAX_V_COUNT


def test_epoch_of():
    assert derive.epoch_of(0.0, 30) == 0 and derive.epoch_of(29.999, 30) == 0
    assert derive.epoch_of(30.0, 30) == 1 and derive.epoch_of(1766318400.5, 30) == 58877280
    assert derive.epoch_of(1766318400.5, 1) == 1766318400
