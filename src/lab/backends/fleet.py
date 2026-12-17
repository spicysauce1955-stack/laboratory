"""The fleet backend: a Vast fleet run (``lab sweep --embarrassingly-parallel``) as one ordinary
lab job — ``status``/``wait``/``cancel``/``list``/``reconcile`` work on it like on any other.

The run's work is done by a detached **loop process** on this machine (``python -m
lab.fleet.loop <run_id>``), which rents machines, hands out tasks and is the only writer of the
run's progress (``manifest.fleet``, ``fleet_state.json``, ``fleet_decisions.jsonl``). This module
starts it, watches that it is alive, and cleans up after it when it is not:

* **Ownership is proved by the run id.** Every destroy here goes through
  :meth:`~lab.fleet.vast.VastFleet.instances_for_run`, the anchored full-label match on
  ``lab-<slug>-<run_id>-mNN`` and nothing broader: the account is shared with other experiments'
  live rentals (``lab-break-hashes-…``) and with this project's other runs.
* **Teardown is three-state, and ``succeeded`` is earned.** ``teardown_status`` is
  :data:`TEARDOWN_CONFIRMED` (the manifest's word for "every machine confirmed gone" — the value
  ``lab wait`` treats as clean) only when a listing *read after the destroys* shows none of the
  run's rentals; ``failed`` when a destroy was definitively refused; ``unknown`` otherwise —
  including whenever the listing cannot be read, or the run's spec (which names the project its
  labels were minted under) cannot. An empty match against an unprovable pattern proves nothing.
* **Nothing secret reaches the loop's environment.** ``LAB_FLEET_END_CMD`` (the worker's test
  hook) and every ``CONTAINER_*`` variable are removed before the spawn.

Imports neither ``vastai-sdk`` nor ``boto3`` at module scope: :mod:`lab.fleet.vast` and
:mod:`lab.storage` build their clients lazily, so this module imports without the ``fleet`` extra.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lab import events
from lab._util import (
    atomic_write_text,
    infer_artifact_type,
    now,
    pid_alive,
    process_start_time,
)
from lab.fleet.model import FleetRuntime, FleetSpec, FleetState, TaskState
from lab.manifest import sha256_file
from lab.models import ArtifactRecord, JobManifest, JobState
from lab.redact import redact
from lab.store import JobStore

if TYPE_CHECKING:
    from lab.fleet.vast import VastFleet
    from lab.storage import R2Store

#: The image a fleet machine boots when ``--image`` is not given (spike: needs an offer filter of
#: ``cuda_max_good>=12.8``, which the loop applies).
DEFAULT_IMAGE = "vastai/base-image:cuda-12.8.1-auto"

# Files under runs/<run_id>/. The loop (lab.fleet.loop) reads and writes the same names.
SPEC_FILE = "fleet_spec.json"
STATE_FILE = "fleet_state.json"
DECISIONS_FILE = "fleet_decisions.jsonl"
LOOP_LOG = "fleet_loop.log"
#: The stop marker ``lab cancel`` writes; the loop honours it on its next tick.
STOP_FILE = "fleet_stop"
TASKS_DIR = "tasks"

#: Env var carrying the job store (``runs/``) to the loop process, which gets only the run id on
#: its argv; its cwd is the repo.
HOME_ENV = "LAB_FLEET_HOME"

#: The manifest's ``teardown_status`` for "every rental of the run confirmed gone". Deliberately
#: the value every other backend writes: ``lab wait`` reads anything other than
#: ``succeeded``/``failed`` as *unknown* (exit 6), so an ``"ok"`` here would raise the money alarm
#: on every clean fleet run.
TEARDOWN_CONFIRMED = "succeeded"

#: ``end_reason`` of a run whose loop died before recording a verdict.
LOOP_DIED = "fleet loop died"
LOOP_NEVER_STARTED = "fleet loop never started (its submit did not finish)"
CANCELLED = "cancelled by user"

_TERMINAL = frozenset(
    {
        JobState.succeeded, JobState.failed, JobState.cancelled,
        JobState.timed_out, JobState.preempted,
    }
)

# A run whose submit has created its manifest but not yet recorded the loop's pid is "starting",
# not dead, for this long (the same grace reconcile gives a fresh skypilot job).
_LOOP_START_GRACE_S = 300.0

# Re-checks after the destroys, before a still-listed rental is called `unknown`: Vast keeps
# listing a destroyed instance for a while, and our Vast politeness floor is 15 s between polls.
_CONFIRM_DELAYS_S: tuple[float, ...] = (15.0, 30.0)

# How long `lab cancel` waits for a live loop to stop its machines and record the verdict itself
# (its own destroy-and-confirm ladder) before returning the still-running state.
_CANCEL_LOOP_WAIT_S = 300.0
_CANCEL_POLL_S = 5.0

# Environment never handed to the loop (and so to nothing it starts).
_SCRUBBED_ENV = frozenset({"LAB_FLEET_END_CMD"})
_SCRUBBED_PREFIXES = ("CONTAINER_",)


# ------------------------------------------------------------------------------- seams (tests)


def _r2_store() -> R2Store | None:
    """The R2 store the run coordinates through, or ``None`` when R2 is not configured."""
    from lab.storage import R2Store, r2_enabled

    return R2Store.from_env() if r2_enabled() else None


def _vast_fleet() -> VastFleet:
    """The Vast client for destroy passes (lazy SDK, >= 2 s between calls)."""
    from lab.fleet.vast import VastFleet

    return VastFleet()


# Loop processes this process spawned: holding the handle lets a long-lived spawner (the MCP
# server) reap them instead of accumulating zombies.
_CHILDREN: list[subprocess.Popen[bytes]] = []


def _spawn_loop(argv: list[str], *, cwd: Path, env: dict[str, str], log_path: Path) -> int:
    """Start the loop detached (own session, stdin closed, output to ``log_path``); its pid."""
    _CHILDREN[:] = [p for p in _CHILDREN if p.poll() is None]
    with log_path.open("ab") as log:
        proc = subprocess.Popen(
            argv,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=str(cwd),
            env=env,
            start_new_session=True,
        )
    _CHILDREN.append(proc)
    return proc.pid


# ------------------------------------------------------------------------------- pure helpers


def loop_env(home: Path) -> dict[str, str]:
    """The loop's environment: ours, minus the worker test hook and every ``CONTAINER_*``
    variable, plus the job store and this call's ledger session (as the skypilot supervisor)."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in _SCRUBBED_ENV and not k.startswith(_SCRUBBED_PREFIXES)
    }
    env["LAB_SESSION_ID"] = events.session_id()
    env[HOME_ENV] = str(home)
    return env


def fleet_loop_alive(store: JobStore, m: JobManifest) -> bool | None:
    """Is this run's loop process alive? ``None`` when no pid was ever recorded (a submit still
    starting, or one that died before spawning).

    The pid comes from ``manifest.fleet.loop_pid`` (falling back to ``_runtime.json``), and its
    identity from the start time recorded beside it, so a recycled pid is not mistaken for the
    loop. With no readable start time the pid alone decides, which errs towards *alive* — the
    safe direction for reconcile, which must never orphan a running fleet's machines."""
    try:
        rt = store.read_runtime(m.job_id)
    except (OSError, ValueError):
        rt = {}
    pid = (m.fleet.loop_pid if m.fleet is not None else None) or rt.get("runner_pid")
    if not pid:
        return None
    start = rt.get("runner_start_time") if rt.get("runner_pid") == pid else None
    return pid_alive(int(pid), start_time=start)


def teardown_verdict(outcomes: dict[int, str], remaining: list[int] | None) -> str:
    """A run's ``teardown_status`` from its destroy outcomes and the listing read after them
    (``remaining is None``: that listing could not be read).

    :data:`TEARDOWN_CONFIRMED` only when a readable listing shows none of the run's rentals;
    ``failed`` when a destroy was definitively refused; otherwise ``unknown`` — never success."""
    if remaining is not None and not remaining:
        return TEARDOWN_CONFIRMED
    if any(o == "failed" for o in outcomes.values()):
        return "failed"
    return "unknown"


def _safe_error(e: BaseException) -> str:
    return redact(f"{type(e).__name__}: {e}")[:300]


def final_destroy_pass(
    vast: VastFleet,
    run_id: str,
    project: str,
    *,
    sleep: Callable[[float], None] = time.sleep,
    delays: Iterable[float] = _CONFIRM_DELAYS_S,
) -> tuple[str, dict[str, Any]]:
    """Destroy every rental of ``run_id`` (anchored label match, :meth:`VastFleet.
    instances_for_run`, nothing broader) and confirm by re-listing. Returns ``(teardown_status,
    teardown_detail)``. Never raises: a listing that fails is an ``unknown``, not a crash."""
    outcomes: dict[int, str] = {}
    errors: list[str] = []

    def listing() -> list[int] | None:
        try:
            rows = vast.instances_for_run(run_id, project)
        except Exception as e:  # noqa: BLE001 — unreadable is a verdict (unknown), not a crash
            errors.append(f"listing failed: {_safe_error(e)}")
            return None
        ids: list[int] = []
        for row in rows:
            try:
                ids.append(int(row["id"]))
            except (KeyError, TypeError, ValueError):
                errors.append("a listed rental has no readable id")
                return None
        return ids

    remaining = listing()
    listed = list(remaining or [])
    rounds = 0
    for delay in (None, *delays):
        if not remaining:  # None (unreadable) or [] (none left)
            break
        if delay is not None:
            sleep(delay)
        for iid in remaining:
            outcomes[iid] = vast.destroy(iid)
        rounds += 1
        remaining = listing()
    verdict = teardown_verdict(outcomes, remaining)
    detail: dict[str, Any] = {
        "status": verdict,
        "via": "fleet final destroy pass (instances_for_run)",
        "listed": listed,
        "outcomes": {str(k): v for k, v in outcomes.items()},
        "remaining": remaining,
        "rounds": rounds,
    }
    if errors:
        detail["errors"] = errors[-3:]
    return verdict, detail


# ------------------------------------------------------------------------------- the backend


class FleetBackend:
    name = "fleet"

    def __init__(
        self,
        home: Path,
        repo: Path | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        cancel_wait_s: float = _CANCEL_LOOP_WAIT_S,
    ) -> None:
        self.store = JobStore(Path(home))
        self.repo = Path(repo) if repo else Path.cwd()
        self._sleep = sleep
        self._clock = clock
        self._cancel_wait_s = cancel_wait_s

    # -- files ---------------------------------------------------------------------------------
    def _path(self, job_id: str, name: str) -> Path:
        return self.store.job_dir(job_id) / name

    def read_spec(self, job_id: str) -> FleetSpec | None:
        try:
            return FleetSpec.model_validate_json(self._path(job_id, SPEC_FILE).read_text())
        except (OSError, ValueError):
            return None

    def read_state(self, job_id: str) -> FleetState | None:
        try:
            return FleetState.model_validate_json(self._path(job_id, STATE_FILE).read_text())
        except (OSError, ValueError):
            return None

    # -- submit --------------------------------------------------------------------------------
    def submit(self, manifest: JobManifest, spec: FleetSpec | None = None) -> str:
        """Ship the code and the spec, then start the loop detached and record its pid.

        Order matters for the cleanup paths: the spec is written (locally and to R2) *before* the
        spawn, so a run whose loop exists always has the spec that names its rentals. A failure
        before the spawn finalises the run as ``failed`` — nothing can have been rented, since
        the loop is the only thing that rents — and re-raises as :class:`~lab.core.LabError`.
        """
        from lab.core import LabError  # lab.core builds this backend lazily: no import cycle

        if spec is None:
            raise LabError(
                "a fleet run is launched by `lab sweep --embarrassingly-parallel` (it needs the "
                "run's tasks and budget), not by `lab submit`"
            )
        run_id = manifest.job_id
        if spec.run_id != run_id:
            raise LabError(f"fleet spec is for run {spec.run_id!r}, not {run_id!r}")
        job_dir = self.store.job_dir(run_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._ship(manifest, spec, job_dir)
        except Exception as e:
            self._fail_unstarted(run_id, f"fleet submit failed before the loop started: {e}")
            if isinstance(e, LabError):
                raise
            raise LabError(f"fleet submit failed before the loop started: {e}") from e

        try:
            pid = _spawn_loop(
                [sys.executable, "-m", "lab.fleet.loop", run_id],
                cwd=self.repo,
                env=loop_env(self.store.home),
                log_path=job_dir / LOOP_LOG,
            )
        except OSError as e:
            self._fail_unstarted(run_id, f"could not start the fleet loop: {e}")
            raise LabError(f"could not start the fleet loop: {e}") from e
        from lab.backends.skypilot import cluster_name_for

        # The runtime file first (one small atomic write): it alone already proves the loop
        # exists, to `status` and to reconcile, should the manifest write below be interrupted.
        self.store.write_runtime(
            run_id,
            runner_pid=pid,
            runner_start_time=process_start_time(pid),
            cluster=cluster_name_for(run_id, project=spec.project),
        )
        runtime = manifest.fleet or FleetRuntime()
        self.store.update_manifest(
            run_id,
            fleet=runtime.model_copy(update={"tasks_total": len(spec.tasks), "loop_pid": pid}),
        )
        events.note("fleet.loop_spawned", job_id=run_id, pid=pid, tasks=len(spec.tasks))
        return run_id

    def _ship(self, manifest: JobManifest, spec: FleetSpec, job_dir: Path) -> None:
        """Bundle + worker + spec to R2 (``FleetStore`` keys), and the spec to the run dir."""
        from lab.core import LabError
        from lab.fleet.bundle import build_bundle
        from lab.fleet.coord import FleetStore

        r2 = _r2_store()
        if r2 is None:
            raise LabError(
                "a fleet run coordinates its machines through R2: set LAB_R2_ENDPOINT and R2 "
                "credentials (`lab doctor --cloud fleet` checks them)"
            )
        worker = find_spec("lab.fleet.worker")
        if worker is None or worker.origin is None:
            raise LabError("lab.fleet.worker is not importable: the install is incomplete")
        fs = FleetStore(r2, spec.run_id)
        with tempfile.TemporaryDirectory(prefix="lab-fleet-bundle-") as td:
            bundle = build_bundle(self.repo, manifest.code, Path(td))
            r2.upload_file(bundle, fs.bundle_key())
        r2.upload_file(Path(worker.origin), fs.worker_key())
        text = spec.model_dump_json()
        r2.put_text(fs.spec_key(), text)
        atomic_write_text(job_dir / SPEC_FILE, text)

    def _fail_unstarted(self, run_id: str, reason: str) -> None:
        self.store.update_manifest(
            run_id,
            only_if_active=True,
            status=JobState.failed,
            ended_at=now(),
            end_reason=redact(reason)[:300],
            teardown_status=TEARDOWN_CONFIRMED,
            teardown_detail={
                "status": TEARDOWN_CONFIRMED,
                "via": "none: the fleet loop never started, and only the loop rents machines",
            },
        )

    # -- status --------------------------------------------------------------------------------
    def status(self, job_id: str) -> JobState:
        """The run's state; cheap while the loop lives (a manifest read and a pid probe).

        A non-terminal run whose loop is dead is finalised here — ``failed``/``fleet loop died``
        (``cancelled`` when a stop had been requested) — after a final destroy pass over the
        run's own rentals, whose outcome becomes ``teardown_status``. Runs at most once: the
        run is terminal afterwards."""
        m = self.store.read_manifest(job_id)
        if m.status in _TERMINAL:
            return m.status
        alive = fleet_loop_alive(self.store, m)
        if alive:
            return m.status
        if alive is None and self._age_s(m) <= _LOOP_START_GRACE_S:
            return m.status  # its submit has not recorded the loop yet
        return self._finalize_dead(m, loop_started=alive is not None, cancelled=False)

    @staticmethod
    def _age_s(m: JobManifest) -> float:
        return (now() - (m.started_at or m.created_at)).total_seconds()

    def _finalize_dead(self, m: JobManifest, *, loop_started: bool, cancelled: bool) -> JobState:
        job_id = m.job_id
        spec = self.read_spec(job_id)
        if spec is None and not loop_started:
            # The spec is written before the spawn: no spec and no pid means no loop ever ran.
            verdict: str = TEARDOWN_CONFIRMED
            detail: dict[str, Any] = {
                "status": verdict,
                "via": "none: the fleet loop never started, and only the loop rents machines",
            }
        elif spec is None:
            verdict = "unknown"
            detail = {
                "status": verdict,
                "via": "none",
                "error": f"{SPEC_FILE} is unreadable, so this run's rentals cannot be named; "
                "nothing was destroyed — run `lab reconcile`",
            }
        else:
            verdict, detail = final_destroy_pass(
                _vast_fleet(), job_id, spec.project, sleep=self._sleep
            )
        if verdict != TEARDOWN_CONFIRMED:
            print(
                f"[lab] fleet run {job_id}: teardown {verdict} — its machines may still be "
                "billing; verify on Vast and run `lab reconcile`",
                file=sys.stderr,
            )
        stop_requested = cancelled or self._path(job_id, STOP_FILE).exists()
        if stop_requested:
            reason = CANCELLED if cancelled else f"{CANCELLED} ({LOOP_DIED} before stopping)"
        else:
            reason = LOOP_DIED if loop_started else LOOP_NEVER_STARTED
        fields: dict[str, Any] = {
            "status": JobState.cancelled if stop_requested else JobState.failed,
            "ended_at": now(),
            "end_reason": reason,
            "teardown_status": verdict,
            "teardown_detail": detail,
        }
        if m.fleet is not None:
            fields["fleet"] = m.fleet.model_copy(update={"stopped_reason": reason})
        events.note("fleet.finalized_dead_loop", job_id=job_id, teardown=verdict, reason=reason)
        return self.store.update_manifest(job_id, only_if_active=True, **fields).status

    # -- cancel --------------------------------------------------------------------------------
    def cancel(self, job_id: str) -> JobState:
        """Ask the loop to stop (the ``fleet_stop`` marker, honoured on its next tick) and wait a
        bounded time for its verdict. A dead loop is cleaned up here instead, with the same
        destroy pass and outcome rules as :meth:`status`."""
        m = self.store.read_manifest(job_id)
        if m.status in _TERMINAL:
            return m.status
        atomic_write_text(
            self._path(job_id, STOP_FILE),
            json.dumps({"requested_at": now().isoformat(), "reason": CANCELLED}),
        )
        self.store.write_runtime(job_id, cancelling=True)
        if fleet_loop_alive(self.store, m):
            deadline = self._clock() + self._cancel_wait_s
            while self._clock() < deadline:
                self._sleep(_CANCEL_POLL_S)
                m = self.store.read_manifest(job_id)
                if m.status in _TERMINAL or not fleet_loop_alive(self.store, m):
                    break
            m = self.store.read_manifest(job_id)
            if m.status in _TERMINAL:
                return m.status
            if fleet_loop_alive(self.store, m):
                print(
                    f"[lab] fleet run {job_id}: stop requested; its loop stops every machine on "
                    "its next tick — `lab wait` for the verdict",
                    file=sys.stderr,
                )
                return m.status
        return self._finalize_dead(
            m, loop_started=fleet_loop_alive(self.store, m) is not None, cancelled=True
        )

    # -- reads ---------------------------------------------------------------------------------
    def tail_logs(
        self, job_id: str, tail: int | None = None, follow: bool = False
    ) -> Iterable[str]:
        """The decision log's tail; the loop's own log until the first decision is written."""
        decisions = self._path(job_id, DECISIONS_FILE)
        if decisions.is_file() and decisions.stat().st_size > 0:
            p = decisions
        else:
            p = self._path(job_id, LOOP_LOG)
        if not p.is_file():
            return []
        lines = p.read_text(errors="replace").splitlines()
        return lines[-tail:] if tail else lines

    def collect_artifacts(self, job_id: str, dest: str) -> list[ArtifactRecord]:
        """The verified task outputs the loop downloaded into ``runs/<id>/tasks/``, copied under
        ``dest/tasks/`` (a no-op copy when ``dest`` is the run dir itself)."""
        src = self._path(job_id, TASKS_DIR)
        root = Path(dest)
        out = root / TASKS_DIR
        records: list[ArtifactRecord] = []
        if src.is_dir():
            if out.resolve() != src.resolve():
                shutil.copytree(src, out, dirs_exist_ok=True)
            for f in sorted(out.rglob("*")):
                if f.is_file() and not f.name.startswith("."):
                    rel = f.relative_to(root).as_posix()
                    records.append(
                        ArtifactRecord(
                            name=rel,
                            type=infer_artifact_type(rel),  # type: ignore[arg-type]
                            path=str(f),
                            sha256=sha256_file(f),
                            bytes=f.stat().st_size,
                        )
                    )
        self.store.update_manifest(job_id, artifacts=records)
        return records

    def read_metrics(
        self, job_id: str, names: Iterable[str] | None = None, since_step: int | None = None
    ) -> list[dict[str, Any]]:
        """One ``cycles`` point per verified task (its accepted attempt), from the persisted
        state; ``step`` is the task's position in the spec. Empty before the first state."""
        if names is not None and "cycles" not in set(names):
            return []
        state = self.read_state(job_id)
        if state is None:
            return []
        spec = self.read_spec(job_id)
        order = [t.task_id for t in spec.tasks] if spec is not None else sorted(state.tasks)
        points: list[dict[str, Any]] = []
        for step, task_id in enumerate(order):
            if since_step is not None and step <= since_step:
                continue
            rec = state.tasks.get(task_id)
            if rec is None or rec.state is not TaskState.verified:
                continue
            ok = [a for a in rec.attempts if a.outcome == "ok" and a.cycles is not None]
            if not ok:
                continue
            a = ok[-1]
            points.append(
                {
                    "name": "cycles",
                    "value": a.cycles,
                    "step": step,
                    "wall_time": a.ended_at.timestamp() if a.ended_at else None,
                    "task_id": task_id,
                }
            )
        return points
