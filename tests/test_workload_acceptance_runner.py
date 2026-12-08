"""The live acceptance runner (``scripts/acceptance/workload_acceptance.py``): ``--help`` and
``--dry-run`` only. Neither may reach kubectl, lab or uv, so they run with an empty PATH."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts/acceptance/workload_acceptance.py"


def _run(*args: str, tmp: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          env={"PATH": str(tmp)}, timeout=60, check=False)  # no kubectl, no uv


def test_help_lists_the_interface(tmp_path: Path) -> None:
    r = _run("--help", tmp=tmp_path)
    assert r.returncode == 0
    for flag in ("--context", "--out", "--manage-schedule", "--deploy", "--groups",
                 "--max-workers", "--kill-pods", "--dry-run"):
        assert flag in r.stdout


def test_dry_run_prints_the_plan_and_touches_nothing(tmp_path: Path) -> None:
    out = tmp_path / "out"
    r = _run("--context", "nowhere", "--out", str(out), "--dry-run", "--manage-schedule",
             tmp=tmp_path)
    assert r.returncode == 0, r.stderr
    for word in ("load-1", "add-p2", "replayed", "caught_up", "seal", "ledger", "oracle",
                 "restored on every exit"):
        assert word in r.stdout
    assert not out.exists()


def test_context_is_required(tmp_path: Path) -> None:
    assert _run("--out", str(tmp_path / "o"), "--dry-run", tmp=tmp_path).returncode == 2


def test_dry_run_plans_the_fence_challenger(tmp_path: Path) -> None:
    r = _run("--context", "nowhere", "--out", str(tmp_path / "o"), "--dry-run", tmp=tmp_path)
    assert "behind-fences" in r.stdout
