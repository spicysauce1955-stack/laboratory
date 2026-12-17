"""race_table.py rebuilds kernel-race.md's tables from the committed raw race.json files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import race_table

REPO = Path(__file__).resolve().parents[3]
EVIDENCE = REPO / "research" / "18-vast-fleet" / "kernel-race" / "index.json"
WRITEUP = REPO / "research" / "18-vast-fleet" / "kernel-race.md"


def fake_race(own: float, cgbn: float, ok: bool = True) -> dict[str, Any]:
    def summary(rate: float) -> dict[str, Any]:
        return {"kernel_modmults_per_s": {"mean": rate, "min": rate * 0.99, "max": rate * 1.01,
                                          "spread_pct": 2.0},
                "configs": ["tpi=4 block=64"], "all_checks_passed": ok}

    return {"cc": "89", "sm_count": 128, "all_checks_passed": ok, "races": [{
        "batch": 65536, "calibration_identical_results": True,
        "summary": {"gpu-own": summary(own), "gpu-cgbn": summary(cgbn)},
        "winner": "gpu-cgbn", "winner_margin_pct": (cgbn / own - 1) * 100}]}


def write_index(tmp_path: Path, doc: dict[str, Any], billed: float, gpus: int) -> Path:
    (tmp_path / "r.race.json").write_text(json.dumps(doc))
    index = tmp_path / "index.json"
    index.write_text(json.dumps({"runs": [{"label": "Card", "race": "r.race.json",
                                           "billed_usd_per_h": billed, "gpus_billed": gpus}]}))
    return index


def test_usd_per_1e12() -> None:
    # $0.36/h at 1e8 modmults/s: 3.6e11 modmults per hour, so $1 per 1e12.
    assert race_table.usd_per_1e12(0.36, 1e8) == pytest.approx(1.0)


def test_rows_cost_per_gpu(tmp_path: Path) -> None:
    results, configs = race_table.tables(write_index(tmp_path, fake_race(1e8, 2e8), 0.72, 2))
    assert results == ["| Card (sm_89, 128 SMs) | 65536 | **1.000** (0.990-1.010, 2.0 %) | "
                       "**2.000** (1.980-2.020, 2.0 %) | gpu-cgbn +100.0 % | "
                       "0.3600 (0.7200 for 2 GPUs) | 1.000 | 0.500 |"]
    assert configs == ["| Card | 65536 | tpi=4 block=64 | tpi=4 block=64 |"]


def test_refuses_evidence_that_failed_a_check(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="checks"):
        race_table.tables(write_index(tmp_path, fake_race(1e8, 2e8, ok=False), 0.5, 1))


@pytest.mark.skipif(not EVIDENCE.exists(), reason="outside the laboratory checkout")
def test_writeup_tables_are_the_committed_evidence() -> None:
    results, configs = race_table.tables(EVIDENCE)
    md = WRITEUP.read_text()
    assert results and configs
    for row in [*results, *configs]:
        assert row in md, row
    for entry in json.loads(EVIDENCE.read_text())["runs"]:
        assert entry["race"] in md  # every raw file is cited
