"""The fleet backend: a fleet run (``lab sweep --embarrassingly-parallel``, on Vast and the other
providers its spec names) as one ordinary lab job — ``status``/``wait``/``cancel``/``list``/
``reconcile`` work on it like on any other.

The run's work is done by a detached **loop process** on this machine (``python -m
lab.fleet.loop <run_id>``), which rents machines, hands out tasks and is the only writer of the
run's progress (``manifest.fleet``, ``fleet_state.json``, ``fleet_decisions.jsonl``). This module
starts it, watches that it is alive, and cleans up after it when it is not:

* **Ownership is proved by the run id.** Every destroy here goes through each provider's
  :meth:`~lab.fleet.providers.base.Provider.instances_for_run`, the anchored full-label match on
  ``lab-<slug>-<run_id>-mNN`` and nothing broader: the account is shared with other experiments'
  live rentals (``lab-break-hashes-…``) and with this project's other runs. A round spans every
  provider the run's spec names (``lab cancel`` ends a dead loop's machines on all of them) and
  gives one verdict: a provider that cannot be listed whole makes it ``unknown``.
* **Teardown is three-state, and ``succeeded`` is earned.** ``teardown_status`` is
  :data:`TEARDOWN_CONFIRMED` (the manifest's word for "every machine confirmed gone" — the value
  ``lab wait`` treats as clean) only when a listing *read after the destroys* shows none of the
  run's rentals; ``failed`` when a destroy was definitively refused; ``unknown`` otherwise —
  including whenever the listing cannot be read, or the run's spec (which names the project its
  labels were minted under) cannot. An empty match against an unprovable pattern proves nothing,
  and neither does one an instance may be missing from: by the loop's own rule, a rental in the
  dead loop's ``fleet_state.json`` less than ``NEW_RENTAL_GRACE_S`` old, a create whose outcome
  is unknown, or a state file that cannot be read leaves an empty listing pending until a later
  round reads it empty again (final review I-B).
* **Cleaning up after a dead loop is bounded, exclusive and never raises.** It runs inside read
  paths (``status``, ``wait``, the MCP ``status`` tool, ``reconcile --apply``), so it holds a
  non-blocking per-run lock (a concurrent poller returns the current state at once), makes one
  destroy round and one re-list per poll under one deadline (:data:`_FINALIZE_BUDGET_S`, checked
  inside every call, pages of a listing included), through an SDK client with a short timeout and
  no retries. A provider client that cannot even be built (no key, no ``vastai-sdk``) is an
  ``unknown`` round like any other -- the other providers' rentals are still destroyed. A round that cannot confirm leaves the run to the next poll —
  at most :data:`_FINALIZE_ATTEMPTS` rounds, at least :data:`_FINALIZE_SPACING_S` apart (end to
  start), however often it is polled — and then to ``lab reconcile``.
* **A loop that may be running is never cleaned up after — and is never silent.** A run with its
  spec but no recorded loop pid is protected (never destroyed, never finalised by a poll): its
  loop may be running unrecorded, and a loop that never started has no rentals, so protecting it
  costs $0. Past the start grace ``status`` says so on stderr and ``reconcile`` lists it, with its
  rentals, under ``fleet_unrecorded``; ``lab cancel`` is what ends it.
* **Nothing secret reaches the loop's environment.** ``LAB_FLEET_END_CMD`` (the worker's test
  hook) and every ``CONTAINER_*`` variable are removed before the spawn.

Imports neither ``vastai-sdk`` nor ``boto3`` at module scope: :mod:`lab.fleet.vast` and
:mod:`lab.storage` build their clients lazily, so this module imports without the ``fleet`` extra.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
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
from lab.fleet.providers.base import Id
from lab.manifest import sha256_file
from lab.models import ArtifactRecord, JobManifest, JobState
from lab.redact import redact
from lab.store import JobStore

if TYPE_CHECKING:
    from lab.fleet.providers import ProviderSet
    from lab.fleet.providers.base import Provider
    from lab.fleet.providers.runpod import RunPodProvider
    from lab.fleet.providers.salad import SaladProvider
    from lab.fleet.vast import CallSpacing, VastFleet
    from lab.storage import R2Store

#: The image a fleet machine boots when ``--image`` is not given (spike: needs an offer filter of
#: ``cuda_max_good>=12.8``, which the loop applies).
DEFAULT_IMAGE = "vastai/base-image:cuda-12.8.1-auto"

# Files under runs/<run_id>/. The loop (lab.fleet.loop) reads and writes the same names.
SPEC_FILE = "fleet_spec.json"
STATE_FILE = "fleet_state.json"
DECISIONS_FILE = "fleet_decisions.jsonl"
LOOP_LOG = "fleet_loop.log"
#: The stop marker ``lab cancel`` writes; the loop honours it on its next tick, and a submit that
#: finds it does not start the loop at all.
STOP_FILE = "fleet_stop"
TASKS_DIR = "tasks"
#: Per-run lock: held (non-blocking) by a dead-loop finalisation, and (blocking) by submit around
#: its stop-marker check, the spawn and the pid record.
FINALIZE_LOCK = ".fleet_finalize.lock"
#: ``_runtime.json`` key carrying the dead-loop finalisation's progress across polls.
FINALIZE_STATE = "fleet_finalize"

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
_NOTHING_RENTED = "none: the fleet loop never started, and only the loop rents machines"

_TERMINAL = frozenset(
    {
        JobState.succeeded, JobState.failed, JobState.cancelled,
        JobState.timed_out, JobState.preempted,
    }
)

# A run whose submit has created its manifest but not yet recorded the loop's pid is "starting",
# not dead, for this long (the same grace reconcile gives a fresh skypilot job).
_LOOP_START_GRACE_S = 300.0

# The read-path destroy round (see the module docstring). vastai-sdk defaults to a 120 s timeout
# and 3 tries per request, so one degraded call could hold a `lab status` for six minutes.
_VAST_CALL_TIMEOUT_S = 15.0  # the SDK's own per-request timeout, set on its client
_VAST_CALL_BOUND_S = 20.0  # our bound on any one call, whatever the SDK does
_VAST_MIN_INTERVAL_S = 2.0  # politeness between calls (VastFleet's default)
# RunPod's read-path calls (plain HTTP, one attempt each): requests' own timeout, and our bound.
_RUNPOD_CALL_TIMEOUT_S = 10.0
_RUNPOD_CALL_BOUND_S = 15.0
# Salad's, the same way.
_SALAD_CALL_TIMEOUT_S = 10.0
_SALAD_CALL_BOUND_S = 15.0
_FINALIZE_BUDGET_S = 60.0  # one round's deadline, enforced inside every call (and page)
_FINALIZE_ATTEMPTS = 3  # rounds before an unconfirmed teardown is recorded as unknown
# Least time from one round's end to the next one's start, however often the run is polled. Vast
# keeps listing a destroyed instance for a while (~13 s measured in the spike), so the last
# confirming re-list must come well after the first destroy: with 3 rounds it lands at least
# (3 - 1) x 30 = 60 s after the end of the round that sent it — a clean teardown never reads
# `unknown` (and `lab wait` never exits 6) just because the listing lagged.
_FINALIZE_SPACING_S = 30.0
#: The least time between the first destroy and the last confirming re-list (see above).
VAST_LISTING_LAG_S = 60.0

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


def _vast_client() -> Any:
    """The vastai-sdk client for a read-path destroy round: one attempt per request (no retries)
    and a short timeout. Built through ``skypilot._get_vast_client`` (the seam the test suite
    guards), then tuned through the knobs vastai-sdk exposes on its ``VastClient``
    (``retry``/``timeout``; ``retry=1`` is one attempt — ``0`` would send nothing). An SDK
    without them still gets :class:`BoundedClient`'s bound."""
    from lab.backends import skypilot

    client = skypilot._get_vast_client()
    http = getattr(client, "client", None)
    if http is not None:
        if hasattr(http, "retry"):
            http.retry = 1
        if hasattr(http, "timeout"):
            http.timeout = _VAST_CALL_TIMEOUT_S
    return client


def _vast_fleet(
    *, deadline: float | None = None, clock: Callable[[], float] = time.monotonic
) -> VastFleet:
    """The Vast client for a read-path destroy round (and the fleet watcher's): every call
    bounded (see ``_vast_client``), none started or left running past ``deadline`` (on
    ``clock``), and each made in a turn of the machine-wide pace file
    (:class:`~lab.fleet.vast.PaceFile`), so it keeps Vast's 2 s from the fleet loops on this
    machine too -- waiting for another process's turn no longer than the round has left.
    Builds the SDK client, so it raises when there is none to build (no key, no
    ``vastai-sdk``); its caller guards it."""
    from lab.fleet.vast import PACE_LOCK_WAIT_S, PaceFile, VastFleet, vast_pace_path

    wait = (PACE_LOCK_WAIT_S if deadline is None
            else max(0.0, min(PACE_LOCK_WAIT_S, deadline - clock())))
    return VastFleet(
        BoundedClient(_vast_client(), _VAST_CALL_BOUND_S, deadline=deadline, clock=clock),
        min_interval_s=_VAST_MIN_INTERVAL_S, spacing=_read_path_spacing("vast"),
        pace=PaceFile(vast_pace_path(), lock_wait_s=wait),
    )


def _runpod_fleet(
    *, deadline: float | None = None, clock: Callable[[], float] = time.monotonic
) -> RunPodProvider:
    """RunPod for a read-path destroy round, bounded as :func:`_vast_fleet` is: every call
    bounded (:data:`_RUNPOD_CALL_BOUND_S`, requests' own timeout :data:`_RUNPOD_CALL_TIMEOUT_S`)
    and none started or left running past ``deadline`` (on ``clock``), so a listing cut off
    reads as unreadable and a destroy as ``unknown``. Raises when there is no key; its caller
    guards it."""
    from lab.fleet.providers import runpod

    return runpod.RunPodProvider(
        BoundedClient(runpod._new_session(), _RUNPOD_CALL_BOUND_S, deadline=deadline,
                      clock=clock, what="RunPod"),
        timeout_s=_RUNPOD_CALL_TIMEOUT_S, spacing=_read_path_spacing("runpod"),
    )


def _salad_fleet(
    *,
    org: str | None,
    project: str | None,
    priority: str = "batch",
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> SaladProvider:
    """Salad for a read-path destroy round, bounded as :func:`_runpod_fleet` is: every call
    bounded (:data:`_SALAD_CALL_BOUND_S`, requests' own timeout :data:`_SALAD_CALL_TIMEOUT_S`)
    and none started or left running past ``deadline`` (on ``clock``), so a listing cut off
    reads as unreadable and a destroy as ``unknown``. ``org``/``project``: a run's pinned pair
    (R19) -- checked against ``SALAD_ORG``/``SALAD_PROJECT``, a conflict raises -- or both
    ``None`` for ``SALAD_ORG``/``SALAD_PROJECT`` themselves (the fleet watcher's scope). Calls
    are spaced on the process's one Salad politeness clock, in real time (``sleep``: tests).
    Raises when there is no key or no scope; its caller guards it."""
    from lab.fleet.providers import salad

    if org is not None or project is not None:
        why = salad.scope_refusal(org, project)
        if why is not None:
            raise RuntimeError(why)
    return salad.SaladProvider(
        BoundedClient(salad._new_session(), _SALAD_CALL_BOUND_S, deadline=deadline,
                      clock=clock, what="Salad"),
        priority=priority, org=org, project=project, sleep=sleep,
        timeout_s=_SALAD_CALL_TIMEOUT_S, spacing=_read_path_spacing("salad"),
    )


_SPACING: dict[str, CallSpacing] = {}
_SPACING_LOCK = threading.Lock()


def _read_path_spacing(provider: str = "vast") -> CallSpacing:
    """The process's one politeness clock per provider for read-path calls: every cleanup
    round builds its own client, and they space their calls on this one (final review:
    ``lab wait a b c`` over dead loops listed back to back)."""
    from lab.fleet.vast import CallSpacing

    with _SPACING_LOCK:
        if provider not in _SPACING:
            _SPACING[provider] = CallSpacing()
        return _SPACING[provider]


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


class BoundedClient:
    """A proxy over an SDK client whose every method call is abandoned after ``bound_s`` — or at
    ``deadline`` (on ``clock``), whichever is sooner; past the deadline no call is started.

    The call runs in a daemon thread; past the bound the caller gets :class:`TimeoutError` and
    the thread is left to finish (or die with the process) — the answer it may still get is not
    trusted, so an abandoned destroy reads ``unknown``, never confirmed, and a listing cut off
    between its pages raises rather than return the pages it had. Attribute lookups pass straight
    through, so ``hasattr(client, "show_instances_v1")`` answers for the SDK. ``what`` names the
    provider in the errors (``"Vast"``, ``"RunPod"``)."""

    def __init__(
        self,
        inner: Any,
        bound_s: float,
        *,
        deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        what: str = "Vast",
    ) -> None:
        self._inner = inner
        self._bound_s = bound_s
        self._deadline = deadline
        self._clock = clock
        self._what = what

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            bound_s = self._bound_s
            if self._deadline is not None:
                left = self._deadline - self._clock()
                if left <= 0:
                    raise TimeoutError(
                        f"{self._what} {name} not sent: the round's deadline has passed")
                bound_s = min(bound_s, left)
            box: dict[str, Any] = {}

            def run() -> None:
                try:
                    box["value"] = attr(*args, **kwargs)
                except BaseException as e:  # noqa: BLE001 — re-raised in the caller below
                    box["error"] = e

            t = threading.Thread(target=run, name=f"lab-{self._what.lower()}-{name}",
                                 daemon=True)
            t.start()
            t.join(bound_s)
            if t.is_alive():
                raise TimeoutError(f"{self._what} {name} did not answer within {bound_s:g}s")
            if "error" in box:
                raise box["error"]
            return box.get("value")

        return call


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


def _read_runtime(store: JobStore, job_id: str) -> dict[str, Any]:
    try:
        return store.read_runtime(job_id)
    except (OSError, ValueError):
        return {}


def fleet_loop_alive(store: JobStore, m: JobManifest) -> bool | None:
    """Is this run's loop process alive? ``None`` when no pid was ever recorded (a submit still
    starting, one that died before spawning — or one killed between the spawn and the record).

    The pid comes from ``manifest.fleet.loop_pid`` (falling back to ``_runtime.json``), and its
    identity from the start time recorded beside it, so a recycled pid is not mistaken for the
    loop. With no readable start time the pid alone decides, which errs towards *alive* — the
    safe direction for reconcile, which must never orphan a running fleet's machines."""
    rt = _read_runtime(store, m.job_id)
    pid = (m.fleet.loop_pid if m.fleet is not None else None) or rt.get("runner_pid")
    if not pid:
        return None
    start = rt.get("runner_start_time") if rt.get("runner_pid") == pid else None
    return pid_alive(int(pid), start_time=start)


def _age_s(m: JobManifest) -> float:
    return (now() - (m.started_at or m.created_at)).total_seconds()


def finalize_due(store: JobStore, m: JobManifest) -> bool:
    """Should a poll clean up after this non-terminal run's loop? The one rule ``status`` and
    ``reconcile`` share (a run this says no to is protected by reconcile):

    * a recorded loop pid that is dead — yes;
    * a live one — no;
    * no recorded pid and no spec (written before the spawn), past the start grace — yes: no loop
      ever ran, so there is nothing to destroy and the run just ends;
    * no recorded pid **with** a spec — no: the loop may be running unrecorded, so its rentals are
      protected; unless the user asked it to stop (``fleet_stop``) and the grace has passed, in
      which case destroying the run's own rentals is exactly what was asked for.
    """
    alive = fleet_loop_alive(store, m)
    if alive is not None:
        return not alive
    if _age_s(m) <= _LOOP_START_GRACE_S:
        return False
    job_dir = store.job_dir(m.job_id)
    if (job_dir / SPEC_FILE).exists():
        return (job_dir / STOP_FILE).exists()
    return True


def fleet_unrecorded(store: JobStore, m: JobManifest) -> bool:
    """A run :func:`finalize_due` protects because its loop may be running unrecorded: no loop
    pid recorded past the start grace, its spec on disk, no stop requested. Never cleaned up
    after automatically — so ``status`` and ``reconcile`` must *say* so, with the remedy
    (``lab cancel``), or its rentals would bill unseen."""
    if m.status in _TERMINAL or fleet_loop_alive(store, m) is not None:
        return False
    if _age_s(m) <= _LOOP_START_GRACE_S:
        return False
    job_dir = store.job_dir(m.job_id)
    return (job_dir / SPEC_FILE).exists() and not (job_dir / STOP_FILE).exists()


def teardown_verdict(outcomes: dict[Id, str], remaining: list[Id] | None) -> str:
    """A run's ``teardown_status`` from its destroy outcomes and the listing read after them
    (``remaining is None``: that listing could not be read), over every provider of the run
    (ids never collide across providers: Vast's are ints, the others' prefixed strings).

    :data:`TEARDOWN_CONFIRMED` only when a readable listing shows none of the run's rentals;
    ``failed`` when a destroy was definitively refused; otherwise ``unknown`` — never success."""
    if remaining is not None and not remaining:
        return TEARDOWN_CONFIRMED
    if any(o == "failed" for o in outcomes.values()):
        return "failed"
    return "unknown"


def _safe_error(e: BaseException) -> str:
    return redact(f"{type(e).__name__}: {e}")[:300]


def destroy_round(
    providers: ProviderSet | Provider,
    run_id: str,
    project: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    deadline: float | None = None,
    unavailable: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """One bounded destroy round over ``run_id``'s rentals on every provider of ``providers``
    (a provider set by name, or one provider) — list each (anchored label match,
    :meth:`~lab.fleet.providers.base.Provider.instances_for_run`, nothing broader), destroy what
    each lists on that provider, re-list once. Returns ``(teardown_status, teardown_detail)``
    by :func:`teardown_verdict`'s rules: one verdict for the run. A provider whose listing
    cannot be read makes ``listed``/``remaining`` ``None`` (``unknown``), and what the others
    list is still destroyed; ``listed`` and ``remaining`` are otherwise every provider's, in
    turn. ``unavailable``: providers of the run whose client could not be built, with why --
    each an unreadable listing. No destroy or re-list is started past ``deadline`` (on
    ``clock``; default: :data:`_FINALIZE_BUDGET_S` from now) — what was not reached is left to
    the next round. Each provider should enforce the same deadline inside its calls
    (:func:`_vast_fleet`), so a listing it cuts off reads as unreadable, never as complete.
    Never raises: a call that fails or times out is an ``unknown``."""
    if deadline is None:
        deadline = clock() + _FINALIZE_BUDGET_S
    clients: dict[str, Provider] = (
        dict(providers) if isinstance(providers, Mapping) else {providers.name: providers})
    outcomes: dict[Id, str] = {}
    errors = list((unavailable or {}).values())
    names = [*clients, *(n for n in unavailable or {} if n not in clients)]
    multi = any(n != "vast" for n in names)

    def spent() -> bool:
        return clock() >= deadline

    def error(msg: str) -> None:
        if msg not in errors:
            errors.append(msg)

    def listing(name: str, provider: Provider) -> list[Id] | None:
        on = f" on {name}" if multi else ""
        try:
            insts = provider.instances_for_run(run_id, project)
        except Exception as e:  # noqa: BLE001 — unreadable is a verdict (unknown), not a crash
            error(f"listing{on} failed: {_safe_error(e)}")
            return None
        ids: list[Id] = []
        for inst in insts:
            iid = inst.instance_id
            if isinstance(iid, bool) or not isinstance(iid, (int, str)):
                error(f"a listed rental{on} has no readable id")
                return None
            ids.append(iid)
        return ids

    def combined(per: dict[str, list[Id] | None]) -> list[Id] | None:
        if any(v is None for v in per.values()):
            return None
        return [i for v in per.values() for i in v or []]

    def first_listing(name: str) -> list[Id] | None:
        if name not in clients:
            return None
        if spent():  # Task 3 review: no listing begun past the deadline either
            error("round deadline passed before the listing" + (f" on {name}" if multi else ""))
            return None
        return listing(name, clients[name])

    first = {name: first_listing(name) for name in names}
    listed = combined(first)
    after: dict[str, list[Id] | None] = dict(first)
    for name, p in clients.items():
        ids = first[name]
        if not ids:
            continue
        for iid in ids:
            if spent():
                error("round deadline passed before every destroy was sent")
                break
            outcomes[iid] = p.destroy(iid)
        if spent():
            error("round deadline passed before the confirming re-list")
            after[name] = None
        else:
            after[name] = listing(name, p)
    remaining = combined(after)
    verdict = teardown_verdict(outcomes, remaining)
    detail: dict[str, Any] = {
        "status": verdict,
        "via": "fleet destroy round (instances_for_run)",
        "listed": listed,
        "outcomes": {str(k): v for k, v in outcomes.items()},
        "remaining": remaining,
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
        wall: Callable[[], float] = time.time,
        cancel_wait_s: float = _CANCEL_LOOP_WAIT_S,
        finalize_spacing_s: float = _FINALIZE_SPACING_S,
        finalize_attempts: int = _FINALIZE_ATTEMPTS,
    ) -> None:
        self.store = JobStore(Path(home))
        self.repo = Path(repo) if repo else Path.cwd()
        self._sleep = sleep
        self._clock = clock  # in-process durations (round deadline, cancel wait)
        self._wall = wall  # persisted across polls/processes (round spacing)
        self._cancel_wait_s = cancel_wait_s
        self._finalize_spacing_s = finalize_spacing_s
        self._finalize_attempts = max(1, finalize_attempts)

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

    @contextmanager
    def _run_lock(self, job_id: str, *, blocking: bool) -> Iterator[bool]:
        """The run's :data:`FINALIZE_LOCK`; yields whether it is held (always, when blocking).
        An ``flock`` on a dot-file that is never replaced, released when the descriptor closes —
        so a killed holder (a watcher's timeout) never leaves it stuck."""
        fd = os.open(self._path(job_id, FINALIZE_LOCK), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
                held = True
            except BlockingIOError:
                held = False
            yield held
        finally:
            os.close(fd)

    def _stop_requested(self, job_id: str) -> bool:
        return self._path(job_id, STOP_FILE).exists()

    # -- submit --------------------------------------------------------------------------------
    def submit(self, manifest: JobManifest, spec: FleetSpec | None = None) -> str:
        """Ship the code and the spec, then start the loop detached and record its pid.

        Order matters for the cleanup paths. The local spec is written first, so a run whose loop
        may exist always has the spec that names its rentals (and is protected while it has no
        recorded pid). A failure before the spawn finalises the run as ``failed`` — nothing can
        have been rented, since the loop is the only thing that rents — and re-raises as
        :class:`~lab.core.LabError`; an interrupt (Ctrl-C) there ends it the same way and is
        re-raised as it is. The stop-marker check, the spawn and the pid record happen
        under the run's lock: a ``lab cancel`` that lands before the check means no loop is ever
        started (the run ends ``cancelled``, nothing rented); one that lands after it finds the
        loop recorded and leaves the stop to it.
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
        except BaseException as e:
            # A Ctrl-C (or any exit) here is no different: no loop exists, so nothing can be
            # rented -- end the run, or it stays ``queued`` forever (final review), and let the
            # interrupt go on.
            if not isinstance(e, Exception):
                self._fail_unstarted(run_id, "fleet submit interrupted before the loop started "
                                             f"({type(e).__name__}): nothing was rented")
                raise
            self._fail_unstarted(run_id, f"fleet submit failed before the loop started: {e}")
            if isinstance(e, LabError):
                raise
            raise LabError(f"fleet submit failed before the loop started: {e}") from e

        with self._run_lock(run_id, blocking=True):
            if self.store.read_manifest(run_id).status in _TERMINAL:
                return run_id  # ended by someone else meanwhile: never start a loop for it
            if self._stop_requested(run_id):
                self._end_unstarted_cancelled(run_id)
                return run_id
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
            self._record_loop(run_id, pid, spec)
        events.note("fleet.loop_spawned", job_id=run_id, pid=pid, tasks=len(spec.tasks))
        return run_id

    def _record_loop(self, run_id: str, pid: int, spec: FleetSpec) -> None:
        """Record a just-spawned loop in both places liveness is read from. Each write is tried
        whatever happened to the other, and neither failure is raised: the loop is running, so
        the submit has succeeded — a loop recorded nowhere is still never destroyed (a run with
        its spec and no pid is protected) and records itself when it starts."""
        from lab.backends.skypilot import cluster_name_for

        errors: list[str] = []
        try:
            start = process_start_time(pid)
        except Exception:  # noqa: BLE001 — no start time: the pid alone decides (errs alive)
            start = None
        try:
            self.store.write_runtime(
                run_id,
                runner_pid=pid,
                runner_start_time=start,
                cluster=cluster_name_for(run_id, project=spec.project),
            )
        except Exception as e:  # noqa: BLE001
            errors.append(f"_runtime.json: {_safe_error(e)}")
        finally:
            try:
                # Merged into the manifest as read under its lock: the loop's own first write
                # (status running, its first `fleet` figures) may already have landed.
                self.store.update_manifest(
                    run_id,
                    fields_from=lambda cur: {
                        "fleet": (cur.fleet or FleetRuntime()).model_copy(
                            update={"loop_pid": pid, "tasks_total": len(spec.tasks)}
                        )
                    },
                )
            except Exception as e:  # noqa: BLE001
                errors.append(f"manifest: {_safe_error(e)}")
        if errors:
            print(
                f"[lab] fleet run {run_id}: its loop (pid {pid}) started, but recording it failed "
                f"({'; '.join(errors)}); the run stays protected — `lab status {run_id}`",
                file=sys.stderr,
            )
            events.note("fleet.loop_record_failed", job_id=run_id, pid=pid, errors=errors)

    def _ship(self, manifest: JobManifest, spec: FleetSpec, job_dir: Path) -> None:
        """The spec to the run dir, then bundle + worker + spec to R2 (``FleetStore`` keys)."""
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
        text = spec.model_dump_json()
        atomic_write_text(job_dir / SPEC_FILE, text)
        fs = FleetStore(r2, spec.run_id)
        with tempfile.TemporaryDirectory(prefix="lab-fleet-bundle-") as td:
            bundle = build_bundle(self.repo, manifest.code, Path(td))
            r2.upload_file(bundle, fs.bundle_key())
        r2.upload_file(Path(worker.origin), fs.worker_key())
        r2.put_text(fs.spec_key(), text)

    def _end(
        self, job_id: str, *, status: JobState, reason: str, verdict: str, detail: dict[str, Any]
    ) -> JobState:
        """Finalise a non-terminal run (``only_if_active``: a verdict the loop recorded first
        wins), merging ``stopped_reason`` into ``fleet`` as read under the manifest lock."""

        def fleet_update(cur: JobManifest) -> dict[str, Any]:
            if cur.fleet is None:
                return {}
            return {"fleet": cur.fleet.model_copy(update={"stopped_reason": reason})}

        return self.store.update_manifest(
            job_id,
            only_if_active=True,
            fields_from=fleet_update,
            status=status,
            ended_at=now(),
            end_reason=redact(reason)[:300],
            teardown_status=verdict,
            teardown_detail=detail,
        ).status

    def _fail_unstarted(self, run_id: str, reason: str) -> None:
        self._end(
            run_id,
            status=JobState.failed,
            reason=reason,
            verdict=TEARDOWN_CONFIRMED,
            detail={"status": TEARDOWN_CONFIRMED, "via": _NOTHING_RENTED},
        )

    def _end_unstarted_cancelled(self, run_id: str) -> None:
        self._end(
            run_id,
            status=JobState.cancelled,
            reason=f"{CANCELLED} before its loop started",
            verdict=TEARDOWN_CONFIRMED,
            detail={"status": TEARDOWN_CONFIRMED, "via": _NOTHING_RENTED},
        )
        print(
            f"[lab] fleet run {run_id} was cancelled before its loop started: nothing was rented",
            file=sys.stderr,
        )
        events.note("fleet.cancelled_before_spawn", job_id=run_id)

    # -- status --------------------------------------------------------------------------------
    def status(self, job_id: str) -> JobState:
        """The run's state; cheap while the loop lives (a manifest read and a pid probe).

        A non-terminal run whose loop is gone (:func:`finalize_due`) is cleaned up after here:
        one bounded destroy round over the run's own rentals per poll, under the run's lock
        (a concurrent poller gets the current state back at once), until the teardown is
        confirmed, definitively failed, or :data:`_FINALIZE_ATTEMPTS` rounds have not confirmed
        it; then the run ends ``failed``/``fleet loop died`` (``cancelled`` when a stop had been
        requested) with that verdict as its ``teardown_status``.

        A read path, so it never raises over the cleanup: whatever goes wrong there is one stderr
        line and the recorded state. A run protected because its loop may be running unrecorded
        (:func:`fleet_unrecorded`) gets one stderr line naming ``lab cancel``."""
        m = self.store.read_manifest(job_id)
        if m.status in _TERMINAL:
            return m.status
        if not finalize_due(self.store, m):
            if fleet_unrecorded(self.store, m):
                print(
                    f"[lab] fleet run {job_id}: no loop is recorded for it "
                    f"{_age_s(m) / 60:.0f} min after submit — one may be running unrecorded, so "
                    f"its machines are protected and never destroyed automatically; "
                    f"`lab cancel {job_id}` stops it and destroys its own rentals",
                    file=sys.stderr,
                )
            return m.status
        try:
            return self._finalize_dead(job_id, cancelled=False)
        except Exception as e:  # noqa: BLE001 — a read path: report, keep the recorded state
            print(
                f"[lab] fleet run {job_id}: could not clean up after its dead loop "
                f"({_safe_error(e)}); state as recorded — the next poll retries, or run "
                "`lab reconcile`",
                file=sys.stderr,
            )
            events.note("fleet.finalize_error", job_id=job_id, error=_safe_error(e))
            return self.store.read_manifest(job_id).status

    def _finalize_dead(self, job_id: str, *, cancelled: bool) -> JobState:
        with self._run_lock(job_id, blocking=False) as held:
            m = self.store.read_manifest(job_id)
            if not held:
                events.note("fleet.finalize_busy", job_id=job_id)
                return m.status  # another poller is on it
            if m.status in _TERMINAL:
                return m.status
            return self._finalize_locked(m, cancelled=cancelled)

    def _finalize_locked(self, m: JobManifest, *, cancelled: bool) -> JobState:
        job_id = m.job_id
        loop_started = fleet_loop_alive(self.store, m) is not None
        stop_requested = cancelled or self._stop_requested(job_id)
        if stop_requested:
            status, reason = JobState.cancelled, CANCELLED
        else:
            status, reason = JobState.failed, (LOOP_DIED if loop_started else LOOP_NEVER_STARTED)

        verdict: str
        detail: dict[str, Any]
        spec = self.read_spec(job_id)
        if spec is None:
            if loop_started:
                verdict, detail = "unknown", {
                    "status": "unknown",
                    "via": "none",
                    "error": f"{SPEC_FILE} is unreadable, so this run's rentals cannot be named; "
                    "nothing was destroyed — run `lab reconcile`",
                }
            else:  # the spec is written before the spawn: no spec and no pid, no loop ever ran
                verdict, detail = TEARDOWN_CONFIRMED, {
                    "status": TEARDOWN_CONFIRMED, "via": _NOTHING_RENTED,
                }
            return self._finish(job_id, status, reason, verdict, detail)

        progress = _read_runtime(self.store, job_id).get(FINALIZE_STATE) or {}
        attempts = int(progress.get("attempts") or 0)
        if attempts >= self._finalize_attempts:
            # Every round this run gets was started (some may have been killed mid-way by a
            # caller's timeout): record the last thing known rather than spend another.
            detail = dict(progress.get("detail") or {"via": "fleet destroy round"})
            detail.update(
                status="unknown",
                note=f"not confirmed after {attempts} round(s) — run `lab reconcile`",
            )
            return self._finish(job_id, status, reason, "unknown", detail)
        last_at = progress.get("last_at")
        if last_at is not None and self._wall() - float(last_at) < self._finalize_spacing_s:
            return m.status  # the last round was moments ago; the next poll re-checks

        attempts += 1
        # Counted before any Vast call, so a round killed by a caller's timeout still counts.
        self.store.write_runtime(
            job_id,
            **{FINALIZE_STATE: {**progress, "attempts": attempts, "last_at": self._wall()}},
        )
        verdict, detail = self._round(job_id, spec)
        detail["round"] = attempts
        # The wall time an earlier round first read the run's listing empty (None: none did,
        # or a later one listed a rental again: the count starts over, as in the loop).
        empty_at = progress.get("empty_at")
        if verdict == TEARDOWN_CONFIRMED:
            wait = self._empty_listing_pending(job_id, empty_at)
            if wait is not None:
                verdict = "unknown"
                detail.update(status="unknown", pending=wait)
                empty_at = self._wall() if empty_at is None else empty_at
        elif detail.get("remaining"):
            empty_at = None
        if verdict == "unknown" and attempts < self._finalize_attempts:
            # `last_at` = the round's *end*: the spacing runs from here, so the last confirming
            # re-list comes at least (attempts - 1) x spacing after this round's destroys.
            pending = {"attempts": attempts, "last_at": self._wall(), "detail": detail,
                       "empty_at": empty_at}
            self.store.write_runtime(job_id, **{FINALIZE_STATE: pending})
            why = detail.get("pending") or (detail.get("errors") or ["still listed"])[-1]
            print(
                f"[lab] fleet run {job_id}: its loop is gone and its machines are not confirmed "
                f"destroyed yet (round {attempts}/{self._finalize_attempts}: {why}); the next "
                "`lab status`/`lab wait` poll re-checks",
                file=sys.stderr,
            )
            events.note("fleet.finalize_pending", job_id=job_id, round=attempts)
            return m.status
        return self._finish(job_id, status, reason, verdict, detail)

    def _empty_listing_pending(self, job_id: str, empty_at: float | None) -> str | None:
        """Why a readable listing without any of the run's rentals does not confirm its
        teardown yet; ``None`` when it does. The loop's own rule (``FleetLoop._finalize``,
        final review I-B): a just-created instance missing from the listing is no evidence it
        is gone until :data:`~lab.fleet.decide.NEW_RENTAL_GRACE_S` after its create, and a
        create whose outcome is unknown (an open machine with no instance id) needs a second
        empty listing -- here a later round, at least the spacing later. ``empty_at``: when an
        earlier round read it empty.

        No state file means the loop rented nothing: it writes the state before every create.
        One that cannot be read may hold a rental of any age, so it fails toward checking
        again: a second empty listing at least the grace after the first."""
        from lab.fleet.decide import NEW_RENTAL_GRACE_S

        path = self._path(job_id, STATE_FILE)
        if not path.exists():
            return None
        state = self.read_state(job_id)
        wall = self._wall()
        if state is None:
            if empty_at is not None and wall - float(empty_at) >= NEW_RENTAL_GRACE_S:
                return None
            return (f"{STATE_FILE} is unreadable, so a rental too new to be listed cannot be "
                    "ruled out: an empty listing is confirmed only when it is read again "
                    f"{NEW_RENTAL_GRACE_S}s later")
        at = datetime.fromtimestamp(wall, timezone.utc)
        newest = max(state.machines.values(), key=lambda x: x.rented_at, default=None)
        if newest is not None:
            age = (at - newest.rented_at).total_seconds()
            if age < NEW_RENTAL_GRACE_S:
                return (f"{newest.key} was rented {max(age, 0.0):.0f}s ago: an instance that "
                        f"new may not be listed yet ({NEW_RENTAL_GRACE_S}s grace)")
        unknown = sorted(k for k, x in state.machines.items()
                         if x.ended_at is None and x.instance_id is None)
        if unknown and empty_at is None:
            return (f"{', '.join(unknown)}: create outcome unknown (no instance id), so one "
                    "empty listing is not enough: the next round reads it again")
        return None

    def _round(self, job_id: str, spec: FleetSpec) -> tuple[str, dict[str, Any]]:
        """One destroy round under one deadline, over every provider the run's spec names
        (Vast's, RunPod's and Salad's clients through :func:`_vast_fleet`/:func:`_runpod_fleet`/
        :func:`_salad_fleet`, bounded by the round's deadline -- Salad's on the run's pinned org
        and project, R19; any other through :func:`~lab.fleet.providers.build_providers`).
        Building each client is inside the guard: no key, no ``vastai-sdk``, or a Salad scope
        that is not pinned or that this process's ``SALAD_ORG``/``SALAD_PROJECT`` contradict
        makes the round ``unknown``, carrying the error, never a raise -- and the other
        providers' rentals are still destroyed."""
        from lab.fleet.providers import build_providers, provider_title
        from lab.fleet.providers.salad import scope_refusal

        deadline = self._clock() + _FINALIZE_BUDGET_S
        clients: dict[str, Provider] = {}
        unavailable: dict[str, str] = {}
        for name in spec.providers:
            try:
                if name == "vast":
                    clients[name] = _vast_fleet(deadline=deadline, clock=self._clock)
                elif name == "runpod":
                    clients[name] = _runpod_fleet(deadline=deadline, clock=self._clock)
                elif name == "salad":
                    why = scope_refusal(spec.salad_org, spec.salad_project)
                    if why is not None:  # never the environment's scope for a run's groups
                        raise RuntimeError(why)
                    clients[name] = _salad_fleet(
                        org=spec.salad_org, project=spec.salad_project,
                        priority=spec.salad_priority, deadline=deadline, clock=self._clock)
                else:
                    clients[name] = build_providers(
                        [name], salad_priority=spec.salad_priority)[name]
            except Exception as e:  # noqa: BLE001 — unreadable is a verdict (unknown)
                unavailable[name] = (
                    f"{provider_title(name)} client unavailable: {_safe_error(e)}")
        return destroy_round(clients, job_id, spec.project, clock=self._clock,
                             deadline=deadline, unavailable=unavailable)

    def _finish(
        self, job_id: str, status: JobState, reason: str, verdict: str, detail: dict[str, Any]
    ) -> JobState:
        if verdict != TEARDOWN_CONFIRMED:
            from lab.fleet.providers import provider_title

            spec = self.read_spec(job_id)
            where = ", ".join(provider_title(n) for n in (spec.providers if spec else ["vast"]))
            print(
                f"[lab] fleet run {job_id}: teardown {verdict} — its machines may still be "
                f"billing; verify on {where} and run `lab reconcile`",
                file=sys.stderr,
            )
        events.note("fleet.finalized_dead_loop", job_id=job_id, teardown=verdict, reason=reason)
        return self._end(job_id, status=status, reason=reason, verdict=verdict, detail=detail)

    # -- cancel --------------------------------------------------------------------------------
    def cancel(self, job_id: str) -> JobState:
        """Ask the loop to stop (the ``fleet_stop`` marker, honoured on its next tick) and wait a
        bounded time for its verdict.

        With no loop recorded yet and the run inside its start grace, the marker is all: the
        submit still running checks it under the run's lock before it spawns, and ends the run
        ``cancelled`` itself — this call returns the non-terminal state rather than declare a
        run clean that a submit is about to start. A dead loop is cleaned up here, by the same
        rules and bounded round as :meth:`status`."""
        m = self.store.read_manifest(job_id)
        if m.status in _TERMINAL:
            return m.status
        atomic_write_text(
            self._path(job_id, STOP_FILE),
            json.dumps({"requested_at": now().isoformat(), "reason": CANCELLED}),
        )
        self.store.write_runtime(job_id, cancelling=True)
        alive = fleet_loop_alive(self.store, m)
        if alive is None and _age_s(m) <= _LOOP_START_GRACE_S:
            print(
                f"[lab] fleet run {job_id}: stop recorded before its loop was started — the "
                "submit will not start it; `lab wait` for the verdict",
                file=sys.stderr,
            )
            return m.status
        if alive:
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
        return self._finalize_dead(job_id, cancelled=True)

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
