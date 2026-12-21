import derive

PIN_P = 852173413213
PIN_V0 = 840092256514
PIN_KEY = "0a15fa0b7abf6c915c2b318900adae4fc79189b4"
PIN_SIZES = [3135, 4149, 3883, 3927]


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
