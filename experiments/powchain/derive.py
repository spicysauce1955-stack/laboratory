"""Deterministic derivations for powchain. Standard library only: imported by the entrypoint, the
referee, the verifier and the checker, so it imports nothing beside it.

* ``p``: a 2048-bit prime. ``n = shake_256(b"powchain-p:<prime_seed>")`` read as ``bits`` bits with
  the top and low bit set, then the first probable prime >= n stepping by 2 (trial division by the
  primes < 2000, then Miller-Rabin with the fixed bases ``MR_BASES``).
* ``v_0 = 2 + shake_256(b"powchain-v0:<key_seed>", 256 bytes) mod (p - 3)``, in [2, p - 2].
* rotate mode (``v_mode=rotate``): every epoch has its own value, never repeating (user decision
  2026-12-21): the v in effect at unix time t is ``v_e`` with epoch ``e = floor(t / rotate_s)``
  (``epoch_of``) and ``v_e = 2 + shake_256(b"powchain-v:<key_seed>:<e>", 256 bytes) mod (p - 3)``
  (``derive_v``; same shape as v_0, which chain mode keeps).
* ``mode`` (``MODES``) and measure mode's stop-rule keys (``MEASURE_KEYS``, ``measure_params``):
  shared so the task and the referee accept exactly the same values.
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
MAX_ROTATE_S = 1 << 31
#: ``mode``: ``search`` (the default; the game of groups) or ``measure`` (every match counts, the
#: run ends on a stop rule; needs ``v_mode=rotate``)
MODES = ("search", "measure")
#: measure mode's stop-rule keys: (default, minimum). The task accepts and records them; the
#: referee reads them. 1,537 matches give a +-5% interval at 95%; 0 tries means no tries cap.
MEASURE_KEYS: dict[str, tuple[int, int]] = {
    "measure_target_matches": (1537, 1),
    "measure_max_s": (1200, 60),
    "measure_max_tries": (0, 0),
}


def measure_params(raw: dict[str, object]) -> dict[str, int]:
    """The stop-rule keys from ``raw`` (strings, as argv and the lab's params give them; an
    absent key is its default). ValueError naming the key on a bad value."""
    out = {}
    for name, (default, least) in MEASURE_KEYS.items():
        v = raw.get(name, str(default))
        try:
            if isinstance(v, bool):
                raise ValueError
            n = int(str(v).strip(), 10)
        except ValueError:
            raise ValueError(f"{name} must be a decimal integer, got {v!r}") from None
        if n < least:
            raise ValueError(f"{name} must be >= {least}, got {n}")
        out[name] = n
    return out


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


@functools.lru_cache(maxsize=1024)
def derive_v(key_seed: int, epoch: int, p: int) -> int:
    """The rotate-mode value of ``epoch`` (>= 0): one SHAKE-256 per epoch, so no two repeat. The
    bounded cache keeps a referee or verifier from re-deriving the epochs it sees again."""
    if epoch < 0:
        raise ValueError(f"epoch must be >= 0, got {epoch}")
    raw = hashlib.shake_256(b"powchain-v:%d:%d" % (key_seed, epoch)).digest(256)
    return 2 + int.from_bytes(raw) % (p - 3)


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

    def __post_init__(self) -> None:
        p = derive_prime(self.prime_seed)
        sizes = group_sizes(self.key_seed, self.groups, self.group_size)
        object.__setattr__(self, "p", p)
        object.__setattr__(self, "v0", derive_v0(self.key_seed, p))
        object.__setattr__(self, "sizes", sizes)

    @functools.cached_property
    def index(self) -> dict[int, list[tuple[int, int]]]:
        """low D bits -> [(i, j), ...] in key order. Built on first use: the GPU path reads the
        key table (``keytable.build_fast``) and never pays for this dict."""
        index: dict[int, list[tuple[int, int]]] = {}
        for i, m in enumerate(self.sizes, 1):
            for j in range(1, m + 1):
                index.setdefault(low(key(self.key_seed, i, j), self.difficulty), []).append((i, j))
        return index


@functools.lru_cache(maxsize=4)
def run(
    prime_seed: int, key_seed: int, groups: int, group_size: str, difficulty: int
) -> Run:
    return Run(prime_seed, key_seed, groups, group_size, difficulty)
