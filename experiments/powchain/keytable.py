"""The key table in the shape the GPU kernel reads it (numpy, host side only).

``build(run)`` turns ``derive.Run.index`` (low-D-bits value -> [(i, j), ...] in key order, the
CPU path's own lookup) into

* ``lows``    every entry's low D bits, one per key, sorted ascending (uint64);
* ``owners``  row r -> (i, j) of ``lows[r]``, shape (n, 2) uint32; equal ``lows`` rows keep the
              CPU path's order (i, then j ascending), so ``resolve`` reports what scan_cpu does;
* ``bitmap``  a pre-filter: bit ``low & (2^F - 1)`` is set for every entry, as uint32 words
              (bit b of word w is index 32*w + b). F is the smallest value for which at most
              1/32 of the bits are set at this table size (``density_shift`` = 5), capped by D and
              ``MAX_F``. 2^22 entries -> F = 27, a 16 MB bitmap.

* ``fence``   2^G + 1 row indices (G = min(FENCE_BITS, D)): fence[h] is the first row whose low
              D bits have top G bits >= h, so the rows with top bits h are fence[h] .. fence[h+1]
              (``fence_shift`` = D - G). 2^22 entries: ~64 rows per bucket, a 256 KB table.

The kernel tests a digest's low F bits against the bitmap (one cached read), then binary-searches
``lows`` for the exact low D bits (with ``lookup=*fence*`` only within its fence bucket: ~7 steps
in one 512-byte stretch instead of 22 across the table); the host turns each (chain, step, h) it
reports into every (i, j) with ``resolve``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import derive
import numpy as np

MIN_F = 10
MAX_F = 32  # 2^32 bits = 512 MB: far beyond any table this benchmark uses
FENCE_BITS = 16
CACHE_FORMAT = 2  # bump when the table layout or its derivation changes
CHUNK = 1 << 22  # rows per step when building the bitmap (keeps its temporaries ~100 MB)
SPOT_CHECKS = 64
TMP_MAX_AGE_S = 3600


@dataclass(frozen=True)
class KeyTable:
    difficulty: int
    f_bits: int
    lows: np.ndarray = field(repr=False)
    owners: np.ndarray = field(repr=False)
    bitmap: np.ndarray = field(repr=False)
    fence: np.ndarray = field(repr=False)
    fence_shift: int = 0

    def prefilter(self, low: int) -> bool:
        idx = low & ((1 << self.f_bits) - 1)
        return bool((int(self.bitmap[idx >> 5]) >> (idx & 31)) & 1)

    def resolve(self, low: int) -> list[tuple[int, int]]:
        """Every (i, j) whose low D bits equal ``low`` (the CPU path's order), else []."""
        if not 0 <= low < 1 << 64:
            return []
        key = np.uint64(low)
        a = int(np.searchsorted(self.lows, key, side="left"))
        b = int(np.searchsorted(self.lows, key, side="right"))
        return [(int(i), int(j)) for i, j in self.owners[a:b]]

    def false_positive_rate(self, sample: int, seed: int = 0) -> float:
        """Fraction of ``sample`` random D-bit values that pass the bitmap but are no entry."""
        rng = np.random.default_rng(seed)
        draws = rng.integers(0, 1 << 63, size=sample, dtype=np.uint64) << np.uint64(1)
        draws |= rng.integers(0, 2, size=sample, dtype=np.uint64)
        if self.difficulty < 64:
            draws &= np.uint64((1 << self.difficulty) - 1)
        idx = draws & np.uint64((1 << self.f_bits) - 1)
        passed = ((self.bitmap[(idx >> np.uint64(5)).astype(np.int64)]
                   >> (idx & np.uint64(31)).astype(np.uint32)) & np.uint32(1)).astype(bool)
        cand = draws[passed]
        pos = np.searchsorted(self.lows, cand, side="left")
        pos[pos == len(self.lows)] = len(self.lows) - 1
        exact = self.lows[pos] == cand
        return float(np.count_nonzero(~exact)) / sample


def choose_f(entries: int, difficulty: int, density_shift: int = 5) -> int:
    """Smallest F with entries / 2^F <= 2^-density_shift, within [MIN_F, min(D, MAX_F)]."""
    f = max(MIN_F, math.ceil(math.log2(max(entries, 1))) + density_shift)
    return max(1, min(f, difficulty, MAX_F))


def _bitmap(lows: np.ndarray, f: int) -> np.ndarray:
    """Bit ``low & (2^f - 1)`` set for every row, built ``CHUNK`` rows at a time."""
    words = np.zeros(1 << max(f - 5, 0), dtype=np.uint32)
    mask = np.uint64((1 << f) - 1)
    for s in range(0, len(lows), CHUNK):
        idx = (lows[s : s + CHUNK] & mask).astype(np.uint32)  # f <= 32
        w = idx >> np.uint32(5)
        bit = np.left_shift(np.uint32(1), idx & np.uint32(31))
        order = np.argsort(w, kind="stable")
        w, bit = w[order], bit[order]
        starts = np.flatnonzero(np.r_[True, w[1:] != w[:-1]])
        words[w[starts]] |= np.bitwise_or.reduceat(bit, starts)  # w[starts] are distinct
    return words


def _fence(lows: np.ndarray, d: int) -> np.ndarray:
    """fence[h] = first row whose low D bits have top G bits >= h (no per-row temporary)."""
    g = min(FENCE_BITS, d)
    thresholds = np.arange(1 << g, dtype=np.uint64) << np.uint64(d - g)
    fence = np.empty((1 << g) + 1, dtype=np.uint32)
    fence[:-1] = np.searchsorted(lows, thresholds, side="left")
    fence[-1] = len(lows)
    return fence


def _finish(lows: np.ndarray, owners: np.ndarray, d: int, density_shift: int) -> KeyTable:
    """Sorted ``lows``/``owners`` -> the table with its bitmap and fence (shared by both builds)."""
    f = choose_f(len(lows), d, density_shift)
    g = min(FENCE_BITS, d)
    return KeyTable(d, f, lows, owners, _bitmap(lows, f), _fence(lows, d), d - g)


def build(run: derive.Run, density_shift: int = 5) -> KeyTable:
    d = run.difficulty
    n = sum(len(v) for v in run.index.values())
    lows = np.empty(n, dtype=np.uint64)
    owners = np.empty((n, 2), dtype=np.uint32)
    r = 0
    for low, lst in run.index.items():
        for i, j in lst:
            lows[r] = low
            owners[r] = (i, j)
            r += 1
    order = np.argsort(lows, kind="stable")  # stable: equal lows keep the index's order
    return _finish(lows[order], owners[order], d, density_shift)


# ---- on-disk cache (R-M2): one directory per table, plain .npy files so they can be mapped -----

_ARRAYS = ("lows", "owners", "bitmap", "fence")


def _cache_base() -> Path | None:
    env = os.environ.get("POWCHAIN_TABLE_CACHE")
    try:
        if env:
            base = Path(env)
            base.mkdir(parents=True, exist_ok=True)
            return base
        uid = os.getuid() if hasattr(os, "getuid") else 0
        base = Path(tempfile.gettempdir()) / f"powchain-{uid}"
        base.mkdir(mode=0o700, exist_ok=True)
        st = base.stat()
        if hasattr(os, "getuid") and (st.st_uid != uid or st.st_mode & 0o077):
            return None  # not ours alone: never read tables out of it
        return base
    except OSError:
        return None


def _entry_name(key_seed: int, groups: int, group_size: str, difficulty: int,
                density_shift: int) -> str:
    gs = group_size.replace("-", "_")
    return f"table-v{CACHE_FORMAT}-k{key_seed}-g{groups}-s{gs}-d{difficulty}-ds{density_shift}"


def _meta(key_seed: int, groups: int, group_size: str, difficulty: int, density_shift: int,
          n: int, f: int) -> dict[str, object]:
    return {"format": CACHE_FORMAT, "key_seed": key_seed, "groups": groups,
            "group_size": group_size, "difficulty": difficulty, "density_shift": density_shift,
            "n": n, "f_bits": f}


def _load(entry: Path, want: dict[str, object], sizes: list[int]) -> KeyTable | None:
    """The cached table (memory-mapped), or None when absent or when anything about it does not
    match what was asked for -- a cache that cannot prove itself is rebuilt, never trusted."""
    try:
        meta = json.loads((entry / "meta.json").read_text())
        bitmap_sha = meta.pop("bitmap_sha256", None)
        if meta != want:
            return None
        arr = {a: np.load(entry / f"{a}.npy", mmap_mode="r", allow_pickle=False) for a in _ARRAYS}
        lows, owners = arr["lows"], arr["owners"]
        n, d = len(lows), int(want["difficulty"])  # type: ignore[call-overload]
        f = int(want["f_bits"])  # type: ignore[call-overload]
        g = min(FENCE_BITS, d)
        if (n != sum(sizes) or lows.dtype != np.uint64 or owners.dtype != np.uint32
                or owners.shape != (n, 2) or arr["bitmap"].dtype != np.uint32
                or arr["bitmap"].shape != (1 << max(f - 5, 0),) or arr["fence"].dtype != np.uint32
                or arr["fence"].shape != ((1 << g) + 1,) or int(arr["fence"][-1]) != n):
            return None
        for s in range(0, n, CHUNK):  # sorted, and inside D bits
            c = np.asarray(lows[s : s + CHUNK + 1])
            if len(c) > 1 and not bool(np.all(c[:-1] <= c[1:])):
                return None
        if n and d < 64 and int(lows[-1]) >> d:
            return None
        if not np.array_equal(arr["fence"], _fence(lows, d)):  # milliseconds
            return None
        if bitmap_sha != _sha256(arr["bitmap"]):  # recorded at build time
            return None
        cum = np.concatenate(([0], np.cumsum(sizes, dtype=np.int64)))
        key_seed = int(want["key_seed"])  # type: ignore[call-overload]
        mask = (1 << d) - 1
        rng = np.random.default_rng()  # fresh rows every load
        for r in (int(x) for x in rng.integers(0, max(n, 1), size=SPOT_CHECKS)) if n else ():
            i, j = int(owners[r, 0]), int(owners[r, 1])
            if not (1 <= i <= len(sizes) and 1 <= j <= sizes[i - 1]):
                return None
            if derive.key(key_seed, i, j) & mask != int(lows[r]):
                return None
        return KeyTable(d, f, lows, owners, arr["bitmap"], arr["fence"], d - g)
    except Exception:
        return None


def _sha256(a: np.ndarray) -> str:
    h = hashlib.sha256()
    for s in range(0, len(a), CHUNK):
        h.update(np.ascontiguousarray(a[s : s + CHUNK]).tobytes())
    return h.hexdigest()


def _reap(base: Path) -> None:
    """Remove temp entries a killed build left behind (older than an hour)."""
    now = time.time()
    for p in base.glob("*.tmp"):
        try:
            if now - p.stat().st_mtime > TMP_MAX_AGE_S:
                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
        except OSError:
            pass


def _store(base: Path, name: str, kt: KeyTable, want: dict[str, object]) -> None:
    final = base / name
    tmp = base / f"{name}.{os.getpid()}.{time.time_ns()}.tmp"
    try:
        _reap(base)
        tmp.mkdir()
        for a in _ARRAYS:
            np.save(tmp / f"{a}.npy", getattr(kt, a), allow_pickle=False)
        (tmp / "meta.json").write_text(
            json.dumps({**want, "bitmap_sha256": _sha256(kt.bitmap)}))
        if final.exists():
            shutil.rmtree(final, ignore_errors=True)  # it failed verification: overwrite
        os.rename(tmp, final)
    except OSError:
        pass  # an unwritable cache costs a rebuild next time, never the run
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def build_fast(prime_seed: int, key_seed: int, groups: int, group_size: str, difficulty: int,
               density_shift: int = 5) -> KeyTable:
    """The same table as ``build(derive.run(...))`` without the dict index. One ``derive.key`` per
    key; a stable argsort of the flat key number keeps equal lows in (i, j) order, and owners are
    recovered from that number afterwards (no per-key owner array during the sort), so the peak at
    2^26 keys is ~1.7 GB rather than 4.7. The table is cached in ``$POWCHAIN_TABLE_CACHE``
    (default: a 0700 ``powchain-<uid>`` dir under the system temp dir) as .npy files, written
    to a temp dir then renamed, loaded memory-mapped and verified against its parameters.
    The cache dir must be on disk, not tmpfs (a 2^26 table is ~1 GB, and tmpfs pages count against
    RAM); if writing it fails the build is returned uncached.
    (``prime_seed`` does not enter the keys, so it is not part of the cache key.)"""
    sizes = derive.group_sizes(key_seed, groups, group_size)
    n = sum(sizes)
    f = choose_f(n, difficulty, density_shift)
    want = _meta(key_seed, groups, group_size, difficulty, density_shift, n, f)
    base = _cache_base()
    name = _entry_name(key_seed, groups, group_size, difficulty, density_shift)
    if base is not None:
        cached = _load(base / name, want, sizes)
        if cached is not None:
            return cached
    lows = np.empty(n, dtype=np.uint64)
    mask = (1 << difficulty) - 1
    r = 0
    for i, m in enumerate(sizes, 1):
        for j in range(1, m + 1):
            lows[r] = derive.key(key_seed, i, j) & mask
            r += 1
    order = np.argsort(lows, kind="stable")
    lows = lows[order]
    flat = order.astype(np.uint32)
    del order
    cum = np.concatenate(([0], np.cumsum(sizes, dtype=np.int64)))
    owners = np.empty((n, 2), dtype=np.uint32)
    for s in range(0, n, CHUNK):
        fl = flat[s : s + CHUNK].astype(np.int64)
        i0 = np.searchsorted(cum, fl, side="right") - 1
        owners[s : s + CHUNK, 0] = i0 + 1
        owners[s : s + CHUNK, 1] = fl - cum[i0] + 1
    del flat
    kt = _finish(lows, owners, difficulty, density_shift)
    if base is not None:
        _store(base, name, kt, want)
    return kt
