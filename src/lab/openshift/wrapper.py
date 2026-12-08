"""Pod wrapper: the entry process of every OpenShift run segment.

Each segment is a Kubernetes Job whose one container runs ``python /lab-wrapper/wrapper.py`` (this
file, mounted from ConfigMap ``lab-wrapper``) with the image's own Python. It runs *before* the
project's environment exists, so it imports **only the standard library** (a test enforces it).
It needs **Python >= 3.12** (``tarfile``'s ``filter="data"``), which the default image provides.
Everything it needs arrives in the environment the Job renders; see :func:`main`.

Under ``$LAB_DATA/jobs/<job_id>/`` (the shared volume) it:

1. **Sets up:** extracts ``code.tar.gz`` into ``code/`` once (into a scratch directory renamed
   into place, so a pod killed mid-extract never leaves a half tree that later segments trust),
   then runs ``uv sync --frozen --no-default-groups`` into ``venv/`` on every segment (a no-op
   once synced; the uv cache is shared, and on the same volume, so the venv hardlinks from it),
   after adding :data:`GIT_TRUST` to ``$HOME/.gitconfig`` so git accepts the cache's checkouts.
   The controller removes ``code/`` and ``venv/`` once the job has finished.
2. **Runs** ``bash -c "$LAB_COMMAND"`` in its own session with cwd ``code/``, teeing its output to
   ``logs.txt`` (appended, under a ``== lab segment N (<iso>) ==`` banner) and to stdout (the pod
   log). The entrypoint sees ``LAB_RUN_DIR`` (``run/``, shared by all segments),
   ``LAB_CHECKPOINT_DIR``, ``LAB_STOP_FILE`` (``.stop-s<N>``) and ``LAB_RESUME`` ("1" iff
   ``checkpoint/`` holds a file).
3. **Records** exactly one JSON line in ``segments.jsonl`` (fsynced) and exits with the outcome's
   code: ``finished`` → the entrypoint's rc, ``paused`` → 75, ``timed_out`` → 124,
   ``setup_failed`` → 1. A finished rc 0 also leaves ``run/.lab_success``, a timeout
   ``run/.lab_timed_out``. The only path with no record is an environment that names no job
   directory to write it in (exit 1, reason on stderr). The same line is also printed to stdout
   (the pod log; not ``logs.txt``) as ``[lab-wrapper] record: <the JSON line>``
   (:data:`RECORD_LOG_PREFIX`): the controller's fallback when the volume does not show the
   file's copy in time.

**The record must be visible to the controller.** On an NFS-like volume (EFS, CephFS) the
controller's client caches a lookup of a *missing* file as "no such file" for up to a minute, and
the controller reads ``segments.jsonl`` every tick. So the wrapper creates it (empty) first thing,
before setup: the record appended at the end is then a change to a file the controller already
sees, not a new name it may still have cached as absent. That only helps a segment that outlives
the NFS client's attribute cache (the controller must have looked the file up again after the
cached "no such file" expired); a shorter one can end before the file is visible at all. What
covers those is the controller's grace for the record (``RECORD_GRACE_S``, 120 s, re-read every
tick) and then the copy of the record in the pod log.

**The window.** A job may hold GPUs only inside the researcher's windows; other people use them
outside, so a segment still holding GPUs after its window closes is the worst failure this backend
has. The wrapper is one of three independent layers that end a segment by the close (the others:
the controller deletes the Job at ``close - grace``, and the Job's ``activeDeadlineSeconds``), and
it does its part with no help from them:

* the **stop begins** at ``close - grace`` or on SIGTERM, whichever is first, by touching the stop
  file (what ``lab.experiment.stop_requested`` reads) so a cooperative entrypoint saves and exits;
* ``stop_end = min(close, sigterm_at + grace)``, because after a SIGTERM the kubelet kills the pod
  at ``sigterm_at + terminationGracePeriodSeconds``;
* the entrypoint's whole process group gets SIGTERM at ``stop_end - 30s`` and SIGKILL at
  ``stop_end - 10s`` (scaled down when the grace is too short for those offsets, see
  :func:`stop_signal_times`), and the record is written and the wrapper gone before ``stop_end``.
  An rc 0 after the stop's SIGTERM is not evidence of completion (the results are likely
  partial), so that segment is ``paused``; an rc 0 after only the stop file is ``finished``.
  Setup's ``uv sync`` is held to the same schedule, and a stop that has begun means the
  entrypoint is never started. Only the extraction of the (small) code bundle is unbounded.

The **run-time cap** (``$LAB_TIMEOUT_REMAINING_S``, absent = no cap) counts from the entrypoint's
start, like the SkyPilot backend's on-box ``timeout``: SIGTERM to the group at the cap, SIGKILL
:data:`TIMEOUT_KILL_AFTER_S` later. Once it has fired the segment is ``timed_out`` whatever the
entrypoint exits with, as ``timeout`` reports 124 there.

No threads: the main loop waits on the child's output pipe for at most :data:`POLL_S` (less when a
deadline is nearer), so ``proc.poll()`` and every deadline are checked at least that often. The
SIGTERM handler, installed first thing in :func:`main`, only sets a flag. Whatever way the
entrypoint ends, its process group is
SIGKILLed before the record is written, so nothing it started outlives the segment.

The wrapper never echoes its environment: it carries the job's secrets (FR-J1).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import FrameType

PAUSED_EXIT_CODE = 75  # == lab.experiment.PAUSED_EXIT_CODE
TIMEOUT_EXIT_CODE = 124
SETUP_FAILED_EXIT_CODE = 1
# The same names as lab.backends.skypilot.SUCCESS_SENTINEL / TIMEOUT_SENTINEL, duplicated because
# this file imports only the standard library (a test pins that they agree).
SUCCESS_SENTINEL = ".lab_success"
TIMEOUT_SENTINEL = ".lab_timed_out"
# lab.backends.skypilot._JOB_ID_PATTERN. The id becomes a path, so nothing else is accepted.
JOB_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")

FINISHED = "finished"
PAUSED = "paused"
TIMED_OUT = "timed_out"
SETUP_FAILED = "setup_failed"

DEFAULT_GRACE_S = 600
POLL_S = 0.5
TERM_BEFORE_END_S = 30.0
KILL_BEFORE_END_S = 10.0
MIN_KILL_BEFORE_END_S = 1.0
TIMEOUT_KILL_AFTER_S = 30.0
# After a SIGKILL a process can still be stuck in the kernel (uninterruptible I/O). Waiting for it
# past this point would risk the record missing the close, so the wrapper leaves it behind.
ABANDON_AFTER_KILL_S = 5.0
DISK_FULL_BELOW_BYTES = 1 << 30
# A file written in the same second the entrypoint started can carry an earlier mtime on a
# filesystem with whole-second timestamps.
MTIME_SLACK_S = 1.0
SCAN_BUDGET_S = 10.0
#: What setup adds to ``$HOME/.gitconfig`` before ``uv sync``: uv keeps a git dependency's
#: checkout in ``UV_CACHE_DIR``, on the volume, and a volume that shows every file as one fixed
#: owner (an EFS access point) makes git refuse it as "dubious ownership" -- a project pinning
#: the lab by ``git+https`` could not sync. A file, since git drops ``GIT_CONFIG_COUNT``/``-c``
#: for the ``git clone --local`` uv runs; global, so an image's ``/etc/gitconfig`` still applies.
#: The volume is this namespace's, written only by its pods. The controller's command does the
#: same (``lab.openshift.objects.trust_volume_repos``).
GIT_TRUST = "[safe]\n\tdirectory = *\n"
LOG_PREFIX = "[lab-wrapper]"
#: The pod-log copy of the segment record: this prefix, then the exact JSON line.
RECORD_LOG_PREFIX = f"{LOG_PREFIX} record: "
RECORDS_FILE = "segments.jsonl"


def stop_signal_times(stop_begin: float, stop_end: float) -> tuple[float, float]:
    """When to SIGTERM and SIGKILL the entrypoint's group during a stop that began at
    ``stop_begin`` and must be over by ``stop_end``.

    Normally ``stop_end - 30s`` and ``stop_end - 10s``. A shorter stop scales both down
    (SIGTERM half-way, SIGKILL in the last third) so the entrypoint still gets time to save; the
    SIGKILL is never later than ``stop_end - 1s`` and neither signal is ever sent before the stop
    began (with under a second left, both go at once).
    """
    span = max(0.0, stop_end - stop_begin)
    kill_before = min(KILL_BEFORE_END_S, max(MIN_KILL_BEFORE_END_S, span / 3))
    term_before = min(TERM_BEFORE_END_S, max(kill_before, span / 2))
    return max(stop_begin, stop_end - term_before), max(stop_begin, stop_end - kill_before)


def free_bytes(path: Path) -> int | None:
    """Bytes available to an unprivileged writer on ``path``'s filesystem, ``None`` if unknown."""
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    return st.f_bavail * st.f_frsize


class _SigtermFlag:
    """What the SIGTERM handler sets, and the only thing it does."""

    def __init__(self) -> None:
        self.pending = False

    def set(self, signum: int, frame: FrameType | None) -> None:
        self.pending = True


class ConfigError(ValueError):
    """The pod environment is unusable: a bug in how the Job was rendered, not in the job."""


@dataclass(frozen=True)
class Config:
    close_at: float
    grace_s: float
    timeout_remaining_s: float | None
    command: str


def _int_env(env: Mapping[str, str], name: str, default: int | None = None) -> int:
    raw = env.get(name, "").strip()
    if not raw and default is not None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} is not an integer: {raw!r}") from None


def _identity(env: Mapping[str, str]) -> tuple[Path, int]:
    job_id = env.get("LAB_JOB_ID", "")
    if not JOB_ID_RE.fullmatch(job_id):
        raise ConfigError(f"LAB_JOB_ID is not a lab job id: {job_id!r}")
    data = env.get("LAB_DATA", "")
    if not os.path.isabs(data):
        raise ConfigError(f"LAB_DATA is not an absolute path: {data!r}")
    segment = _int_env(env, "LAB_SEGMENT")
    if segment < 1:
        raise ConfigError(f"LAB_SEGMENT must be >= 1, got {segment}")
    return Path(data) / "jobs" / job_id, segment


def _config(env: Mapping[str, str]) -> Config:
    raw = env.get("LAB_WINDOW_CLOSE_AT", "")
    try:
        close = datetime.fromisoformat(raw)
    except ValueError:
        raise ConfigError(f"LAB_WINDOW_CLOSE_AT is not an ISO-8601 datetime: {raw!r}") from None
    if close.utcoffset() is None:
        # Fail closed: guessing the zone could hold GPUs for hours past the real close.
        raise ConfigError(f"LAB_WINDOW_CLOSE_AT has no UTC offset: {raw!r}")
    grace = _int_env(env, "LAB_GRACE_S", DEFAULT_GRACE_S)
    if grace < 0:
        raise ConfigError(f"LAB_GRACE_S must be >= 0, got {grace}")
    timeout: float | None = None
    if env.get("LAB_TIMEOUT_REMAINING_S", "").strip():
        timeout = float(_int_env(env, "LAB_TIMEOUT_REMAINING_S"))
    command = env.get("LAB_COMMAND", "")
    if not command.strip():
        raise ConfigError("LAB_COMMAND is empty")
    return Config(close.timestamp(), float(grace), timeout, command)


def _iso(t: float, timespec: str = "auto") -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec=timespec)


#: The container's cgroup OOM-kill counters: cgroup v2 ``memory.events``, then cgroup v1's
#: ``memory.oom_control`` (whose ``oom_kill`` line newer kernels add). Read in this order.
OOM_EVENT_FILES: tuple[str, ...] = (
    "/sys/fs/cgroup/memory.events",
    "/sys/fs/cgroup/memory/memory.oom_control",
)
#: A shell-style status of a process killed by SIGKILL (what the OOM killer sends).
SIGKILL_STATUS = 128 + int(signal.SIGKILL)


def oom_kills(paths: tuple[str, ...]) -> int | None:
    """The cgroup's ``oom_kill`` counter from the first of ``paths`` that has one; ``None`` when
    none can be read or parsed -- and then no OOM kill is ever claimed (F12)."""
    for path in paths:
        try:
            text = Path(path).read_text()
        except (OSError, ValueError):  # incl. UnicodeDecodeError: never crash on a cgroup file
            continue
        for line in text.splitlines():
            key, _, value = line.partition(" ")
            if key == "oom_kill":
                try:
                    return int(value.strip())
                except ValueError:
                    return None
    return None


def _normalize_rc(rc: int) -> int:
    """A shell-style status: killed by signal N reads as 128+N (Popen reports -N)."""
    return 128 - rc if rc < 0 else rc


def _killpg(pgid: int, sig: signal.Signals) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass  # the group is already gone


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _holds_a_file(root: Path) -> bool:
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            if os.path.isfile(os.path.join(dirpath, name)):
                return True
    return False


@dataclass
class _Child:
    proc: subprocess.Popen[bytes]
    fd: int | None
    term_sent: bool = False
    killed_at: float | None = None

    def close_pipe(self) -> None:
        if self.fd is None:
            return
        self.fd = None
        if self.proc.stdout is not None:
            try:
                self.proc.stdout.close()
            except OSError:
                pass


class _Segment:
    """One run of the wrapper: a single segment of one lab job."""

    def __init__(
        self,
        job_dir: Path,
        segment: int,
        env: Mapping[str, str],
        clock: Callable[[], float],
        sigterm: _SigtermFlag,
    ) -> None:
        self.job_dir = job_dir
        self.segment = segment
        self.env = dict(env)
        self.clock = clock
        self.code_dir = job_dir / "code"
        self.venv_dir = job_dir / "venv"
        self.run_dir = job_dir / "run"
        self.checkpoint_dir = job_dir / "checkpoint"
        self.stop_file = job_dir / f".stop-s{segment}"
        self.started_at = clock()
        self.close_at = math.inf
        self.grace_s = 0.0
        self.entry_started_at: float | None = None
        self.entry_ended_at: float | None = None
        self.outcome: str | None = None
        self.exit_code: int | None = None
        self.paused_with_save = False  # exited 75 with a non-empty checkpoint/
        self.oom_killed = False  # SIGKILLed by the kernel's OOM killer, by the cgroup's count
        self.sigterm = sigterm
        self.sigterm_at: float | None = None
        self.stop_begun_at: float | None = None
        self.stop_signalled = False  # the stop's SIGTERM (or SIGKILL) went to the group
        self.stop_end = math.inf
        self.timeout_at: float | None = None
        self.timeout_fired = False
        self.child: _Child | None = None
        self.log_fd: int | None = None
        self.recorded = False

    # --- lifecycle --------------------------------------------------------------------------

    def run(self) -> int:
        try:
            self._open_log()
            self._create_records_file()
            self._emit(f"== lab segment {self.segment} ({_iso(self.started_at, 'seconds')}) ==\n")
            try:
                self._phases()
            except Exception as exc:  # a wrapper bug must still end in exactly one record
                self._note(f"internal error: {type(exc).__name__}: {exc}")
            finally:
                self._end_child()  # nothing the entrypoint started outlives the wrapper
                self._finish()
            return self._wrapper_exit_code()
        finally:
            self._close_log()

    def _phases(self) -> None:
        try:
            cfg = _config(self.env)
        except ConfigError as exc:
            self._note(f"setup failed: {exc}")
            self.outcome = SETUP_FAILED
            return
        self.close_at, self.grace_s = cfg.close_at, cfg.grace_s
        self.stop_end = cfg.close_at
        self._clear_stale()
        if cfg.timeout_remaining_s is not None and cfg.timeout_remaining_s <= 0:
            self._note("no run time left under the job's cap; not starting")
            self.outcome = TIMED_OUT
            return
        if self._check_stop():
            self._note("the stop has already begun; not starting")
            self.outcome = PAUSED
            return
        if not self._setup():
            return
        if self._check_stop():
            self._note("the stop began during setup; not starting the entrypoint")
            self.outcome = PAUSED
            return
        self._run_entrypoint(cfg)

    def _create_records_file(self) -> None:
        """``segments.jsonl``, empty if it is new and untouched if not (see the module docstring:
        the controller must never be left with a cached "no such file" when the record lands)."""
        try:
            os.close(os.open(self.job_dir / RECORDS_FILE, os.O_WRONLY | os.O_APPEND | os.O_CREAT,
                             0o644))
        except OSError as exc:
            self._note(f"could not create {RECORDS_FILE}: {exc}")

    def _clear_stale(self) -> None:
        """This segment's stop file and the terminal sentinels describe some earlier run."""
        for path in (self.stop_file, self.run_dir / SUCCESS_SENTINEL,
                     self.run_dir / TIMEOUT_SENTINEL):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                self._note(f"could not remove stale {path.name}: {exc}")

    def _trust_volume_repos(self, config: Path) -> None:
        """Add :data:`GIT_TRUST` to ``config`` unless it is there, keeping what the file holds.
        A failure is a note, never a setup failure: only a project with a git dependency needs
        it, and git's own error then says why."""
        try:
            text = config.read_text() if config.exists() else ""
            if GIT_TRUST not in text:
                with config.open("a") as f:
                    f.write(("\n" if text and not text.endswith("\n") else "") + GIT_TRUST)
        except (OSError, ValueError) as exc:  # ValueError: a file that is not UTF-8
            self._note(f"could not trust the volume's git repositories in {config} ({exc}); "
                       "continuing")

    def _setup(self) -> bool:
        home = self.env.get("HOME")
        if home:
            try:
                Path(home).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                self._note(f"HOME is not creatable ({exc}); continuing")
            else:
                self._trust_volume_repos(Path(home) / ".gitconfig")
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
            if not self.code_dir.is_dir():
                self._extract()
        except (OSError, tarfile.TarError) as exc:
            self._note(f"setup failed: cannot unpack code.tar.gz: {exc}")
            self.outcome = SETUP_FAILED
            return False
        try:
            child = self._spawn(["uv", "sync", "--frozen", "--no-default-groups"], self._uv_env())
        except OSError as exc:
            self._note(f"setup failed: cannot run uv: {exc}")
            self.outcome = SETUP_FAILED
            return False
        rc, _ = self._wait(child)
        if rc == 0:
            return True
        if self.stop_begun_at is not None:
            self._note(f"uv sync ended by the stop (exit {rc})")
            self.outcome = PAUSED
        else:
            self._note(f"setup failed: uv sync exited {rc}")
            self.outcome = SETUP_FAILED
        return False

    def _extract(self) -> None:
        scratch = self.job_dir / f"code.partial-s{self.segment}"
        shutil.rmtree(scratch, ignore_errors=True)
        try:
            with tarfile.open(self.job_dir / "code.tar.gz") as tar:
                tar.extractall(scratch, filter="data")
            os.rename(scratch, self.code_dir)
        except BaseException:
            shutil.rmtree(scratch, ignore_errors=True)
            raise

    def _run_entrypoint(self, cfg: Config) -> None:
        env = self._entry_env(resume=_holds_a_file(self.checkpoint_dir))
        oom_before = oom_kills(OOM_EVENT_FILES)
        self.entry_started_at = self.clock()
        if cfg.timeout_remaining_s is not None:
            self.timeout_at = self.entry_started_at + cfg.timeout_remaining_s
        try:
            child = self._spawn(["bash", "-c", cfg.command], env)
        except OSError as exc:  # only a failure to spawn: an error later is an internal error
            self.entry_started_at = None
            self._note(f"setup failed: cannot start the entrypoint: {exc}")
            self.outcome = SETUP_FAILED
            return
        rc, self.entry_ended_at = self._wait(child)
        self.exit_code = rc
        if (rc == SIGKILL_STATUS and child.killed_at is None and not self.timeout_fired
                and self.stop_begun_at is None and oom_before is not None):
            # A SIGKILL we did not send, and the cgroup counted an OOM kill since the start:
            # the kernel's OOM killer. No counter, no claim.
            after = oom_kills(OOM_EVENT_FILES)
            self.oom_killed = after is not None and after > oom_before
            if self.oom_killed:
                self._note("the entrypoint was killed by the kernel's OOM killer (out of "
                           "memory at its limit)")
        if self.timeout_fired:
            # A cap hit is a cap hit whatever the entrypoint exited with, as on the SkyPilot
            # backend, where GNU `timeout` exits 124 once it fired.
            self.outcome = TIMED_OUT
        elif rc == 0 and not self.stop_signalled:
            # An rc 0 after only the stop file is a finished run; after the stop's SIGTERM it is
            # likely partial results, and falls through to paused below.
            self.outcome = FINISHED
        elif rc == PAUSED_EXIT_CODE:
            # "I saved" is believed only when there is something saved.
            self.outcome, self.paused_with_save = PAUSED, _holds_a_file(self.checkpoint_dir)
        elif self.stop_begun_at is not None:
            self.outcome = PAUSED
        else:
            self.outcome = FINISHED

    def _uv_env(self) -> dict[str, str]:
        env = dict(self.env)
        env["UV_PROJECT_ENVIRONMENT"] = str(self.venv_dir)
        env["VIRTUAL_ENV"] = str(self.venv_dir)
        return env

    def _entry_env(self, *, resume: bool) -> dict[str, str]:
        env = self._uv_env()
        env["PATH"] = f"{self.venv_dir / 'bin'}{os.pathsep}{env.get('PATH') or os.defpath}"
        env["LAB_RUN_DIR"] = str(self.run_dir)
        env["LAB_CHECKPOINT_DIR"] = str(self.checkpoint_dir)
        env["LAB_STOP_FILE"] = str(self.stop_file)
        env["LAB_RESUME"] = "1" if resume else "0"
        # A block-buffered Python loses its last lines to the SIGKILL at a window close.
        env.setdefault("PYTHONUNBUFFERED", "1")
        # The setup sync excluded the default groups; a job's `uv run` must agree, or it
        # uninstalls and reinstalls them every segment. A value already set wins, and so does the
        # job command's own (`UV_NO_DEFAULT_GROUPS=false uv run ...`, `uv run --group dev ...`).
        # The uv in the pinned image accepts only `true`/`false` (`1`/`0` fail: "invalid value '1'
        # for '--no-default-groups'").
        env.setdefault("UV_NO_DEFAULT_GROUPS", "true")
        return env

    # --- supervision --------------------------------------------------------------------------

    def _spawn(self, argv: list[str], env: dict[str, str]) -> _Child:
        """Start ``argv`` in its own session (its own process group). Raises ``OSError`` only
        when it cannot be started."""
        proc = subprocess.Popen(
            argv, cwd=self.code_dir, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, start_new_session=True,
        )
        assert proc.stdout is not None
        self.child = child = _Child(proc, proc.stdout.fileno())
        return child

    def _wait(self, child: _Child) -> tuple[int | None, float]:
        """Supervise ``child`` under the stop and timeout deadlines, then end its group. Returns
        its shell-style exit status (``None`` if it would not die) and when its end was seen."""
        try:
            rc = self._supervise(child)
            return rc, self.clock()
        finally:
            self._end_child()

    def _supervise(self, child: _Child) -> int | None:
        while True:
            now = self.clock()
            rc = child.proc.poll()
            if rc is not None:
                return _normalize_rc(rc)
            if child.killed_at is not None and now >= self._abandon_at(child.killed_at):
                self._note("the process did not exit after SIGKILL; leaving it behind")
                return None
            self._check_stop(now)
            wake = [now + POLL_S]
            if self.stop_begun_at is not None:
                term_at, kill_at = stop_signal_times(self.stop_begun_at, self.stop_end)
                if now >= term_at:
                    self.stop_signalled = True
                    self._signal(child, signal.SIGTERM, "the stop's deadline is near")
                if now >= kill_at:
                    self.stop_signalled = True
                    self._signal(child, signal.SIGKILL, "the stop's deadline is near")
                wake += [term_at, kill_at]
            else:
                wake.append(self._stop_due())
            if self.timeout_at is not None:
                kill_after = self.timeout_at + TIMEOUT_KILL_AFTER_S
                if now >= self.timeout_at:
                    self.timeout_fired = True
                    self._signal(child, signal.SIGTERM, "the job's run-time cap is reached")
                if now >= kill_after:
                    self._signal(child, signal.SIGKILL, "the job's run-time cap is reached")
                wake += [self.timeout_at, kill_after]
            if child.killed_at is not None:
                wake.append(self._abandon_at(child.killed_at))
            self._pump(child, max(0.001, min(w for w in wake if w > now) - now))

    def _abandon_at(self, killed_at: float) -> float:
        give_up = killed_at + ABANDON_AFTER_KILL_S
        if self.stop_begun_at is not None:  # half of what is left, so the record still makes it
            give_up = min(give_up, (killed_at + self.stop_end) / 2)
        return max(killed_at + 0.1, give_up)

    def _signal(self, child: _Child, sig: signal.Signals, why: str) -> None:
        if sig == signal.SIGTERM:
            if child.term_sent:
                return
            child.term_sent = True
        else:
            if child.killed_at is not None:
                return
            child.killed_at = self.clock()
        self._note(f"sending {sig.name} to the process group: {why}")
        _killpg(child.proc.pid, sig)

    def _stop_due(self) -> float:
        due = self.close_at - self.grace_s
        return due if self.sigterm_at is None else min(due, self.sigterm_at)

    def _check_stop(self, now: float | None = None) -> bool:
        """Notice a SIGTERM and begin the stop once it is due. True once the stop has begun."""
        now = self.clock() if now is None else now
        if self.sigterm.pending and self.sigterm_at is None:
            # The flag can have waited up to one poll; assume the earliest it could have come.
            self.sigterm_at = now - POLL_S
            self.stop_end = min(self.stop_end, self.sigterm_at + self.grace_s)
            self._note("SIGTERM received")
        if self.stop_begun_at is None and now >= self._stop_due():
            self.stop_begun_at = now
            try:
                self.stop_file.touch()
            except OSError as exc:
                self._note(f"could not touch the stop file: {exc}")
            self._note(f"stop requested; the entrypoint must be gone by {_iso(self.stop_end)}")
        return self.stop_begun_at is not None

    def _pump(self, child: _Child, wait: float) -> None:
        """Wait up to ``wait`` seconds for output and tee one chunk of it."""
        if child.fd is None:
            time.sleep(wait)
            return
        ready, _, _ = select.select([child.fd], [], [], wait)
        if not ready:
            return
        try:
            data = os.read(child.fd, 65536)
        except OSError:
            data = b""
        if data:
            self._emit_bytes(data)
        else:
            child.close_pipe()

    def _budget(self, want: float) -> float:
        """At most ``want`` seconds, and never more than a quarter of what is left of the stop."""
        return max(0.0, min(want, (self.stop_end - self.clock()) / 4))

    def _drain(self, child: _Child, budget: float) -> None:
        end = time.monotonic() + budget
        while child.fd is not None:
            left = end - time.monotonic()
            if left <= 0:
                return
            self._pump(child, left)

    def _end_child(self) -> None:
        """Tee what is left of the child's output and SIGKILL its group (a background process it
        started may still hold the pipe, or a GPU). Idempotent."""
        child, self.child = self.child, None
        if child is None:
            return
        try:
            self._drain(child, self._budget(0.2))
        except Exception as exc:
            self._note(f"cleanup error: {type(exc).__name__}: {exc}")
        finally:
            _killpg(child.proc.pid, signal.SIGKILL)  # whatever happened above
        try:
            if child.proc.returncode is None:
                try:
                    child.proc.wait(timeout=self._budget(0.2))
                except subprocess.TimeoutExpired:
                    pass
            self._drain(child, self._budget(0.5))
        except Exception as exc:
            self._note(f"cleanup error: {type(exc).__name__}: {exc}")
        finally:
            child.close_pipe()

    # --- outcome ------------------------------------------------------------------------------

    def _finish(self) -> None:
        """Settle the outcome, leave the sentinel, and append the segment record (once)."""
        if self.recorded:
            return
        self.recorded = True
        if self.outcome is None:  # only after an internal error
            self.outcome = PAUSED if self.stop_begun_at is not None else SETUP_FAILED
        saved, ckpt_bytes = self._scan_checkpoint()
        sentinel = None
        if self.outcome == FINISHED and self.exit_code == 0:
            sentinel = SUCCESS_SENTINEL
        elif self.outcome == TIMED_OUT:
            sentinel = TIMEOUT_SENTINEL
        if sentinel is not None:
            try:
                self.run_dir.mkdir(parents=True, exist_ok=True)
                (self.run_dir / sentinel).touch()
            except OSError as exc:
                self._note(f"could not write {sentinel}: {exc}")
        free = free_bytes(self.job_dir)
        ended = self.clock()
        run_end = self.entry_ended_at if self.entry_ended_at is not None else ended
        record = {
            "segment": self.segment,
            "started_at": _iso(self.started_at),
            "entry_started_at": (
                None if self.entry_started_at is None else _iso(self.entry_started_at)
            ),
            "ended_at": _iso(ended),
            "outcome": self.outcome,
            "exit_code": self.exit_code,
            "saved_checkpoint": saved,
            "checkpoint_bytes": ckpt_bytes,
            "run_seconds": (
                0.0 if self.entry_started_at is None
                else round(max(0.0, run_end - self.entry_started_at), 3)
            ),
            "disk_full": free is not None and free < DISK_FULL_BELOW_BYTES,
            "oom_killed": self.oom_killed,
        }
        self._note(f"segment {self.segment} {self.outcome} (exit {self.exit_code})")
        text = json.dumps(record)
        # The pod log first: it outlives a write the volume refuses, or a wrapper killed in it.
        self._stdout(f"{RECORD_LOG_PREFIX}{text}\n".encode())
        line = (text + "\n").encode()
        try:
            fd = os.open(self.job_dir / RECORDS_FILE, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                size = os.fstat(fd).st_size
                if size and os.pread(fd, 1, size - 1) != b"\n":
                    # A torn last line (e.g. ENOSPC mid-append) must not swallow this record.
                    line = b"\n" + line
                _write_all(fd, line)
                os.fsync(fd)
            finally:
                os.close(fd)
            self._fsync_dir()
        except OSError as exc:
            self._note(f"could not write the segment record: {exc}")

    def _scan_checkpoint(self) -> tuple[bool, int]:
        """(saved this segment, total checkpoint bytes), within the time left.

        Saved means the entrypoint exited 75 with a non-empty ``checkpoint/``, or a checkpoint
        file is at least as new as the entrypoint's start. Freshness is decided first and stops
        at the first fresh file. A tree too slow to decide in time counts as **saved**: a false
        "unsaved" would push a healthy job toward the runaway guard, while a false "saved" only
        costs one more window. The byte count gets what time is left and is best-effort.
        """
        deadline = self.clock() + self._budget(SCAN_BUDGET_S)
        saved = self.paused_with_save
        if not saved and self.entry_started_at is not None:
            fresh = self._fresh_checkpoint(self.entry_started_at - MTIME_SLACK_S, deadline)
            if fresh is None:
                self._note("checkpoint freshness undecided by the deadline; counted as saved")
            saved = fresh is not False
        return saved, self._checkpoint_bytes(deadline)

    def _checkpoint_files(self) -> Iterator[os.stat_result]:
        for dirpath, _dirs, names in os.walk(self.checkpoint_dir):
            for name in names:
                try:
                    st = os.lstat(os.path.join(dirpath, name))
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    yield st

    def _fresh_checkpoint(self, since: float, deadline: float) -> bool | None:
        """Whether a checkpoint file has ``mtime >= since``; ``None`` if undecided in time.
        At least one file is always looked at."""
        for i, st in enumerate(self._checkpoint_files()):
            if i and self.clock() >= deadline:
                return None
            if st.st_mtime >= since:
                return True
        return False

    def _checkpoint_bytes(self, deadline: float) -> int:
        total = 0
        for st in self._checkpoint_files():
            if self.clock() >= deadline:
                self._note("checkpoint byte count cut short by the deadline")
                break
            total += st.st_size
        return total

    def _fsync_dir(self) -> None:
        try:
            fd = os.open(self.job_dir, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    def _wrapper_exit_code(self) -> int:
        if self.outcome == PAUSED:
            return PAUSED_EXIT_CODE
        if self.outcome == TIMED_OUT:
            return TIMEOUT_EXIT_CODE
        if self.outcome == FINISHED and self.exit_code is not None:
            return self.exit_code
        return SETUP_FAILED_EXIT_CODE

    # --- output -------------------------------------------------------------------------------

    def _open_log(self) -> None:
        try:
            self.log_fd = os.open(self.job_dir / "logs.txt",
                                  os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        except OSError as exc:
            self._stdout(f"{LOG_PREFIX} cannot open logs.txt ({exc}); pod log only\n".encode())

    def _close_log(self) -> None:
        fd, self.log_fd = self.log_fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _emit(self, text: str) -> None:
        self._emit_bytes(text.encode())

    def _emit_bytes(self, data: bytes) -> None:
        if self.log_fd is not None:
            try:
                _write_all(self.log_fd, data)
            except OSError as exc:
                self._close_log()
                self._stdout(f"{LOG_PREFIX} logs.txt write failed ({exc}); pod log only\n"
                             .encode())
        self._stdout(data)

    def _note(self, message: str) -> None:
        self._emit(f"{LOG_PREFIX} {_iso(self.clock(), 'seconds')} {message}\n")

    @staticmethod
    def _stdout(data: bytes) -> None:
        try:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        except (AttributeError, OSError, ValueError):
            pass


def main(argv: list[str] | None = None, *, clock: Callable[[], float] = time.time) -> int:
    """Run one segment as configured by the pod environment and return the exit code.

    Read from the environment: ``LAB_JOB_ID``, ``LAB_SEGMENT`` (>= 1), ``LAB_DATA`` (the shared
    volume root), ``LAB_WINDOW_CLOSE_AT`` (ISO-8601 with an offset), ``LAB_GRACE_S`` (default
    600), ``LAB_TIMEOUT_REMAINING_S`` (absent = no cap) and ``LAB_COMMAND``. Everything else
    (``HOME``, ``UV_CACHE_DIR``, ``UV_DEFAULT_INDEX``, ``HTTPS_PROXY``, secrets) passes through to
    the children untouched. ``clock`` is the wall clock every deadline and timestamp uses.
    """
    # First, so a SIGTERM that comes while the wrapper is still starting is a stop, not a death.
    sigterm = _SigtermFlag()
    previous = signal.signal(signal.SIGTERM, sigterm.set)
    try:
        argparse.ArgumentParser(
            prog="wrapper.py",
            description="Run one lab segment in an OpenShift pod (configured by environment).",
        ).parse_args(sys.argv[1:] if argv is None else argv)
        env = dict(os.environ)
        try:
            job_dir, segment = _identity(env)
            job_dir.mkdir(parents=True, exist_ok=True)
        except (ConfigError, OSError) as exc:
            print(f"{LOG_PREFIX} cannot start: {exc}", file=sys.stderr, flush=True)
            return SETUP_FAILED_EXIT_CODE
        return _Segment(job_dir, segment, env, clock, sigterm).run()
    finally:
        signal.signal(signal.SIGTERM, previous if previous is not None else signal.SIG_DFL)


if __name__ == "__main__":
    sys.exit(main())
