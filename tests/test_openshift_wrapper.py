"""The OpenShift pod wrapper, run in-process against a tmp_path "volume".

The wrapper is one of three independent layers that end a segment by the window close, so these
tests drive real subprocess entrypoints through short real-time windows (grace 3 s) and check the
outcome and its ordering, keeping wall-clock assertions generous except the one that matters:
the segment ended by the close.

`uv` is a PATH shim that records how it was called and exits with `$FAKE_UV_RC`.
"""

from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from lab import experiment
from lab.backends import skypilot
from lab.openshift import wrapper

JOB_ID = "20261202-120000-a1b2c3"
RECORD_KEYS = {
    "segment", "started_at", "entry_started_at", "ended_at", "outcome", "exit_code",
    "saved_checkpoint", "checkpoint_bytes", "run_seconds", "disk_full", "oom_killed",
}

FAKE_UV = """#!/bin/sh
printf '%s|%s|%s\\n' "$PWD" "$*" "$UV_PROJECT_ENVIRONMENT" >> "$FAKE_UV_LOG"
if [ -n "$FAKE_UV_GITCONFIG_COPY" ]; then cp "$HOME/.gitconfig" "$FAKE_UV_GITCONFIG_COPY"; fi
exit "${FAKE_UV_RC:-0}"
"""

# Waits for the stop file, saves, and exits 75: what an entrypoint using the helpers does.
COOPERATIVE = (
    'while [ ! -f "$LAB_STOP_FILE" ]; do sleep 0.05; done; '
    'echo saved > "$LAB_CHECKPOINT_DIR/x"; exit 75'
)


@dataclass
class Run:
    rc: int
    close: datetime
    returned_at: datetime  # when main() returned: the wrapper is gone by then


def job_dir(tmp_path: Path) -> Path:
    return tmp_path / "vol" / "jobs" / JOB_ID


def make_bundle(path: Path, files: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"./{name}")
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))


def run_wrapper(
    tmp_path: Path,
    *,
    command: str,
    close_in: float = 60,
    grace: int = 3,
    segment: int = 1,
    timeout_remaining: int | None = None,
    uv_rc: int = 0,
    files: dict[str, str] | None = None,
    extra_env: dict[str, str] | None = None,
    bundle: bool = True,
) -> Run:
    jd = job_dir(tmp_path)
    jd.mkdir(parents=True, exist_ok=True)
    if bundle and not (jd / "code.tar.gz").exists():
        make_bundle(jd / "code.tar.gz", files or {"pyproject.toml": "[project]\nname='x'\n",
                                                  "marker.txt": "from-bundle\n"})
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    uv = bin_dir / "uv"
    uv.write_text(FAKE_UV)
    uv.chmod(0o755)
    close = datetime.now(UTC) + timedelta(seconds=close_in)
    env = {
        "LAB_JOB_ID": JOB_ID,
        "LAB_SEGMENT": str(segment),
        "LAB_DATA": str(tmp_path / "vol"),
        "LAB_WINDOW_CLOSE_AT": close.isoformat(),
        "LAB_GRACE_S": str(grace),
        "LAB_COMMAND": command,
        "HOME": str(tmp_path / "home"),
        "UV_CACHE_DIR": str(tmp_path / "vol" / "uv-cache"),
        "UV_LINK_MODE": "hardlink",
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "FAKE_UV_LOG": str(tmp_path / "uv.log"),
        "FAKE_UV_RC": str(uv_rc),
        **(extra_env or {}),
    }
    if timeout_remaining is not None:
        env["LAB_TIMEOUT_REMAINING_S"] = str(timeout_remaining)
    with mock.patch.dict(os.environ, env):
        if timeout_remaining is None:
            os.environ.pop("LAB_TIMEOUT_REMAINING_S", None)
        for name in ("LAB_RUN_DIR", "LAB_CHECKPOINT_DIR", "LAB_STOP_FILE", "LAB_RESUME"):
            os.environ.pop(name, None)
        rc = wrapper.main([])
        returned_at = datetime.now(UTC)
    return Run(rc=rc, close=close, returned_at=returned_at)


def segments(tmp_path: Path) -> list[dict[str, Any]]:
    lines = (job_dir(tmp_path) / "segments.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


def last_segment(tmp_path: Path) -> dict[str, Any]:
    return segments(tmp_path)[-1]


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def alive(pid: int) -> bool:
    """A process that exists and is not a zombie (a killed child reparented to init can linger
    as a zombie until init reaps it; it holds nothing)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def wait_dead(pid: int, within: float = 5.0) -> bool:
    end = time.monotonic() + within
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return not alive(pid)


needs_proc = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")


# --- window stop --------------------------------------------------------------------------------


def test_cooperative_entrypoint_saves_and_pauses(tmp_path: Path) -> None:
    run = run_wrapper(tmp_path, command=COOPERATIVE, close_in=6, grace=3)
    rec = last_segment(tmp_path)
    assert run.rc == 75
    assert rec["outcome"] == "paused" and rec["saved_checkpoint"] is True
    assert rec["exit_code"] == 75
    assert rec["checkpoint_bytes"] == len("saved\n")
    assert (job_dir(tmp_path) / "checkpoint" / "x").read_text() == "saved\n"
    assert (job_dir(tmp_path) / ".stop-s1").exists()
    ended = parse(rec["ended_at"])
    assert ended <= run.close and run.returned_at <= run.close
    # The stop began at close - grace, not earlier (generous: a full second of slack).
    assert ended >= run.close - timedelta(seconds=3 + 1)


def test_uncooperative_entrypoint_killed_before_close(tmp_path: Path) -> None:
    run = run_wrapper(tmp_path, command="trap '' TERM; sleep 600", close_in=6, grace=3)
    rec = last_segment(tmp_path)
    assert run.rc == 75 and rec["outcome"] == "paused" and rec["saved_checkpoint"] is False
    assert parse(rec["ended_at"]) <= run.close  # done before the window closed
    assert run.returned_at <= run.close  # and the wrapper itself was gone by then
    assert rec["exit_code"] == 128 + 9  # it took the SIGKILL
    assert len(segments(tmp_path)) == 1


@needs_proc
def test_stop_kills_the_whole_process_group(tmp_path: Path) -> None:
    cmd = "trap '' TERM; sleep 600 & echo $! > \"$LAB_RUN_DIR/bg.pid\"; sleep 600"
    run = run_wrapper(tmp_path, command=cmd, close_in=6, grace=3)
    assert run.rc == 75
    bg = int((job_dir(tmp_path) / "run" / "bg.pid").read_text())
    assert wait_dead(bg), "a background child of the entrypoint survived the wrapper"


def test_sigterm_starts_stop_early(tmp_path: Path) -> None:
    # The entrypoint itself SIGTERMs the wrapper (here: the pytest process, whose handler the
    # wrapper owns while main() runs) - deterministic, no timer thread racing main()'s return.
    cmd = f"kill -TERM {os.getpid()}; {COOPERATIVE}"
    run = run_wrapper(tmp_path, command=cmd, close_in=60, grace=3)
    rec = last_segment(tmp_path)
    assert run.rc == 75 and rec["outcome"] == "paused" and rec["saved_checkpoint"] is True
    # Far before the window's own stop at close - grace (57 s from now).
    assert parse(rec["ended_at"]) < run.close - timedelta(seconds=30)


def test_sigterm_bounds_an_uncooperative_entrypoint_by_grace(tmp_path: Path) -> None:
    cmd = f"trap '' TERM; kill -TERM {os.getpid()}; sleep 600"
    run = run_wrapper(tmp_path, command=cmd, close_in=60, grace=3)
    rec = last_segment(tmp_path)
    assert run.rc == 75 and rec["outcome"] == "paused" and rec["saved_checkpoint"] is False
    assert rec["exit_code"] == 128 + 9
    # stop_end = sigterm + grace, not the close: it ends within seconds of starting.
    assert parse(rec["ended_at"]) - parse(rec["entry_started_at"]) < timedelta(seconds=3 + 5)
    assert parse(rec["ended_at"]) < run.close - timedelta(seconds=30)


def test_late_start_pauses_without_running(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    run = run_wrapper(tmp_path, command=f"touch {marker}", close_in=2, grace=3)
    rec = last_segment(tmp_path)
    assert run.rc == 75 and rec["outcome"] == "paused"
    assert rec["saved_checkpoint"] is False and rec["entry_started_at"] is None
    assert rec["run_seconds"] == 0
    assert not marker.exists()
    assert not (tmp_path / "uv.log").exists()  # no setup either: nothing to gain
    assert parse(rec["ended_at"]) <= run.close and run.returned_at <= run.close


def test_stop_schedule_clamps_for_short_graces() -> None:
    # Production grace: SIGTERM at end - 30 s, SIGKILL at end - 10 s.
    assert wrapper.stop_signal_times(1000.0, 1600.0) == (1570.0, 1590.0)
    # Test-sized grace: never later than end - 1 s, never before the stop began, TERM first.
    term, kill = wrapper.stop_signal_times(100.0, 103.0)
    assert 100.0 <= term < kill <= 102.0
    # Less than a second left: both at once, at the stop's start.
    assert wrapper.stop_signal_times(100.0, 100.5) == (100.0, 100.0)


# --- finish, timeout, setup ---------------------------------------------------------------------


def test_finished_rc0_writes_success_sentinel_and_appends_logs(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    cmd = (
        'echo "{\\"name\\": \\"loss\\", \\"value\\": 1, \\"step\\": $LAB_SEGMENT}" '
        '>> "$LAB_RUN_DIR/metrics.jsonl"; echo "hello-$LAB_SEGMENT"; '
        'if [ "$LAB_SEGMENT" = 1 ]; then exit 75; fi'
    )
    first = run_wrapper(tmp_path, command=cmd, segment=1)
    run_dir = job_dir(tmp_path) / "run"
    assert first.rc == 75 and not (run_dir / ".lab_success").exists()
    second = run_wrapper(tmp_path, command=cmd, segment=2)
    assert second.rc == 0
    assert (run_dir / ".lab_success").exists() and not (run_dir / ".lab_timed_out").exists()

    recs = segments(tmp_path)
    assert [r["segment"] for r in recs] == [1, 2]
    assert [r["outcome"] for r in recs] == ["paused", "finished"]
    assert recs[1]["exit_code"] == 0
    assert all(set(r) == RECORD_KEYS for r in recs)
    logs = (job_dir(tmp_path) / "logs.txt").read_text()
    assert re.search(r"^== lab segment 1 \(\S+\) ==$", logs, re.M)
    assert re.search(r"^== lab segment 2 \(\S+\) ==$", logs, re.M)
    assert logs.index("== lab segment 1") < logs.index("hello-1") < logs.index(
        "== lab segment 2") < logs.index("hello-2")
    metrics = (run_dir / "metrics.jsonl").read_text().splitlines()
    assert [json.loads(m)["step"] for m in metrics] == [1, 2]
    assert sorted(p.name for p in job_dir(tmp_path).rglob("metrics.jsonl")) == ["metrics.jsonl"]
    out = capfd.readouterr().out
    assert "hello-1" in out and "hello-2" in out  # teed to the pod log too


def test_finished_nonzero_is_finished_with_its_rc(tmp_path: Path) -> None:
    run = run_wrapper(tmp_path, command="exit 3")
    rec = last_segment(tmp_path)
    assert run.rc == 3 and rec["outcome"] == "finished" and rec["exit_code"] == 3
    assert not (job_dir(tmp_path) / "run" / ".lab_success").exists()


@needs_proc
def test_finished_entrypoint_leaves_no_background_process(tmp_path: Path) -> None:
    cmd = 'sleep 600 & echo $! > "$LAB_RUN_DIR/bg.pid"; exit 0'
    started = time.monotonic()
    run = run_wrapper(tmp_path, command=cmd)
    assert run.rc == 0
    assert time.monotonic() - started < 20  # did not wait for the orphan's pipe to close
    bg = int((job_dir(tmp_path) / "run" / "bg.pid").read_text())
    assert wait_dead(bg)


def test_timeout_remaining_kills_and_marks_timed_out(tmp_path: Path) -> None:
    run = run_wrapper(tmp_path, command="sleep 600", timeout_remaining=1)
    rec = last_segment(tmp_path)
    assert run.rc == 124 and rec["outcome"] == "timed_out"
    run_dir = job_dir(tmp_path) / "run"
    assert (run_dir / ".lab_timed_out").exists() and not (run_dir / ".lab_success").exists()
    assert 1 <= rec["run_seconds"] < 30


def test_timeout_escalates_to_sigkill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wrapper, "TIMEOUT_KILL_AFTER_S", 1.0)
    run = run_wrapper(tmp_path, command="trap '' TERM; sleep 600", timeout_remaining=1)
    rec = last_segment(tmp_path)
    assert run.rc == 124 and rec["outcome"] == "timed_out" and rec["exit_code"] == 128 + 9
    assert rec["run_seconds"] < 30


@pytest.mark.parametrize("rc", [0, 75])
def test_cap_hit_is_timed_out_whatever_the_exit_code(tmp_path: Path, rc: int) -> None:
    # Traps the cap's SIGTERM and exits cleanly: still a cap hit, as GNU `timeout` reports it
    # on the SkyPilot backend (124 once it fired).
    run = run_wrapper(tmp_path, command=f"trap 'exit {rc}' TERM; sleep 600 & wait",
                      timeout_remaining=1)
    rec = last_segment(tmp_path)
    assert run.rc == 124 and rec["outcome"] == "timed_out" and rec["exit_code"] == rc
    run_dir = job_dir(tmp_path) / "run"
    assert (run_dir / ".lab_timed_out").exists() and not (run_dir / ".lab_success").exists()


def test_rc0_after_window_stop_is_still_finished(tmp_path: Path) -> None:
    run = run_wrapper(tmp_path, command='while [ ! -f "$LAB_STOP_FILE" ]; do sleep 0.05; done',
                      close_in=6, grace=3)
    rec = last_segment(tmp_path)
    assert run.rc == 0 and rec["outcome"] == "finished"
    assert (job_dir(tmp_path) / "run" / ".lab_success").exists()


def test_no_time_left_is_timed_out_without_running(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    run = run_wrapper(tmp_path, command=f"touch {marker}", timeout_remaining=0)
    assert run.rc == 124 and last_segment(tmp_path)["outcome"] == "timed_out"
    assert not marker.exists()
    assert (job_dir(tmp_path) / "run" / ".lab_timed_out").exists()


def test_resume_flag_set_iff_checkpoint_present(tmp_path: Path) -> None:
    cmd = 'echo "$LAB_RESUME" > "$LAB_RUN_DIR/resume-$LAB_SEGMENT"; exit 75'
    (job_dir(tmp_path) / "checkpoint" / "empty-subdir").mkdir(parents=True)
    run_wrapper(tmp_path, command=cmd, segment=1)
    nested = job_dir(tmp_path) / "checkpoint" / "sub" / "state.bin"
    nested.parent.mkdir(parents=True)
    nested.write_bytes(b"\0" * 10)
    run_wrapper(tmp_path, command=cmd, segment=2)
    run_dir = job_dir(tmp_path) / "run"
    assert (run_dir / "resume-1").read_text().strip() == "0"  # an empty dir is not a checkpoint
    assert (run_dir / "resume-2").read_text().strip() == "1"
    # rc 75 with a non-empty checkpoint/ counts as a save, even though this file predates the
    # entrypoint (only a non-75 exit is judged by the files' mtimes).
    assert last_segment(tmp_path)["saved_checkpoint"] is True
    assert last_segment(tmp_path)["checkpoint_bytes"] == 10


def test_stale_checkpoint_is_not_counted_as_a_save(tmp_path: Path) -> None:
    old = job_dir(tmp_path) / "checkpoint" / "old.bin"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"x")
    past = time.time() - 3600
    os.utime(old, (past, past))
    run = run_wrapper(tmp_path, command="trap '' TERM; sleep 600", close_in=6, grace=3)
    rec = last_segment(tmp_path)
    assert run.rc == 75 and rec["outcome"] == "paused"
    assert rec["saved_checkpoint"] is False and rec["checkpoint_bytes"] == 1


def test_entrypoint_env_cwd_and_uv_sync(tmp_path: Path) -> None:
    jd = job_dir(tmp_path)
    (jd / ".stop-s1").parent.mkdir(parents=True)
    (jd / ".stop-s1").touch()  # stale: must not read as a stop request
    cmd = (
        'out="$LAB_RUN_DIR/env.txt"; '
        'printf "%s\\n" "$PWD" "$LAB_RUN_DIR" "$LAB_CHECKPOINT_DIR" "$LAB_STOP_FILE" '
        '"$LAB_RESUME" "$UV_PROJECT_ENVIRONMENT" "$VIRTUAL_ENV" "${PATH%%:*}" "$HOME" '
        '"$UV_CACHE_DIR" "$UV_LINK_MODE" "$UV_DEFAULT_INDEX" "$(cat marker.txt)" > "$out"; '
        '[ -f "$LAB_STOP_FILE" ] && echo stale-stop >> "$out"; exit 0'
    )
    run = run_wrapper(tmp_path, command=cmd, extra_env={"UV_DEFAULT_INDEX": "https://idx/simple"})
    assert run.rc == 0
    got = (jd / "run" / "env.txt").read_text().splitlines()
    assert got == [
        str(jd / "code"),
        str(jd / "run"),
        str(jd / "checkpoint"),
        str(jd / ".stop-s1"),
        "0",
        str(jd / "venv"),
        str(jd / "venv"),
        str(jd / "venv" / "bin"),
        str(tmp_path / "home"),
        str(tmp_path / "vol" / "uv-cache"),
        "hardlink",
        "https://idx/simple",
        "from-bundle",
    ]
    assert (tmp_path / "home").is_dir()
    assert (tmp_path / "uv.log").read_text().splitlines() == [
        f"{jd / 'code'}|sync --frozen --no-default-groups|{jd / 'venv'}"
    ]


def _git_global(home: Path, tmp_path: Path, *args: str) -> list[str]:
    """``git config --global`` as a pod with ``HOME=home`` reads it (none of this machine's own
    git settings in the way)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(tmp_path / "xdg"))
    out = subprocess.run(["git", "config", "--global", *args], env=env, capture_output=True,
                         text=True, timeout=30)
    return out.stdout.split()


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_setup_trusts_the_volumes_git_repositories_before_uv_sync(tmp_path: Path) -> None:
    """uv keeps a git dependency's checkout in UV_CACHE_DIR, on the shared volume. A volume that
    shows every file as one fixed owner (an EFS access point: uid 1076, while the pod runs as
    1015520000) makes git refuse it as "dubious ownership", so a project with a git dependency
    -- every consumer pins the lab so -- could not sync. `git -c`/GIT_CONFIG_COUNT do not reach
    the `git clone --local` uv runs, so the trust goes in $HOME/.gitconfig, before `uv sync`,
    keeping what the file already holds, and once however many segments run."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[user]\n\tname = someone")  # no final newline
    at_sync = tmp_path / "gitconfig-at-sync"
    run = run_wrapper(tmp_path, command="exit 75",
                      extra_env={"FAKE_UV_GITCONFIG_COPY": str(at_sync)})
    assert run.rc == 75
    assert "directory = *" in at_sync.read_text()  # in place when uv sync ran
    assert _git_global(home, tmp_path, "--get-all", "safe.directory") == ["*"]
    assert _git_global(home, tmp_path, "--get", "user.name") == ["someone"]
    run_wrapper(tmp_path, command="exit 0", segment=2)
    assert _git_global(home, tmp_path, "--get-all", "safe.directory") == ["*"]


def test_job_command_agrees_with_setup_sync_on_default_groups(tmp_path: Path) -> None:
    cmd = 'printf "%s" "$UV_NO_DEFAULT_GROUPS" > "$LAB_RUN_DIR/ndg"; exit 0'
    run = run_wrapper(tmp_path, command=cmd)
    assert run.rc == 0
    assert (job_dir(tmp_path) / "run" / "ndg").read_text() == "true"


def test_no_default_groups_value_is_a_uv_boolean(tmp_path: Path) -> None:
    # The uv in the pinned image rejects 1/0: "error: invalid value '1' for
    # '--no-default-groups' [possible values: true, false]". Only true/false are safe.
    cmd = 'printf "%s" "$UV_NO_DEFAULT_GROUPS" > "$LAB_RUN_DIR/ndg"; exit 0'
    run = run_wrapper(tmp_path, command=cmd)
    assert run.rc == 0
    assert (job_dir(tmp_path) / "run" / "ndg").read_text() in ("true", "false")


def test_job_env_can_override_no_default_groups(tmp_path: Path) -> None:
    cmd = 'printf "%s" "$UV_NO_DEFAULT_GROUPS" > "$LAB_RUN_DIR/ndg"; exit 0'
    run = run_wrapper(tmp_path, command=cmd, extra_env={"UV_NO_DEFAULT_GROUPS": "false"})
    assert run.rc == 0
    assert (job_dir(tmp_path) / "run" / "ndg").read_text() == "false"


def test_code_extracted_once_and_reused(tmp_path: Path) -> None:
    cmd = 'cat marker.txt >> "$LAB_RUN_DIR/seen"; exit 75'
    run_wrapper(tmp_path, command=cmd, segment=1)
    (job_dir(tmp_path) / "code.tar.gz").write_bytes(b"not a tarball any more")
    run = run_wrapper(tmp_path, command=cmd, segment=2)
    assert run.rc == 75
    assert (job_dir(tmp_path) / "run" / "seen").read_text() == "from-bundle\nfrom-bundle\n"
    assert len((tmp_path / "uv.log").read_text().splitlines()) == 2  # synced on every segment


@pytest.mark.parametrize("breakage", ["uv_fails", "corrupt_bundle", "missing_bundle"])
def test_setup_failure_recorded(tmp_path: Path, breakage: str) -> None:
    marker = tmp_path / "ran"
    bundle = job_dir(tmp_path) / "code.tar.gz"
    bundle.parent.mkdir(parents=True)
    if breakage == "corrupt_bundle":
        bundle.write_bytes(b"garbage")
    run = run_wrapper(tmp_path, command=f"touch {marker}", bundle=breakage != "missing_bundle",
                      uv_rc=1 if breakage == "uv_fails" else 0)
    rec = last_segment(tmp_path)
    assert run.rc == 1 and rec["outcome"] == "setup_failed"
    assert rec["entry_started_at"] is None and rec["exit_code"] is None
    assert not marker.exists()
    assert not (job_dir(tmp_path) / "code").exists() or breakage == "uv_fails"
    assert len(segments(tmp_path)) == 1


@pytest.mark.parametrize(
    ("name", "value"),
    [("LAB_WINDOW_CLOSE_AT", "tomorrow"), ("LAB_WINDOW_CLOSE_AT", "2026-12-03T07:00:00"),
     ("LAB_GRACE_S", "ten"), ("LAB_COMMAND", "")],
)
def test_bad_config_is_a_recorded_setup_failure(tmp_path: Path, name: str, value: str) -> None:
    run = run_wrapper(tmp_path, command="exit 0", extra_env={name: value})
    assert run.rc == 1
    assert last_segment(tmp_path)["outcome"] == "setup_failed"


@pytest.mark.parametrize("job_id", ["../../etc", "", "20261202-120000-ZZZZZZ"])
def test_bad_job_id_writes_nothing(tmp_path: Path, job_id: str) -> None:
    before = signal.getsignal(signal.SIGTERM)
    run = run_wrapper(tmp_path, command="exit 0", extra_env={"LAB_JOB_ID": job_id})
    assert run.rc == 1
    assert signal.getsignal(signal.SIGTERM) == before
    assert not list((tmp_path / "vol").rglob("segments.jsonl"))


def test_disk_full_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wrapper, "free_bytes", lambda path: 10 * 2**20)
    run_wrapper(tmp_path, command="exit 75", segment=1)
    monkeypatch.setattr(wrapper, "free_bytes", lambda path: 5 * 2**30)
    run_wrapper(tmp_path, command="exit 75", segment=2)
    assert [r["disk_full"] for r in segments(tmp_path)] == [True, False]


def test_secrets_in_env_never_reach_logs(tmp_path: Path) -> None:
    secret = "s3cr3t-token-value-0123456789"
    run_wrapper(tmp_path, command="exit 0", extra_env={"LAB_OCP_TOKEN": secret})
    assert secret not in (job_dir(tmp_path) / "logs.txt").read_text()


# --- fix round 1 -------------------------------------------------------------------------------


def test_rc0_after_stop_sigterm_is_paused(tmp_path: Path) -> None:
    # Ignores the stop file, then exits 0 on the stop's SIGTERM: likely partial results, so not
    # evidence of completion (R19). The other side - rc 0 after only the stop file - is
    # test_rc0_after_window_stop_is_still_finished.
    run = run_wrapper(tmp_path, command="trap 'exit 0' TERM; sleep 600 & wait",
                      close_in=6, grace=3)
    rec = last_segment(tmp_path)
    assert run.rc == 75 and rec["outcome"] == "paused" and rec["exit_code"] == 0
    assert not (job_dir(tmp_path) / "run" / ".lab_success").exists()
    assert parse(rec["ended_at"]) <= run.close and run.returned_at <= run.close


def test_exit_75_with_empty_checkpoint_is_not_a_save(tmp_path: Path) -> None:
    run = run_wrapper(tmp_path, command="exit 75")
    rec = last_segment(tmp_path)
    assert run.rc == 75 and rec["outcome"] == "paused"
    assert rec["saved_checkpoint"] is False and rec["checkpoint_bytes"] == 0


def test_torn_last_line_does_not_swallow_the_next_record(tmp_path: Path) -> None:
    seg_file = job_dir(tmp_path) / "segments.jsonl"
    seg_file.parent.mkdir(parents=True)
    seg_file.write_text('{"segment": 1, "outcome": "pau')  # ENOSPC mid-append, no newline
    run_wrapper(tmp_path, command="exit 75", segment=2)
    lines = seg_file.read_text().split("\n")
    assert lines[0] == '{"segment": 1, "outcome": "pau' and lines[-1] == ""
    assert len(lines) == 3
    assert json.loads(lines[1])["segment"] == 2


def test_checkpoint_freshness_is_decided_before_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No time at all for the scan: the freshness answer must still come out right.
    monkeypatch.setattr(wrapper, "SCAN_BUDGET_S", 0.0)
    cmd = "trap '' TERM; echo saved > \"$LAB_CHECKPOINT_DIR/x\"; sleep 600"
    run = run_wrapper(tmp_path, command=cmd, close_in=6, grace=3)
    rec = last_segment(tmp_path)
    assert run.rc == 75 and rec["outcome"] == "paused" and rec["saved_checkpoint"] is True


def test_undecided_checkpoint_freshness_counts_as_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A tree too slow to scan in time must not produce a false "unsaved" (that would push a
    # healthy job toward the runaway guard); the log says the answer was not decided.
    monkeypatch.setattr(wrapper, "SCAN_BUDGET_S", 0.0)
    ck = job_dir(tmp_path) / "checkpoint"
    ck.mkdir(parents=True)
    past = time.time() - 3600
    for name in ("a", "b"):
        (ck / name).write_bytes(b"x")
        os.utime(ck / name, (past, past))
    run = run_wrapper(tmp_path, command="exit 1")
    rec = last_segment(tmp_path)
    assert run.rc == 1 and rec["outcome"] == "finished" and rec["saved_checkpoint"] is True
    assert "undecided" in (job_dir(tmp_path) / "logs.txt").read_text()


@needs_proc
def test_error_mid_supervision_is_not_a_start_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_pump = wrapper._Segment._pump
    calls: list[int] = []

    def flaky_pump(self: Any, child: Any, wait: float) -> None:
        if self.entry_started_at is not None:
            calls.append(1)
            if len(calls) >= 3:
                raise OSError("boom")
        real_pump(self, child, wait)

    monkeypatch.setattr(wrapper._Segment, "_pump", flaky_pump)
    cmd = ('sleep 600 & echo $! > "$LAB_RUN_DIR/bg.pid"; echo $$ > "$LAB_RUN_DIR/pid"; wait')
    run = run_wrapper(tmp_path, command=cmd)
    rec = last_segment(tmp_path)
    assert run.rc == 1 and rec["outcome"] == "setup_failed"
    assert rec["entry_started_at"] is not None  # it did start
    logs = (job_dir(tmp_path) / "logs.txt").read_text()
    assert "internal error" in logs and "cannot start the entrypoint" not in logs
    for name in ("pid", "bg.pid"):  # and nothing of it survived the error
        assert wait_dead(int((job_dir(tmp_path) / "run" / name).read_text()))


def test_sigterm_handler_installed_before_anything_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[object] = []
    real_identity = wrapper._identity

    def spy(env: Any) -> Any:
        seen.append(signal.getsignal(signal.SIGTERM))
        return real_identity(env)

    monkeypatch.setattr(wrapper, "_identity", spy)
    before = signal.getsignal(signal.SIGTERM)
    run_wrapper(tmp_path, command="exit 0")
    assert seen and seen[0] not in (signal.SIG_DFL, signal.SIG_IGN, None, before)
    assert signal.getsignal(signal.SIGTERM) == before


# --- the helpers and the wrapper speak the same contract ----------------------------------------


def test_lab_experiment_helpers_cooperate_with_wrapper(tmp_path: Path) -> None:
    ep = (
        "import time\n"
        "from lab.experiment import checkpoint_dir, exit_paused, is_resume, stop_requested\n"
        "ck = checkpoint_dir()\n"
        "assert not is_resume()\n"
        "while not stop_requested():\n"
        "    time.sleep(0.05)\n"
        "(ck / 'state.txt').write_text('step=5')\n"
        "exit_paused()\n"
    )
    run = run_wrapper(tmp_path, command=f"{sys.executable} ep.py", close_in=6, grace=3,
                      files={"ep.py": ep})
    rec = last_segment(tmp_path)
    assert run.rc == 75 and rec["outcome"] == "paused" and rec["saved_checkpoint"] is True
    assert (job_dir(tmp_path) / "checkpoint" / "state.txt").read_text() == "step=5"
    assert parse(rec["ended_at"]) <= run.close and run.returned_at <= run.close


def test_constants_match_the_lab() -> None:
    assert wrapper.PAUSED_EXIT_CODE == experiment.PAUSED_EXIT_CODE
    assert wrapper.SUCCESS_SENTINEL == skypilot.SUCCESS_SENTINEL
    assert wrapper.TIMEOUT_SENTINEL == skypilot.TIMEOUT_SENTINEL
    assert skypilot._JOB_ID_PATTERN in wrapper.JOB_ID_RE.pattern


def test_wrapper_imports_only_stdlib() -> None:
    tree = ast.parse(Path(wrapper.__file__).read_text())
    mods = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)} | {
        n.module.split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and n.module
    }
    assert mods <= sys.stdlib_module_names


# --- the record must be visible to the controller (F2) ------------------------------------------


def test_segments_file_precreated_at_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On an NFS-like volume a lookup of a missing file is cached as "no such file" for up to a
    minute; the controller reads segments.jsonl every tick, so the wrapper creates it (empty)
    first thing -- before setup -- and the record appended at the end is a change to a file the
    controller already sees, not a new name it has cached as absent."""
    seen: list[tuple[bool, int]] = []
    real_setup = wrapper._Segment._setup

    def spy(self: Any) -> bool:
        path = self.job_dir / "segments.jsonl"
        seen.append((path.is_file(), path.stat().st_size if path.exists() else -1))
        return bool(real_setup(self))

    monkeypatch.setattr(wrapper._Segment, "_setup", spy)
    assert not (job_dir(tmp_path) / "segments.jsonl").exists()
    run = run_wrapper(tmp_path, command="exit 0")
    assert run.rc == 0 and seen == [(True, 0)]  # there, and empty, before setup began
    assert [r["outcome"] for r in segments(tmp_path)] == ["finished"]

    # It is created whatever happens next, even when the config is unusable...
    other = tmp_path / "other"
    run_wrapper(other, command="exit 0", extra_env={"LAB_GRACE_S": "ten"})
    assert last_segment(other)["outcome"] == "setup_failed"
    # ...and never truncates what earlier segments recorded.
    run_wrapper(tmp_path, command="exit 0", segment=2)
    assert [r["segment"] for r in segments(tmp_path)] == [1, 2]


@pytest.mark.parametrize("command", ["exit 0", "printf 'no newline at the end'; exit 75"])
def test_record_also_printed_to_stdout(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], command: str
) -> None:
    """The pod log carries the record too: the controller's fallback when the volume does not
    show it in time. One line, the exact JSON line written to segments.jsonl."""
    run_wrapper(tmp_path, command=command)
    out = capfd.readouterr().out.splitlines()
    printed = [line for line in out if line.startswith("[lab-wrapper] record: ")]
    [file_line] = (job_dir(tmp_path) / "segments.jsonl").read_text().splitlines()
    assert printed == [f"[lab-wrapper] record: {file_line}"]
    assert json.loads(file_line)["segment"] == 1
    assert not any("record:" in line for line in
                   (job_dir(tmp_path) / "logs.txt").read_text().splitlines())  # pod log only


# ------------------------------------------------------------------------------ F12: OOM kills


def _oom_counter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: int | None) -> Path:
    """A stand-in for the container's cgroup v2 ``memory.events`` (``None``: it does not exist,
    as on a node that exposes no cgroup counters)."""
    events = tmp_path / "memory.events"
    if start is not None:
        events.write_text(f"low 0\nhigh 0\nmax 4\noom {start}\noom_kill {start}\n")
    monkeypatch.setattr(wrapper, "OOM_EVENT_FILES", (str(events), str(tmp_path / "nope")))
    return events


def test_an_entrypoint_killed_by_the_oom_killer_is_recorded_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F12 item 3: where the kernel kills only the entrypoint (cgroup v1, or no oom.group), the
    wrapper sees SIGKILL (exit 137) and the cgroup's own ``oom_kill`` counter went up since the
    segment started: the record says ``oom_killed: true``, and the controller says "out of
    memory" instead of "exit code 137"."""
    events = _oom_counter(tmp_path, monkeypatch, 2)
    run = run_wrapper(tmp_path, command=f"printf 'oom 3\\noom_kill 3\\n' > {events}; kill -KILL $$")
    rec = last_segment(tmp_path)
    assert rec["outcome"] == "finished" and rec["exit_code"] == 137 and run.rc != 0
    assert rec["oom_killed"] is True


@pytest.mark.parametrize("start", [None, 3], ids=["no-counter", "counter-unchanged"])
def test_a_sigkill_without_the_cgroups_evidence_is_never_called_oom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: int | None
) -> None:
    """No evidence, no claim: an unreadable counter, or one that did not move (someone else's
    SIGKILL), leaves ``oom_killed`` false -- the job reads "exit code 137" as before."""
    _oom_counter(tmp_path, monkeypatch, start)
    run_wrapper(tmp_path, command="kill -KILL $$")
    rec = last_segment(tmp_path)
    assert rec["exit_code"] == 137 and rec["oom_killed"] is False


def test_the_cgroup_v1_counter_is_read_too(tmp_path: Path) -> None:
    v1 = tmp_path / "memory.oom_control"
    v1.write_text("oom_kill_disable 0\nunder_oom 0\noom_kill 5\n")
    assert wrapper.oom_kills((str(tmp_path / "absent"), str(v1))) == 5
    (tmp_path / "garbled").write_text("oom_kill many\n")
    assert wrapper.oom_kills((str(tmp_path / "garbled"),)) is None
    assert wrapper.oom_kills(()) is None
    (tmp_path / "binary").write_bytes(b"oom_kill \xff\xfe\n")
    assert wrapper.oom_kills((str(tmp_path / "binary"),)) is None  # invalid UTF-8: no claim
    assert wrapper.oom_kills((str(tmp_path / "binary"), str(v1))) == 5  # falls to the next


def test_a_kill_by_the_wrappers_own_stop_is_never_called_oom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F12 item 4: the stop first. The wrapper's own SIGKILL at a close is a pause, whatever the
    counter did meanwhile."""
    events = _oom_counter(tmp_path, monkeypatch, 0)
    run_wrapper(tmp_path, command=f"trap '' TERM; printf 'oom_kill 1\\n' > {events}; sleep 30",
                close_in=4, grace=3)
    rec = last_segment(tmp_path)
    assert rec["outcome"] == "paused" and rec["oom_killed"] is False
