"""The live acceptance runner (``scripts/acceptance/workload_acceptance.py``): ``--help`` and
``--dry-run`` only. Neither may reach kubectl, lab or uv, so they run with an empty PATH."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

from lab.workloads import wait_args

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
    for word in ("load-1", "add-p2", "replayed", "caught-up", "seal", "ledger", "oracle",
                 "restored on every exit"):
        assert word in r.stdout
    assert not out.exists()


def test_context_is_required(tmp_path: Path) -> None:
    assert _run("--out", str(tmp_path / "o"), "--dry-run", tmp=tmp_path).returncode == 2


def test_dry_run_plans_the_fence_challenger(tmp_path: Path) -> None:
    r = _run("--context", "nowhere", "--out", str(tmp_path / "o"), "--dry-run", tmp=tmp_path)
    assert "behind-fences" in r.stdout


def _runner() -> ModuleType:
    spec = importlib.util.spec_from_file_location("acc_runner_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_count_reads_the_items_taken_in_not_the_sum_of_the_counts() -> None:
    """The first live run (2026-12-08) read 4,408 for 2,204 items: ``items.accepted`` is the
    total and the states partition it, so a sum counted every item twice and the lost-ack step
    never saw its append land."""
    status = {"items": {"accepted": 2204, "queued": 1200, "running": 2, "succeeded": 1000,
                        "failed": 2, "cancelled": 0}}
    assert _runner()._count(status) == 2204


def test_every_wait_the_runner_sends_is_one_the_cli_accepts() -> None:
    """The first live run sent ``--until caught_up`` and the CLI refused it (exit 2, read as
    'not caught up within 45 min')."""
    mod = _runner()
    sent: list[tuple[str, ...]] = []

    class Cx:
        args = SimpleNamespace(budget_min=45)

        def lab(self, *argv: str, timeout: float) -> tuple[Any, Any]:
            sent.append(argv)
            return SimpleNamespace(rc=0), {"progress": "caught_up"}

    for until in ("caught-up", "finished"):
        mod.wait_for(Cx(), "w-20261208-000000-abcdef", until, "test")
    src = SCRIPT.read_text()
    assert src.count("wait_for(cx, wid, ") == 2  # the two waits the scenario makes
    assert 'wait_for(cx, wid, "caught-up"' in src and 'wait_for(cx, wid, "finished"' in src
    for argv in sent:
        i = argv.index("--until")
        wait_args(argv[i + 1], argv[argv.index("--timeout") + 1], None)  # raises on a bad value
