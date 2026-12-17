"""Deterministic task derivation, shared by modmult.py and verify.py. Standard library only.

* ``m``: a ``bits``-bit odd modulus, ``a``: a ``bits``-bit odd multiplier, both from
  ``random.Random(f"modmult-modulus:{modulus_seed}:{bits}")`` (top and low bit set; ``m`` drawn
  first, then ``a`` reduced mod ``m``). Fixed per run, so every task shares them.
* chain starts ``r0_i`` in ``[2, m)``: ``random.Random(f"modmult-chain:{seed}:{i}:{bits}")``.
"""

from __future__ import annotations

import random


def _odd_full_width(rng: random.Random, bits: int) -> int:
    return rng.getrandbits(bits) | (1 << (bits - 1)) | 1


def derive_modulus_and_multiplier(modulus_seed: int, bits: int) -> tuple[int, int]:
    rng = random.Random(f"modmult-modulus:{modulus_seed}:{bits}")
    m = _odd_full_width(rng, bits)
    a = _odd_full_width(rng, bits) % m
    return m, a


def derive_chain_start(seed: int, i: int, m: int) -> int:
    rng = random.Random(f"modmult-chain:{seed}:{i}:{m.bit_length()}")
    return 2 + rng.randrange(m - 2)


def derive_chain_starts(seed: int, batch: int, m: int) -> list[int]:
    return [derive_chain_start(seed, i, m) for i in range(batch)]
