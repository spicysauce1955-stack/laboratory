"""Rebuild the kernel-race tables from the raw ``race.json`` files.

    python experiments/modmult/race_table.py research/18-vast-fleet/kernel-race/index.json

``index.json`` lists one entry per raced box: ``label``, ``race`` (a race.json path relative to
the index), ``billed_usd_per_h`` (the rental's billed $/h) and ``gpus_billed`` (the race uses one
GPU, so a 2-GPU box is costed at half). The script refuses evidence whose checks did not all pass,
then prints the results table and the autotuned-config table of
``research/18-vast-fleet/kernel-race.md`` verbatim. ``usd_per_1e12`` is also what ``race.py``
uses when it is given ``hourly_usd=``. Standard library only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

BACKENDS = ("gpu-own", "gpu-cgbn")
RESULTS_HEADER = (
    "| card (cc, SMs) | batch | gpu-own | gpu-cgbn | CGBN lead | $/h billed "
    "| gpu-own $/10^12 | gpu-cgbn $/10^12 |\n|---|---|---|---|---|---|---|---|"
)
CONFIG_HEADER = "| card | batch | gpu-own | gpu-cgbn |\n|---|---|---|---|"


def usd_per_1e12(hourly_usd: float, modmults_per_s: float) -> float:
    """$ per 10^12 modmults at ``hourly_usd`` and a sustained ``modmults_per_s``."""
    return hourly_usd / 3600.0 / modmults_per_s * 1e12


def _e8(x: float) -> str:
    return f"{x / 1e8:.3f}"


def check(doc: dict[str, Any], label: str) -> None:
    """Raise unless every run and calibration in ``doc`` passed its checks."""
    if not doc.get("all_checks_passed"):
        raise ValueError(f"{label}: race.json says not all checks passed")
    for race in doc["races"]:
        if not race["calibration_identical_results"]:
            raise ValueError(f"{label}: batch {race['batch']}: kernels disagreed")
        for b in BACKENDS:
            if not race["summary"][b]["all_checks_passed"]:
                raise ValueError(f"{label}: batch {race['batch']}: {b} failed a check")


def tables(index_path: Path) -> tuple[list[str], list[str]]:
    """(results rows, config rows), in index order."""
    index = json.loads(index_path.read_text())
    results: list[str] = []
    configs: list[str] = []
    for entry in index["runs"]:
        label = entry["label"]
        doc = json.loads((index_path.parent / entry["race"]).read_text())
        check(doc, label)
        billed, gpus = float(entry["billed_usd_per_h"]), int(entry["gpus_billed"])
        per_gpu = billed / gpus
        price = f"{billed:.4f}" if gpus == 1 else f"{per_gpu:.4f} ({billed:.4f} for {gpus} GPUs)"
        head = f"{label} (sm_{doc['cc']}, {doc['sm_count']} SMs)"
        for race in doc["races"]:
            cells, cost = [], []
            for b in BACKENDS:
                k = race["summary"][b]["kernel_modmults_per_s"]
                cells.append(f"**{_e8(k['mean'])}** ({_e8(k['min'])}-{_e8(k['max'])}, "
                             f"{k['spread_pct']:.1f} %)")
                cost.append(f"{usd_per_1e12(per_gpu, k['mean']):.3f}")
            lead = f"{race['winner']} +{race['winner_margin_pct']:.1f} %"
            results.append(f"| {head} | {race['batch']} | {cells[0]} | {cells[1]} | {lead} | "
                           f"{price} | {cost[0]} | {cost[1]} |")
            own, cg = (", ".join(race["summary"][b]["configs"]) for b in BACKENDS)
            configs.append(f"| {label} | {race['batch']} | {own} | {cg} |")
    return results, configs


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    results, configs = tables(Path(argv[0]))
    print(RESULTS_HEADER)
    print("\n".join(results))
    print()
    print(CONFIG_HEADER)
    print("\n".join(configs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
