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


def _entries(root):
    return sorted(p for p in root.iterdir() if p.is_dir())


def test_cache_hit_miss(tmp_path, monkeypatch):
    monkeypatch.setenv("POWCHAIN_TABLE_CACHE", str(tmp_path))
    a = keytable.build_fast(0, 3, 8, "64", 20)
    assert len(_entries(tmp_path)) == 1 and not list(tmp_path.glob("*.tmp"))
    calls = []
    real = derive.key
    monkeypatch.setattr(derive, "key", lambda *x: calls.append(x) or real(*x))
    b = keytable.build_fast(0, 3, 8, "64", 20)
    _same(a, b)
    assert isinstance(b.lows, np.memmap)  # loaded, not rebuilt
    assert len(calls) <= keytable.SPOT_CHECKS
    calls.clear()
    keytable.build_fast(0, 3, 8, "64", 21)  # changed parameter misses
    keytable.build_fast(0, 3, 8, "64", 20, density_shift=4)
    assert len(_entries(tmp_path)) == 3 and len(calls) >= 1024


def _corrupt_then_rebuilt(tmp_path, monkeypatch, damage):
    monkeypatch.setenv("POWCHAIN_TABLE_CACHE", str(tmp_path))
    a = keytable.build_fast(0, 3, 8, "64", 20)
    (entry,) = _entries(tmp_path)
    damage(entry)
    calls = []
    real = derive.key
    monkeypatch.setattr(derive, "key", lambda *x: calls.append(x) or real(*x))
    _same(keytable.build_fast(0, 3, 8, "64", 20), a)
    assert len(calls) >= 512  # rebuilt, not trusted
    calls.clear()
    _same(keytable.build_fast(0, 3, 8, "64", 20), a)
    assert len(calls) <= keytable.SPOT_CHECKS  # and overwritten with a good one


def test_cache_garbage_file_is_rebuilt(tmp_path, monkeypatch):
    _corrupt_then_rebuilt(tmp_path, monkeypatch, lambda e: (e / "lows.npy").write_bytes(b"junk"))


def test_cache_wrong_content_is_rebuilt(tmp_path, monkeypatch):
    def damage(e):  # same shape and dtype, but not this table's rows
        lows = np.load(e / "lows.npy")
        np.save(e / "lows.npy", np.sort(lows[::-1] ^ np.uint64(0xABCDE)) & np.uint64((1 << 20) - 1))

    _corrupt_then_rebuilt(tmp_path, monkeypatch, damage)


def test_cache_unsorted_and_wrong_owner_rebuilt(tmp_path, monkeypatch):
    def damage(e):
        o = np.load(e / "owners.npy")
        o[:] = o[::-1].copy()
        np.save(e / "owners.npy", o)

    _corrupt_then_rebuilt(tmp_path, monkeypatch, damage)


def test_cache_renamed_to_other_params_is_rebuilt(tmp_path, monkeypatch):
    monkeypatch.setenv("POWCHAIN_TABLE_CACHE", str(tmp_path))
    keytable.build_fast(0, 3, 8, "64", 20)
    (entry,) = _entries(tmp_path)
    other = keytable._entry_name(3, 8, "64", 21, 5)
    entry.rename(tmp_path / other)  # right files, wrong parameters
    _same(keytable.build_fast(0, 3, 8, "64", 21), keytable.build(derive.run(0, 3, 8, "64", 21)))


def test_stale_tmp_is_reaped(tmp_path, monkeypatch):
    import os
    import time

    monkeypatch.setenv("POWCHAIN_TABLE_CACHE", str(tmp_path))
    old, fresh = tmp_path / "x.1.tmp", tmp_path / "y.2.tmp"
    for p in (old, fresh):
        p.mkdir()
    t = time.time() - 7200
    os.utime(old, (t, t))
    keytable.build_fast(0, 3, 8, "64", 20)
    assert not old.exists() and fresh.exists()


def test_default_cache_dir_is_private(tmp_path, monkeypatch):
    import os
    import stat

    monkeypatch.delenv("POWCHAIN_TABLE_CACHE", raising=False)
    monkeypatch.setattr(keytable.tempfile, "gettempdir", lambda: str(tmp_path))
    keytable.build_fast(0, 3, 8, "64", 20)
    (d,) = [p for p in tmp_path.iterdir()]
    assert d.name == f"powchain-{os.getuid()}" and stat.S_IMODE(d.stat().st_mode) == 0o700
    assert len(_entries(d)) == 1


def test_cache_flipped_bitmap_or_fence_is_rebuilt(tmp_path, monkeypatch):
    def flip(name):
        def damage(e):
            a = np.load(e / f"{name}.npy")
            a[len(a) // 2] ^= 1 if name == "bitmap" else 0  # set below for fence
            if name == "fence":
                a[len(a) // 2] += 1
            np.save(e / f"{name}.npy", a)
        return damage

    for name in ("bitmap", "fence"):
        root = tmp_path / name
        root.mkdir()
        _corrupt_then_rebuilt(root, monkeypatch, flip(name))


def test_unwritable_cache_falls_back_to_build(tmp_path, monkeypatch):
    monkeypatch.setenv("POWCHAIN_TABLE_CACHE", str(tmp_path))

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(keytable.np, "save", boom)
    _same(keytable.build_fast(0, 3, 8, "64", 20), keytable.build(derive.run(0, 3, 8, "64", 20)))
    assert not list(tmp_path.iterdir())
