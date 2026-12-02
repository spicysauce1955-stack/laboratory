"""The checkpoint helpers an entrypoint uses to survive a window close (`lab.experiment`).

They must behave sensibly outside OpenShift too: a job on any other backend never sees a stop
request and still gets a checkpoint directory that lives in its run dir.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lab import experiment
from lab.experiment import (
    PAUSED_EXIT_CODE,
    checkpoint_dir,
    exit_paused,
    is_resume,
    stop_requested,
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LAB_STOP_FILE", "LAB_CHECKPOINT_DIR", "LAB_RESUME", "LAB_RUN_DIR"):
        monkeypatch.delenv(name, raising=False)


def test_helpers_outside_openshift(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LAB_RUN_DIR", str(tmp_path / "run"))
    assert stop_requested() is False
    assert is_resume() is False
    d = checkpoint_dir()
    assert d == tmp_path / "run" / "checkpoint"
    assert d.is_dir()


def test_checkpoint_dir_prefers_lab_checkpoint_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LAB_RUN_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("LAB_CHECKPOINT_DIR", str(tmp_path / "vol" / "checkpoint"))
    d = checkpoint_dir()
    assert d == tmp_path / "vol" / "checkpoint"
    assert d.is_dir()
    assert not (tmp_path / "run" / "checkpoint").exists()


def test_stop_requested_follows_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    stop = tmp_path / ".stop-s1"
    monkeypatch.setenv("LAB_STOP_FILE", str(stop))
    assert stop_requested() is False
    stop.touch()
    assert stop_requested() is True
    stop.unlink()
    assert stop_requested() is False
    monkeypatch.setenv("LAB_STOP_FILE", "")  # blank means unset, never "the cwd exists"
    assert stop_requested() is False


@pytest.mark.parametrize(("value", "expected"), [("1", True), ("0", False), ("", False),
                                                 ("true", False)])
def test_is_resume_only_on_1(monkeypatch: pytest.MonkeyPatch, value: str, expected: bool) -> None:
    monkeypatch.setenv("LAB_RESUME", value)
    assert is_resume() is expected


def test_exit_paused_exits_75() -> None:
    assert PAUSED_EXIT_CODE == 75
    with pytest.raises(SystemExit) as exc:
        exit_paused()
    assert exc.value.code == 75


def test_helpers_are_exported_from_the_module() -> None:
    for name in ("PAUSED_EXIT_CODE", "checkpoint_dir", "stop_requested", "is_resume",
                 "exit_paused"):
        assert hasattr(experiment, name)
