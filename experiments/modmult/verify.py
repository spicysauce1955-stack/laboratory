"""Independent check of a finished modmult task. Standard library only (no gmpy2): it runs in
the lab's own process. ``check(result_dir)`` re-derives m, a, r0_i and compares 8 chains with
``r0 * pow(a, x, m) % m``."""

from __future__ import annotations

import json
import random
from pathlib import Path

from derive import derive_chain_start, derive_modulus_and_multiplier

CHECKED = 8


def check(result_dir: Path) -> bool:
    try:
        res = json.loads((Path(result_dir) / "result.json").read_text())
        bits, x, batch = int(res["bits"]), int(res["x"]), int(res["batch"])
        seed, mseed = int(res["seed"]), int(res["modulus_seed"])
        hexes = res["results_hex"]
        if len(hexes) != batch or batch < 1 or x < 0:
            return False
        m, a = derive_modulus_and_multiplier(mseed, bits)
        picks = random.Random(f"verify:{seed}").sample(range(batch), min(CHECKED, batch))
        ax = pow(a, x, m)
        return all(
            int(hexes[i], 16) == derive_chain_start(seed, i, m) * ax % m for i in picks
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False
