"""Deterministic derivations for powchain. Standard library only: imported by the entrypoint, the
referee, the verifier and the checker, so it imports nothing beside it.

* ``p``: a 2048-bit prime. ``n = shake_256(b"powchain-p:<prime_seed>")`` read as ``bits`` bits with
  the top and low bit set, then the first probable prime >= n stepping by 2 (trial division by the
  primes < 2000, then Miller-Rabin with the fixed bases ``MR_BASES``).
* ``v_0 = 2 + shake_256(b"powchain-v0:<key_seed>", 256 bytes) mod (p - 3)``, in [2, p - 2].
* rotate mode (``v_mode=rotate``): a fixed list v_0..v_(L-1), L = ``v_count``; v_0 as above and
  ``v_k = 2 + shake_256(b"powchain-v:<key_seed>:<k>", 256 bytes) mod (p - 3)`` for k >= 1. The v in
  effect at unix time t is ``v_(e mod L)`` with epoch ``e = floor(t / rotate_s)`` (``epoch_of``).
* group sizes: ``"M"`` for all, or ``"lo-hi"`` drawn per group from ``key_seed`` (uniform).
* key ``K^i_j`` (i, j 1-based) = SHA-1(``b"powchain-key:<key_seed>:<i>:<j>"``) as a 160-bit int.
* try: ``y = v^b mod p``, ``h = SHA-1(y as 256 bytes big-endian)`` as a 160-bit int; a match is
  ``low(h, D) == low(K^i_j, D)``.
* chain c of a task with exponent range [1 + seed*work, 1 + (seed+1)*work) starts at
  ``1 + seed*work + c*(work // chains)``.
"""

from __future__ import annotations

import functools
import hashlib
from dataclasses import dataclass, field

MR_BASES = (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)
MAX_DIFFICULTY = 64
V_MODES = ("chain", "rotate")
DEFAULT_ROTATE_S = 30
DEFAULT_V_COUNT = 16
MAX_ROTATE_S = 1 << 31
MAX_V_COUNT = 4096


def _small_primes(limit: int) -> tuple[int, ...]:
    sieve = bytearray([1]) * limit
    sieve[0:2] = b"\x00\x00"
    for i in range(2, int(limit**0.5) + 1):
        if sieve[i]:
            sieve[i * i :: i] = bytearray(len(sieve[i * i :: i]))
    return tuple(i for i, f in enumerate(sieve) if f)


_SMALL_PRIMES = _small_primes(2000)


def is_probable_prime(n: int) -> bool:
    if n < 2:
        return False
    for q in _SMALL_PRIMES:
        if n == q:
            return True
        if n % q == 0:
            return False
    d, s = n - 1, 0
    while d % 2 == 0:
        d //= 2
        s += 1
    for a in MR_BASES:
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def derive_prime(prime_seed: int, bits: int = 2048) -> int:
    n = int.from_bytes(hashlib.shake_256(b"powchain-p:%d" % prime_seed).digest(bits // 8))
    n |= (1 << (bits - 1)) | 1
    while not is_probable_prime(n):
        n += 2
    return n


def derive_v0(key_seed: int, p: int) -> int:
    raw = hashlib.shake_256(b"powchain-v0:%d" % key_seed).digest(256)
    return 2 + int.from_bytes(raw) % (p - 3)


def derive_v(key_seed: int, k: int, p: int) -> int:
    """v_k of the rotate list: v_0 is ``derive_v0``, the others hash their index."""
    if k == 0:
        return derive_v0(key_seed, p)
    raw = hashlib.shake_256(b"powchain-v:%d:%d" % (key_seed, k)).digest(256)
    return 2 + int.from_bytes(raw) % (p - 3)


def v_list(key_seed: int, p: int, count: int) -> list[int]:
    if not 1 <= count <= MAX_V_COUNT:
        raise ValueError(f"v_count must be in 1..{MAX_V_COUNT}, got {count}")
    return [derive_v(key_seed, k, p) for k in range(count)]


def epoch_of(unix_time: float, rotate_s: int) -> int:
    return int(unix_time // rotate_s)


def parse_group_size(spec: str) -> tuple[int, int]:
    """``"M"`` -> (M, M); ``"lo-hi"`` -> (lo, hi). ValueError on anything else."""
    lo_s, sep, hi_s = spec.strip().partition("-")
    lo = int(lo_s, 10)
    hi = int(hi_s, 10) if sep else lo
    if lo < 1 or hi < lo:
        raise ValueError(f"group size must be M or lo-hi with 1 <= lo <= hi, got {spec!r}")
    return lo, hi


def group_sizes(key_seed: int, groups: int, spec: str) -> list[int]:
    lo, hi = parse_group_size(spec)
    if lo == hi:
        return [lo] * groups
    return [
        lo + int.from_bytes(hashlib.sha256(b"powchain-size:%d:%d" % (key_seed, i)).digest())
        % (hi - lo + 1)
        for i in range(1, groups + 1)
    ]


def key(key_seed: int, i: int, j: int) -> int:
    return int.from_bytes(hashlib.sha1(b"powchain-key:%d:%d:%d" % (key_seed, i, j)).digest())


def to_bytes256(y: int) -> bytes:
    return y.to_bytes(256, "big")


def digest(y: int) -> int:
    return int.from_bytes(hashlib.sha1(to_bytes256(y)).digest())


def low(x: int, d: int) -> int:
    return x & ((1 << d) - 1)


def chain_start(seed: int, work: int, chains: int, c: int) -> int:
    if work % chains:
        raise ValueError("work must be a multiple of chains")
    return 1 + seed * work + c * (work // chains)


@dataclass(frozen=True)
class Run:
    """Everything fixed for a run, built once per process (``run``)."""

    prime_seed: int
    key_seed: int
    groups: int
    group_size: str
    difficulty: int
    p: int = field(init=False, repr=False)
    v0: int = field(init=False, repr=False)
    sizes: list[int] = field(init=False, repr=False)
    index: dict[int, list[tuple[int, int]]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        p = derive_prime(self.prime_seed)
        sizes = group_sizes(self.key_seed, self.groups, self.group_size)
        index: dict[int, list[tuple[int, int]]] = {}
        for i, m in enumerate(sizes, 1):
            for j in range(1, m + 1):
                index.setdefault(low(key(self.key_seed, i, j), self.difficulty), []).append((i, j))
        object.__setattr__(self, "p", p)
        object.__setattr__(self, "v0", derive_v0(self.key_seed, p))
        object.__setattr__(self, "sizes", sizes)
        object.__setattr__(self, "index", index)


@functools.lru_cache(maxsize=4)
def run(
    prime_seed: int, key_seed: int, groups: int, group_size: str, difficulty: int
) -> Run:
    return Run(prime_seed, key_seed, groups, group_size, difficulty)
