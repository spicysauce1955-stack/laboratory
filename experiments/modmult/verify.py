"""Independent check of a finished modmult task. Standard library only (no gmpy2): it runs in
the lab's own process.

Results are commit-then-sample: ``result.json`` carries ``results_sha256`` (sha256 over every chain
result in index order, each fixed-width big-endian ``bits/8`` bytes) and ``sample`` (K = min(64,
batch) chains, as ``{index: hex}``). The indices are a deterministic function of (``seed``,
``results_sha256``), so they are unknowable until every result is committed to the digest.
``check(dir)`` re-derives them, requires exactly those, and compares each with
``r0 * pow(a, x, m) % m``. ``results_digest``/``sample_indices`` are shared with modmult.py, the
single place results are serialised, so every backend produces the same digest."""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections.abc import Iterable
from pathlib import Path

from derive import derive_chain_start, derive_modulus_and_multiplier

SAMPLE_K = 64
_DIGEST = re.compile(r"[0-9a-f]{64}")
MIN_BITS, MAX_BITS = 64, 8192
MAX_BATCH, MAX_X = 1 << 25, 1 << 40  # a hostile file must not make pow/derivation run for ages


def _int(v: object) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("not an integer")
    return v


def results_digest(results: Iterable[int], bits: int) -> str:
    h = hashlib.sha256()
    width = bits // 8
    for r in results:
        h.update(r.to_bytes(width, "big"))
    return h.hexdigest()


def sample_indices(seed: int, digest: str, batch: int) -> list[int]:
    return random.Random(f"sample:{seed}:{digest}").sample(range(batch), min(SAMPLE_K, batch))


def check(result_dir: Path) -> bool:
    try:
        res = json.loads((Path(result_dir) / "result.json").read_text())
        bits, x, batch = _int(res["bits"]), _int(res["x"]), _int(res["batch"])
        seed, mseed = _int(res["seed"]), _int(res["modulus_seed"])
        digest, sample = res["results_sha256"], res["sample"]
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            return False
        if not (MIN_BITS <= bits <= MAX_BITS) or bits % 8:
            return False
        if not (1 <= batch <= MAX_BATCH) or not (0 <= x <= MAX_X) or not isinstance(sample, dict):
            return False
        want = sample_indices(seed, digest, batch)
        if sorted(sample) != sorted(str(i) for i in want):
            return False
        if batch <= SAMPLE_K:  # every chain is shipped, so the digest can be recomputed
            if results_digest([int(sample[str(i)], 16) for i in range(batch)], bits) != digest:
                return False
        m, a = derive_modulus_and_multiplier(mseed, bits)
        ax = pow(a, x, m)
        return all(
            int(sample[str(i)], 16) == derive_chain_start(seed, i, m) * ax % m for i in want
        )
    except Exception:  # noqa: BLE001 - a hostile/garbled file is a failed check, never a crash
        return False
