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
from dataclasses import dataclass, field

import derive
import numpy as np

MIN_F = 10
MAX_F = 32  # 2^32 bits = 512 MB: far beyond any table this benchmark uses
FENCE_BITS = 16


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
    lows, owners = lows[order], owners[order]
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
