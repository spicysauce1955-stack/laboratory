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

import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import derive
import numpy as np

MIN_F = 10
MAX_F = 32  # 2^32 bits = 512 MB: far beyond any table this benchmark uses
FENCE_BITS = 16
CACHE_FORMAT = 1  # bump when the table layout or its derivation changes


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


def _finish(lows: np.ndarray, owners: np.ndarray, d: int, density_shift: int) -> KeyTable:
    """Sorted ``lows``/``owners`` -> the table with its bitmap and fence (shared by both builds)."""
    n = len(lows)
    f = choose_f(n, d, density_shift)
    idx = (lows & np.uint64((1 << f) - 1)).astype(np.int64)
    words = np.zeros(1 << max(f - 5, 0), dtype=np.uint32)
    bit = np.left_shift(np.uint32(1), (idx & 31).astype(np.uint32))
    order = np.argsort(idx >> 5, kind="stable")
    w_sorted, b_sorted = (idx >> 5)[order], bit[order]
    starts = np.flatnonzero(np.r_[True, w_sorted[1:] != w_sorted[:-1]])
    words[w_sorted[starts]] = np.bitwise_or.reduceat(b_sorted, starts)
    g = min(FENCE_BITS, d)
    top = (lows >> np.uint64(d - g)).astype(np.int64)
    fence = np.searchsorted(top, np.arange((1 << g) + 1), side="left").astype(np.uint32)
    return KeyTable(d, f, lows, owners, words, fence, d - g)


def _cache_path(key_seed: int, groups: int, group_size: str, difficulty: int,
                density_shift: int) -> Path:
    base = Path(os.environ.get("POWCHAIN_TABLE_CACHE") or tempfile.gettempdir())
    gs = group_size.replace("-", "_")
    return base / (f"powchain-table-v{CACHE_FORMAT}-k{key_seed}-g{groups}-s{gs}-d{difficulty}"
                   f"-ds{density_shift}.npz")


def _load(path: Path, difficulty: int, density_shift: int) -> KeyTable | None:
    """The cached table, or None when absent or unreadable (a corrupt file is never trusted)."""
    try:
        with np.load(path) as z:
            lows, owners = z["lows"], z["owners"]
        if (lows.dtype != np.uint64 or owners.dtype != np.uint32 or owners.shape != (len(lows), 2)
                or (len(lows) > 1 and not bool(np.all(lows[:-1] <= lows[1:])))):
            return None
        return _finish(lows, owners, difficulty, density_shift)
    except Exception:
        return None


def build_fast(prime_seed: int, key_seed: int, groups: int, group_size: str, difficulty: int,
               density_shift: int = 5) -> KeyTable:
    """The same table as ``build(derive.run(...))`` without the dict index: one ``derive.key``
    per key into preallocated arrays, then a stable argsort (equal lows keep (i, j) order). The
    sorted lows/owners are cached in ``$POWCHAIN_TABLE_CACHE`` (default: the system temp dir),
    written atomically, so a box builds a table once across its tasks. (``prime_seed`` does not
    enter the keys, so it is not part of the cache key.)"""
    path = _cache_path(key_seed, groups, group_size, difficulty, density_shift)
    cached = _load(path, difficulty, density_shift)
    if cached is not None:
        return cached
    sizes = derive.group_sizes(key_seed, groups, group_size)
    n = sum(sizes)
    lows = np.empty(n, dtype=np.uint64)
    owners = np.empty((n, 2), dtype=np.uint32)
    mask = (1 << difficulty) - 1
    r = 0
    for i, m in enumerate(sizes, 1):
        for j in range(1, m + 1):
            lows[r] = derive.key(key_seed, i, j) & mask
            owners[r, 0] = i
            owners[r, 1] = j
            r += 1
    order = np.argsort(lows, kind="stable")
    lows, owners = lows[order], owners[order]
    del order
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                np.savez(fh, lows=lows, owners=owners)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    except OSError:
        pass  # an unwritable cache dir costs a rebuild next time, never the run
    return _finish(lows, owners, difficulty, density_shift)
