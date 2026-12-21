"""race.py's bookkeeping, dry-run with fake GPU backends at tiny sizes (no GPU, no kernels): the
real race only ever runs on rented GPUs, so its JSON shape and its failure handling are pinned
here before money is spent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import gpu_cgbn
import gpu_own
import modmult
import race


class FakeKernels:
    device_name, cc, sm_count, arch = "Fake GPU", "89", 4, "sm_89"
    compiler, compile_s, nvcc_compile_s = "fake 1.0", 0.1, 0.0
    driver, cupy_version = 13040, "0"
    kernel_info = {4: {"regs": 64}}


def install_fakes(monkeypatch: pytest.MonkeyPatch, wrong: str | None = None) -> None:
    monkeypatch.setattr(gpu_own, "gpu_available", lambda: True)
    monkeypatch.setattr(gpu_own, "kernels", FakeKernels)
    monkeypatch.setattr(gpu_cgbn, "kernels", FakeKernels)
    monkeypatch.setattr(race, "smi", lambda: None)

    def fake_run_chains(
        m: int, a: int, starts: list[int], x: int, backend: str, on_progress: Any,
        details: dict[str, Any] | None = None,
    ) -> tuple[list[int], str]:
        ax = pow(a, x, m)
        out = [s * ax % m for s in starts]
        if backend == wrong:
            out[0] = (out[0] + 1) % m
        on_progress(x * len(starts), force=True)
        assert details is not None
        rate = 1e6 if backend == "gpu-own" else 2e6
        details.update({"config": {"tpi": 4, "block": 64}, "launches": 1, "kernel_s": 0.01,
                        "kernel_modmults_per_s": rate, "tune": {"source": "measured",
                                                                "modmults_per_s": rate}})
        return out, f"fake {backend}"

    monkeypatch.setattr(modmult, "run_chains", fake_run_chains)


def test_race_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                      capsys: pytest.CaptureFixture[str]) -> None:
    install_fakes(monkeypatch)
    monkeypatch.setenv("LAB_RUN_DIR", str(tmp_path))
    rc = race.main(["batch=8", "small_batch=4", "rounds=3", "seconds=0.0001",
                    "small_seconds=0.0001", "hourly_usd=0.36"])
    assert rc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc == json.loads((tmp_path / "race.json").read_text())
    assert doc["device"] == "Fake GPU" and doc["hourly_usd"] == 0.36
    assert [r["batch"] for r in doc["races"]] == [8, 4]
    first = doc["races"][0]
    assert first["calibration_identical_results"] is True
    assert [(r["round"], r["backend"]) for r in first["runs"]] == [
        (1, "gpu-own"), (1, "gpu-cgbn"), (2, "gpu-cgbn"), (2, "gpu-own"),
        (3, "gpu-own"), (3, "gpu-cgbn")]
    assert all(r["self_check"]["passed"] and r["verify_check"] for r in first["runs"])
    assert first["winner"] == "gpu-cgbn" and first["winner_margin_pct"] == pytest.approx(100.0)
    s = first["summary"]["gpu-cgbn"]
    assert s["kernel_modmults_per_s"]["mean"] == 2e6 and s["all_checks_passed"]
    assert s["usd_per_1e12_modmults"] == pytest.approx(0.36 / 3600 / 2e6 * 1e12)
    assert doc["all_checks_passed"] is True


def test_race_fails_when_one_backend_is_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_fakes(monkeypatch, wrong="gpu-cgbn")
    monkeypatch.setenv("LAB_RUN_DIR", str(tmp_path))
    rc = race.main(["batch=8", "small_batch=4", "rounds=1", "seconds=0.0001",
                    "small_seconds=0.0001"])
    doc = json.loads(capsys.readouterr().out)
    assert rc == 1 and doc["all_checks_passed"] is False
    assert doc["races"][0]["calibration_identical_results"] is False


def test_race_needs_a_gpu(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(gpu_own, "gpu_available", lambda: False)
    monkeypatch.setenv("LAB_RUN_DIR", str(tmp_path))
    assert race.main([]) == 2
