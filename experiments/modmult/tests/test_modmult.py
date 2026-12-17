"""Tiny-size tests only (bits=2048, work=400, batch=8): real benchmarking runs on rented boxes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import verify
from derive import derive_chain_starts, derive_modulus_and_multiplier

HERE = Path(__file__).resolve().parent.parent
ARGS = ["bits=2048", "work=400", "batch=8"]


def run(tmp_path: Path, seed: int = 0, extra: list[str] | None = None) -> Path:
    out = tmp_path / f"run{seed}"
    env = {**os.environ, "LAB_RUN_DIR": str(out), "LAB_SEED": str(seed)}
    subprocess.run(
        [sys.executable, str(HERE / "modmult.py"), *ARGS, *(extra or [])],
        check=True, env=env, cwd=HERE,
    )
    return out


def test_cpu_results_match_pow(tmp_path: Path) -> None:
    out = run(tmp_path, seed=3, extra=["backend=cpu"])
    res = json.loads((out / "result.json").read_text())
    assert res["x"] == 50 and res["batch"] == 8 and res["backend"] == "cpu"
    m, a = derive_modulus_and_multiplier(res["modulus_seed"], res["bits"])
    starts = derive_chain_starts(3, 8, m)
    for r0, hexv in zip(starts, res["results_hex"], strict=True):
        assert int(hexv, 16) == r0 * pow(a, 50, m) % m


def test_verification_json_written(tmp_path: Path) -> None:
    out = run(tmp_path)
    v = json.loads((out / "verification.json").read_text())
    assert v == {"passed": True, "checked": 8}
    assert json.loads((out / "effective_config.json").read_text())["work"] == "400"


def test_verify_check_accepts_correct_and_rejects_tampered(tmp_path: Path) -> None:
    out = run(tmp_path)
    assert verify.check(out) is True
    res = json.loads((out / "result.json").read_text())
    res["results_hex"] = [format(int(h, 16) ^ 1, "x") for h in res["results_hex"]]
    (out / "result.json").write_text(json.dumps(res))
    assert verify.check(out) is False
    assert verify.check(tmp_path / "missing") is False


def test_metrics_lines_have_modmults(tmp_path: Path) -> None:
    out = run(tmp_path)
    rows = [json.loads(line) for line in (out / "metrics.jsonl").read_text().splitlines()]
    assert all({"name", "value", "step"} <= r.keys() for r in rows)
    mm = [r for r in rows if r["name"] == "modmults"]
    vals = [r["value"] for r in mm]
    assert vals and vals == sorted(vals) and vals[-1] == 400
    assert any(r["name"] == "modmults_per_s" and r["value"] > 0 for r in rows)


def test_task_determined_by_seed(tmp_path: Path) -> None:
    a1 = json.loads((run(tmp_path, 1) / "result.json").read_text())["results_hex"]
    a2 = json.loads((run(tmp_path / "b", 1) / "result.json").read_text())["results_hex"]
    b = json.loads((run(tmp_path, 2) / "result.json").read_text())["results_hex"]
    assert a1 == a2 and a1 != b


def run_raw(tmp_path: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    env = {**os.environ, "LAB_RUN_DIR": str(tmp_path / "bad"), "LAB_SEED": "0"}
    return subprocess.run(
        [sys.executable, str(HERE / "modmult.py"), *args], env=env, cwd=HERE, capture_output=True
    )


def test_work_not_multiple_of_batch_refused(tmp_path: Path) -> None:
    assert run_raw(tmp_path, ["bits=2048", "work=401", "batch=8"]).returncode != 0


def test_batch_greater_than_work_refused(tmp_path: Path) -> None:
    assert run_raw(tmp_path, ["bits=2048", "work=4", "batch=8"]).returncode != 0


def test_unknown_backend_refused(tmp_path: Path) -> None:
    assert run_raw(tmp_path, [*ARGS, "backend=bogus"]).returncode != 0


def test_unknown_key_refused_but_config_written(tmp_path: Path) -> None:
    assert run_raw(tmp_path, [*ARGS, "typo=1"]).returncode != 0
    assert (tmp_path / "bad" / "effective_config.json").exists()
