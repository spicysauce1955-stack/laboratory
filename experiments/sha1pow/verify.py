"""Independent check of a finished sha1pow task. Standard library only (hashlib): it runs in the
lab's own process, and the entrypoint runs the same :func:`check_result` on the box before it
writes ``result.json``.

Task derivation lives here too, so this file imports nothing beside it (the fleet loop executes
it with its own directory on ``sys.path``; a sibling named like another workload's ``derive``
could resolve to that workload's cached module):

* the number prefix: ``random.Random(f"sha1pow-number:{number_seed}").getrandbits(2048)`` with
  the top bit set, as 256 big-endian bytes, of which the first 248 are kept;
* nonce ``n`` gives the 2048-bit number ``prefix || n.to_bytes(8, "big")``, hashed with SHA-1;
* task ``seed`` scans nonces ``[seed * work, (seed + 1) * work)``; a hit is a digest whose last
  ``zero_bytes`` bytes are all zero.

Results are commit-then-sample: ``result.json`` carries ``digest_xor`` (XOR of every digest of
the task) and ``sample`` = ``{index: digest hex}`` for K = min(64, work) nonce indices that are a
deterministic function of (``seed``, ``digest_xor``), so they are unknowable until every digest
is folded into the commitment. :func:`check` re-derives the indices, requires exactly those,
recomputes every sampled and every hit digest with hashlib, requires each hit to be in range and
really to end in ``zero_bytes`` zero bytes, and fails closed on any malformed or hostile file.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from pathlib import Path
from typing import Any

SAMPLE_K = 64
HIT_CAP = 1024  # hits listed in result.json; more are counted in hits_found, not listed
NUMBER_BITS = 2048
PREFIX_BYTES = 248
MIN_ZERO_BYTES, MAX_ZERO_BYTES = 1, 8
MAX_WORK = 1 << 50  # ~10 h on an RTX 4090; also keeps range(work) indexable
MAX_NUMBER_SEED = (1 << 63) - 1
NONCE_LIMIT = 1 << 64
MAX_RESULT_BYTES = 1 << 20  # an honest result.json is < 200 KB (1024 hits); refuse before parsing
_HEX160 = re.compile(r"[0-9a-f]{40}")
_INDEX = re.compile(r"0|[1-9][0-9]{0,15}")
RESULT_KEYS = frozenset({
    "backend", "batch", "device", "digest_xor", "hits", "hits_found", "hits_overflow",
    "nonce_end", "nonce_start", "number_seed", "sample", "scanned", "seed", "work", "zero_bytes",
})


def derive_prefix(number_seed: int) -> bytes:
    """The 248 constant leading bytes of every number in a run (top bit of the 2048 set)."""
    if not 0 <= number_seed <= MAX_NUMBER_SEED:
        raise ValueError("number_seed out of range")
    rng = random.Random(f"sha1pow-number:{number_seed}")
    number = rng.getrandbits(NUMBER_BITS) | (1 << (NUMBER_BITS - 1))
    return number.to_bytes(NUMBER_BITS // 8, "big")[:PREFIX_BYTES]


def number_bytes(prefix: bytes, nonce: int) -> bytes:
    """The 256-byte big-endian encoding of the number for ``nonce`` (its low 64 bits)."""
    return prefix + nonce.to_bytes(8, "big")


def sha1_nonce(prefix: bytes, nonce: int) -> bytes:
    return hashlib.sha1(number_bytes(prefix, nonce)).digest()


def is_hit(digest: bytes, zero_bytes: int) -> bool:
    return digest[-zero_bytes:] == bytes(zero_bytes)


def nonce_range(seed: int, work: int) -> tuple[int, int]:
    return seed * work, (seed + 1) * work


def sample_indices(seed: int, digest_xor: str, work: int) -> list[int]:
    return random.Random(f"sha1pow-sample:{seed}:{digest_xor}").sample(
        range(work), min(SAMPLE_K, work)
    )


def _int(v: object) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("not an integer")
    return v


def _hex160(v: object) -> bytes:
    if not isinstance(v, str) or not _HEX160.fullmatch(v):
        raise ValueError("not a 40-digit lowercase hex digest")
    return bytes.fromhex(v)


def check_result(res: Any) -> bool:
    """True when ``res`` (a parsed result.json) is a complete, honest-looking task result."""
    try:
        if not isinstance(res, dict) or not RESULT_KEYS <= res.keys():
            return False
        seed, work, zb = _int(res["seed"]), _int(res["work"]), _int(res["zero_bytes"])
        nseed, scanned = _int(res["number_seed"]), _int(res["scanned"])
        found = _int(res["hits_found"])
        if not (1 <= work <= MAX_WORK) or seed < 0 or (seed + 1) * work > NONCE_LIMIT:
            return False
        if not (MIN_ZERO_BYTES <= zb <= MAX_ZERO_BYTES) or not 0 <= nseed <= MAX_NUMBER_SEED:
            return False
        lo, hi = nonce_range(seed, work)
        if scanned != work or _int(res["nonce_start"]) != lo or _int(res["nonce_end"]) != hi:
            return False
        xor = _hex160(res["digest_xor"])
        hits, sample, overflow = res["hits"], res["sample"], res["hits_overflow"]
        if not isinstance(hits, list) or not isinstance(sample, dict):
            return False
        if not isinstance(overflow, bool) or overflow != (found > HIT_CAP):
            return False
        if not 0 <= found <= work or len(hits) != min(found, HIT_CAP):
            return False
        prefix = derive_prefix(nseed)

        hit_nonces: list[int] = []
        for h in hits:
            if not isinstance(h, dict) or set(h) != {"nonce", "digest"}:
                return False
            n, d = _int(h["nonce"]), _hex160(h["digest"])
            if not lo <= n < hi or not is_hit(d, zb) or sha1_nonce(prefix, n) != d:
                return False
            hit_nonces.append(n)
        if hit_nonces != sorted(set(hit_nonces)):  # ascending, no duplicates
            return False

        want = sample_indices(seed, res["digest_xor"], work)
        if any(not isinstance(k, str) or not _INDEX.fullmatch(k) for k in sample):
            return False
        if sorted(int(k) for k in sample) != sorted(want) or len(sample) != len(want):
            return False
        digests = {i: _hex160(sample[str(i)]) for i in want}
        if any(sha1_nonce(prefix, lo + i) != d for i, d in digests.items()):
            return False
        if work <= SAMPLE_K:  # every digest is shipped: the commitment and hit list are checkable
            acc = 0
            for d in digests.values():
                acc ^= int.from_bytes(d, "big")
            if acc.to_bytes(20, "big") != xor:
                return False
            all_hits = sorted(lo + i for i, d in digests.items() if is_hit(d, zb))
            if found != len(all_hits) or hit_nonces != all_hits[:HIT_CAP]:
                return False
        return True
    except Exception:  # noqa: BLE001 - a hostile/garbled result is a failed check, never a crash
        return False


def check(result_dir: Path) -> bool:
    try:
        path = Path(result_dir) / "result.json"
        if path.stat().st_size > MAX_RESULT_BYTES:
            return False
        return check_result(json.loads(path.read_text()))
    except Exception:  # noqa: BLE001
        return False
