import derive
import keytable
import numpy as np


def brute(run):
    """Every entry recomputed straight from derive.key (not through run.index)."""
    rows = []
    for i, m in enumerate(run.sizes, 1):
        for j in range(1, m + 1):
            rows.append((derive.low(derive.key(run.key_seed, i, j), run.difficulty), i, j))
    return rows


def test_table_equals_derives_index():
    r = derive.run(0, 3, 8, "20-40", 52)
    t = keytable.build(r)
    rows = brute(r)
    assert len(t.lows) == len(rows) == sum(r.sizes)
    assert t.lows.dtype == np.uint64 and np.all(t.lows[:-1] <= t.lows[1:])
    assert sorted(x[0] for x in rows) == [int(x) for x in t.lows]
    for low, i, j in rows:
        assert (i, j) in t.resolve(low)
    assert {(i, j) for low in set(t.lows.tolist()) for i, j in t.resolve(low)} == {
        (i, j) for _, i, j in rows}
    for low, lst in r.index.items():
        assert t.resolve(low) == lst  # same order as the CPU path reports


def test_resolve_misses_and_duplicates():
    r = derive.run(0, 0, 4, "8", 4)  # D=4: 32 keys over 16 values: many duplicates
    t = keytable.build(r)
    for low in range(16):
        assert t.resolve(low) == r.index.get(low, [])
    assert t.resolve(1 << 40) == []


def test_bitmap_has_every_entry_and_is_sparse():
    r = derive.run(0, 1, 16, "64", 52)
    t = keytable.build(r)
    n = len(t.lows)
    assert t.bitmap.dtype == np.uint32 and len(t.bitmap) * 32 == 1 << t.f_bits
    assert n / (1 << t.f_bits) <= 1 / 32 < 2 * n / (1 << t.f_bits) or t.f_bits == keytable.MIN_F
    for low in t.lows.tolist():
        idx = low & ((1 << t.f_bits) - 1)
        assert (int(t.bitmap[idx >> 5]) >> (idx & 31)) & 1
    assert t.prefilter(int(t.lows[0]))


def test_f_is_capped_by_difficulty():
    r = derive.run(0, 0, 4, "8", 8)
    t = keytable.build(r)
    assert t.f_bits <= 8


def test_false_positive_rate_at_two_pow_22_entries():
    r = derive.run(0, 0, 1024, "4096", 52)
    t = keytable.build(r)
    assert len(t.lows) == 1 << 22
    assert 26 <= t.f_bits <= 28
    fp = t.false_positive_rate(1 << 20)
    assert 0.005 < fp <= 0.05, fp


def test_fence_narrows_the_search_to_the_top_bits_bucket():
    """fence[h] = the first row whose low D bits have top G bits >= h (G = min(FENCE_BITS, D)),
    fence[2^G] = n: the exact search for low looks only at rows fence[h] .. fence[h+1]."""
    for d, groups, size in ((52, 16, "64"), (8, 4, "8"), (20, 8, "40")):
        t = keytable.build(derive.run(0, 2, groups, size, d))
        g = min(keytable.FENCE_BITS, d)
        assert t.fence_shift == d - g and t.fence.dtype == np.uint32
        assert len(t.fence) == (1 << g) + 1 and int(t.fence[-1]) == len(t.lows)
        top = (t.lows >> np.uint64(t.fence_shift)).astype(np.int64)
        assert np.array_equal(t.fence[:-1], np.searchsorted(top, np.arange(1 << g), "left"))
        for low in t.lows.tolist()[:50]:
            h = low >> t.fence_shift
            assert low in t.lows[t.fence[h]:t.fence[h + 1]].tolist()


def _same(a, b):
    assert a.difficulty == b.difficulty and a.f_bits == b.f_bits
    assert a.fence_shift == b.fence_shift
    for name in ("lows", "owners", "bitmap", "fence"):
        x, y = getattr(a, name), getattr(b, name)
        assert x.dtype == y.dtype and np.array_equal(x, y), name


def test_fast_table_matches_dict_index(tmp_path, monkeypatch):
    monkeypatch.setenv("POWCHAIN_TABLE_CACHE", str(tmp_path))
    r = derive.run(0, 3, 8, "16-32", 20)
    _same(keytable.build_fast(0, 3, 8, "16-32", 20), keytable.build(r))


def test_fast_table_matches_dict_index_with_collisions(tmp_path, monkeypatch):
    monkeypatch.setenv("POWCHAIN_TABLE_CACHE", str(tmp_path))
    r = derive.run(0, 5, 8, "16-32", 8)
    assert any(len(v) > 1 for v in r.index.values())
    t = keytable.build_fast(0, 5, 8, "16-32", 8)
    _same(t, keytable.build(r))
    for low, lst in r.index.items():
        assert t.resolve(low) == lst


def test_run_index_is_lazy(monkeypatch):
    calls = []
    real = derive.key
    monkeypatch.setattr(derive, "key", lambda *a: calls.append(a) or real(*a))
    r = derive.Run(0, 1, 1024, "4", 20)
    assert calls == []
    assert len(r.index) > 0 and len(calls) == 4096
    n = len(calls)
    _ = r.index
    assert len(calls) == n  # cached


def test_cache_hit_miss_and_corrupt(tmp_path, monkeypatch):
    monkeypatch.setenv("POWCHAIN_TABLE_CACHE", str(tmp_path))
    a = keytable.build_fast(0, 3, 4, "8", 20)
    files = sorted(tmp_path.iterdir())
    assert len(files) == 1 and not any(".tmp" in f.name for f in files)
    calls = []
    real = derive.key
    monkeypatch.setattr(derive, "key", lambda *x: calls.append(x) or real(*x))
    _same(keytable.build_fast(0, 3, 4, "8", 20), a)
    assert calls == []  # served from the cache
    keytable.build_fast(0, 3, 4, "8", 21)  # changed parameter misses
    keytable.build_fast(0, 3, 4, "8", 20, density_shift=4)
    assert len(list(tmp_path.iterdir())) == 3 and calls
    files[0].write_bytes(b"not an npz")
    calls.clear()
    _same(keytable.build_fast(0, 3, 4, "8", 20), a)
    assert calls  # rebuilt, not trusted
    _same(keytable.build_fast(0, 3, 4, "8", 20), a)
