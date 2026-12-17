"""The fleet loop: the detached laptop-side process that runs one fleet run to its end.

``python -m lab.fleet.loop <run_id>`` is spawned by :class:`lab.backends.fleet.FleetBackend`
(cwd = the repo, ``LAB_FLEET_HOME`` = the job store). It is the only thing that rents machines
and the only writer of the run's progress. Every tick (``spec.tick_s``) it:

1. reads the world — the run's own rentals (:meth:`VastFleet.instances_for_run`, the anchored
   label match: never the account-wide listing, which holds other experiments' machines), every
   machine's status and every running attempt's result (:class:`FleetStore`);
2. verifies uploaded results — every file against the record's sha256 and size, then the
   optional ``spec.verifier`` (``path/to/file.py:func(result_dir) -> bool``, stdlib-only, loaded
   from the repo) — inside a per-tick time bound, so a slow download never stalls a tick;
3. folds that in (:func:`~lab.fleet.decide.apply_observation`), refreshes offers (at most every
   :data:`OFFER_REFRESH_S`), asks :func:`~lab.fleet.decide.decide` and carries the actions out;
4. writes every live machine's assignment (fresh ``loop_heartbeat_at``, current ``deadline_at``:
   the worker's dead-man and deadline hang on it), then persists ``fleet_state.json`` and
   ``fleet_decisions.jsonl`` (locally and in R2) and ``manifest.fleet``.

The decision core is pure and has the money rules; this module keeps the IO honest for it:

* **Time** is the loop's own: the wall clock read once at start, advanced by an elapsed clock
  (:func:`elapsed_clock`: ``CLOCK_BOOTTIME`` on Linux, so a laptop's sleep still counts). A wall
  clock that jumps afterwards cannot make every healthy box look past its deadline; the
  divergence is logged. Each tick uses one ``now`` for the observation, the decisions and the
  record of what was done.
* **Rentals are proved by label, and an unknown create is never forgotten.** A create whose
  outcome is unknown (timeout, an unreadable reply) is recorded with its slice committed and
  adopted when the label sweep finds it; only Vast's definite refusal records nothing. The state
  is written to disk *before* each create call. A listed instance of this run that no machine of
  the state holds is destroyed on sight.
* **Nothing secret leaves the laptop.** Machines get only pre-signed R2 URLs, signed for the
  machine's whole possible life (capped at ``spec.max_run_s``, which its deadline never passes,
  and R2's 7 days); ``create_instance(env=...)`` is empty (it is visible to the whole account);
  nothing from ``CONTAINER_*``/``LAB_FLEET_END_CMD`` is forwarded. Decision texts are scrubbed of
  URL query strings only — never passed through ``lab.redact``, which masks every ``*_key``
  field (``machine_key`` included).
* **Ending.** On ``StopAll`` (work done, budget, ``fleet_stop``, a run ended elsewhere, a
  signal, repeated tick errors) every machine is told to release and destroyed by id, and the
  run's own listing is re-read up to :data:`TEARDOWN_ROUNDS` times, :data:`TEARDOWN_SPACING_S`
  apart, destroying whatever is still listed. ``teardown_status`` is ``succeeded`` only on a
  readable empty listing (``failed`` on a definitive refusal, else ``unknown``) and lands in the
  same manifest write as the terminal status: ``succeeded`` iff every task verified, else
  ``failed`` (``cancelled`` for a stop request) with ``end_reason`` naming verified/total.

Imports neither ``vastai-sdk`` nor ``boto3`` at module scope.
"""

from __future__ import annotations

import functools
import importlib.util
import os
import re
import shlex
import shutil
import signal
import sys
import tarfile
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import FrameType
from typing import Any, Literal, TypeVar

from lab._util import atomic_write_text, process_start_time
from lab.backends.fleet import (
    CANCELLED,
    DECISIONS_FILE,
    HOME_ENV,
    SPEC_FILE,
    STATE_FILE,
    STOP_FILE,
    TASKS_DIR,
    TEARDOWN_CONFIRMED,
    BoundedClient,
    fleet_loop_alive,
    teardown_verdict,
)
from lab.fleet.coord import FleetStore
from lab.fleet.decide import (
    NEW_RENTAL_GRACE_S,
    Action,
    Assign,
    Destroy,
    Extend,
    Observation,
    Release,
    Rent,
    StopAll,
    adopt_instance,
    apply_action,
    apply_observation,
    decide,
    initial_state,
)
from lab.fleet.model import (
    Assignment,
    Decision,
    FleetRuntime,
    FleetSpec,
    FleetState,
    FleetTask,
    MachinePhase,
    MachineRecord,
    MachineStatus,
    ResultRecord,
    TaskState,
)
from lab.fleet.onstart import build_onstart, worker_args
from lab.fleet.vast import Offer, VastFleet, fleet_label, vast_gpu_name
from lab.models import JobManifest, JobState
from lab.placement import DeadHostMemo, machine_key
from lab.store import JobStore

#: Offer searches at most this often (Vast politeness, Global Constraints).
OFFER_REFRESH_S = 120.0
#: Destroy-and-re-list rounds after a stop, and the wait between them. Vast keeps listing a
#: deleted instance ~10-13 s (spike), so one round's re-list comes well after its destroys.
TEARDOWN_ROUNDS = 5
TEARDOWN_SPACING_S = 30.0
#: R2's limit on a pre-signed URL's life (SigV4: 7 days).
R2_URL_MAX_S = 604800
#: A machine's URLs outlive its capped life by this much (signing happens a little after the
#: rent's ``now``; the worker's last status PUTs come after its deadline).
URL_SLACK_S = 3600
#: Per-tick bound on downloading and verifying results, at most a fifth of the lease.
VERIFY_BUDGET_MAX_S = 60.0
#: A wall clock this far from the loop's own time is reported (each time it moves this much).
CLOCK_DIVERGENCE_S = 60.0
#: Consecutive failing ticks before the loop stops the run rather than keep paying for it.
MAX_TICK_ERRORS = 3
#: ``teardown_detail.via`` of the loop's own end. Deliberately unlike everything the backend's
#: dead-loop cleanup writes (``fleet destroy round …``, ``none…``) and its ``end_reason`` markers
#: (``fleet loop died``/``fleet loop never started``): the evaluation harness reads those as "the
#: loop died, the run measured nothing", so a healthy end must never carry one.
LOOP_TEARDOWN_VIA = "fleet loop teardown"
LOOP_NOTHING_RENTED_VIA = "fleet loop: nothing was rented"
LOOP_UNNAMED_VIA = "fleet loop: the run's rentals cannot be named (run `lab reconcile`)"
#: Vast client knobs for the loop: one attempt per request (a retried create could be answered
#: "offer gone" by the rental the first attempt made) and our own bound on every call.
VAST_CALL_TIMEOUT_S = 45.0
VAST_CALL_BOUND_S = 60.0

_TERMINAL = frozenset(
    {
        JobState.succeeded, JobState.failed, JobState.cancelled,
        JobState.timed_out, JobState.preempted,
    }
)
_URL_QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")
_CUDA_TAG = re.compile(r"cuda[-_:]?(\d+)\.(\d+)", re.IGNORECASE)

#: Names of the signals received (set by :func:`main`'s handlers, read every tick).
_SIGNALS: list[str] = []

T = TypeVar("T")


# ------------------------------------------------------------------------------- small helpers


def elapsed_clock() -> float:
    """Seconds on a clock that never jumps and keeps counting while the laptop sleeps:
    ``CLOCK_BOOTTIME`` on Linux, ``CLOCK_MONOTONIC`` on macOS (whose ``time.monotonic`` stops in
    sleep), else ``time.monotonic``. A clock that stopped in sleep would under-count what the
    machines billed meanwhile."""
    boot = getattr(time, "CLOCK_BOOTTIME", None)
    if boot is not None:
        return time.clock_gettime(boot)
    if sys.platform == "darwin":
        return time.clock_gettime(time.CLOCK_MONOTONIC)
    return time.monotonic()


def task_command(command: str) -> str:
    """The command a worker runs, without a leading ``uv run``: the worker already runs every
    task as ``uv run --frozen --no-default-groups --project <uv_project> <command>``, so a
    command given as ``uv run python x.py`` would be wrapped twice. Flags after ``uv run`` stay
    (they become the worker's ``uv run`` flags)."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return command
    if tokens[:2] == ["uv", "run"]:
        return shlex.join(tokens[2:])
    return command


def scrub(text: str) -> str:
    """``text`` with every URL's query string (a pre-signed signature) cut. Deliberately not
    ``lab.redact``, which would mask every ``*_key`` field (``machine_key`` included)."""
    return _URL_QUERY.sub(r"\1?<query-redacted>", text)


def _min_cuda(image: str) -> float | None:
    """The CUDA version an image tag names (``…:cuda-12.8.1-auto`` → 12.8): offers must support
    it (``cuda_max_good``), or the image cannot start."""
    m = _CUDA_TAG.search(image)
    return float(f"{m.group(1)}.{m.group(2)}") if m else None


def _safe_dir(task_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._=,+-]", "_", task_id)
    return "_" if cleaned in ("", ".", "..") else cleaned


def _bounded(fn: Callable[[], T], timeout_s: float) -> tuple[bool, T | None]:
    """Run ``fn`` in a daemon thread for at most ``timeout_s``: ``(True, value)`` when it
    returned, ``(False, None)`` when it did not (it is abandoned, and nothing it does later is
    trusted). Exceptions propagate."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001 — re-raised in the caller
            box["error"] = e

    t = threading.Thread(target=run, name="lab-fleet-verify", daemon=True)
    t.start()
    t.join(max(0.0, timeout_s))
    if t.is_alive():
        return False, None
    if "error" in box:
        raise box["error"]
    return True, box.get("value")


def _log(msg: str) -> None:
    """One stderr line (the loop's log file). Never raises."""
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        print(f"{stamp} lab-fleet-loop: {scrub(msg)}", file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001
        pass


def _load_verifier(repo: Path, ref: str) -> Callable[[Path], Any]:
    """``path/to/file.py:func`` (relative to the repo) → the function, loaded from the file
    alone (``spec_from_file_location``): it runs in the loop's environment, not the task's."""
    path_s, sep, func = ref.rpartition(":")
    if not sep or not path_s or not func:
        raise ValueError(f"verifier {ref!r} is not path/to/file.py:func")
    path = (repo / path_s).resolve()
    if not path.is_file():
        raise ValueError(f"verifier file {path_s} does not exist in {repo}")
    spec = importlib.util.spec_from_file_location(f"lab_fleet_verifier_{uuid.uuid4().hex}", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"verifier file {path_s} cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fn = getattr(module, func, None)
    if not callable(fn):
        raise ValueError(f"verifier {ref!r}: {func} is not a function in {path_s}")
    return fn  # type: ignore[no-any-return]


def _extract_listed(tar_path: Path, dest: Path, names: set[str]) -> None:
    """Extract only the regular files the result record lists (the data filter refuses
    anything that would land outside ``dest``)."""
    with tarfile.open(tar_path) as t:
        members = [m for m in t.getmembers() if m.isfile() and m.name in names]
        t.extractall(dest, members=members, filter="data")


def _files_match(root: Path, record: ResultRecord) -> bool:
    import hashlib

    for rel, digest in record.files.items():
        p = (root / rel).resolve()
        if root.resolve() not in p.parents or not p.is_file():
            return False
        if p.stat().st_size != digest.bytes:
            return False
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != digest.sha256:
            return False
    return True


def _headline(reason: str) -> str:
    """The short cause an ``end_reason`` leads with."""
    if reason.startswith("budget exhausted") or (
        reason.startswith("spent $") and "budget" in reason
    ):
        return "budget exhausted"
    if reason.startswith("committed $"):
        return "stopped to protect the budget"
    if reason.startswith("all ") and "tasks terminal" in reason:
        return "tasks failed"
    return reason


@dataclass(frozen=True)
class _Stop:
    """Why the loop is stopping from outside the decision core. ``status`` is the terminal
    status unless every task verified; ``None`` leaves an already-terminal manifest alone."""

    status: JobState | None
    reason: str


class _StartRefused(Exception):
    pass


# ------------------------------------------------------------------------------- the loop


class FleetLoop:
    def __init__(
        self,
        run_id: str,
        *,
        home: Path,
        repo: Path,
        vast: VastFleet,
        store: FleetStore,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
        wall: Callable[[], float],
        memo: DeadHostMemo | None,
        max_ticks: int | None,
        teardown_sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.run_id = run_id
        self.jobs = JobStore(Path(home))
        self.job_dir = self.jobs.job_dir(run_id)
        self.repo = Path(repo)
        self.vast = vast
        self.fs = store
        self.clock = clock
        self.sleep = sleep
        # teardown's spacing is what lets Vast's listing catch up with a destroy: it is kept even
        # after a signal (which cuts the tick sleeps short), or five instant rounds would read a
        # just-destroyed rental as still there and report a clean teardown as "unknown"
        self.teardown_sleep = teardown_sleep if teardown_sleep is not None else sleep
        self.wall = wall
        self.memo = memo if memo is not None else DeadHostMemo.for_home(Path(home))
        self.max_ticks = max_ticks
        self.pid = os.getpid()
        self._t0_wall = wall()
        self._t0_clock = clock()
        self._drift_reported = 0.0
        self._offers: list[Offer] | None = None
        self._offers_at: float | None = None
        self._offers_empty_noted = False
        self._rows: dict[int, dict[str, Any]] = {}
        self._decisions: list[Decision] = []
        self._written: set[str] = set()
        self._verified_dirs: dict[tuple[str, int], Path] = {}
        self._verifier: Callable[[Path], Any] | None = None
        self._decisions_dirty = False
        self.spec: FleetSpec
        self.dspec: FleetSpec
        self.state: FleetState

    # -- time ------------------------------------------------------------------------------
    def now(self) -> datetime:
        """The loop's time: the wall clock at start plus elapsed time since (see module doc)."""
        return datetime.fromtimestamp(
            self._t0_wall + (self.clock() - self._t0_clock), tz=timezone.utc
        )

    def _check_clock(self, now: datetime) -> None:
        drift = self.wall() - now.timestamp()
        if abs(drift - self._drift_reported) <= CLOCK_DIVERGENCE_S:
            return
        self._drift_reported = drift
        self._note(
            now,
            f"the wall clock reads {drift:+.0f}s from the loop's own time (the wall clock at "
            "start plus elapsed time): the loop keeps its own time, so a wall-clock jump cannot "
            "move a machine's deadline or make a healthy one look past it",
            {"drift_s": drift},
        )

    # -- small records -----------------------------------------------------------------------
    def _record(
        self,
        now: datetime,
        kind: Literal["rent", "release", "assign", "extend", "destroy", "stop_all", "skip"],
        target: str | None,
        reason: str,
        numbers: Mapping[str, float] | None = None,
    ) -> None:
        self._decisions.append(Decision(
            at=now, kind=kind, target=target, reason=scrub(reason)[:2000],
            numbers=dict(numbers or {}),
        ))

    def _note(self, now: datetime, reason: str, numbers: Mapping[str, float] | None = None) -> None:
        _log(reason)
        self._record(now, "skip", None, reason, numbers)

    # -- startup -------------------------------------------------------------------------------
    def _load_spec(self) -> FleetSpec:
        path = self.job_dir / SPEC_FILE
        try:
            return FleetSpec.model_validate_json(path.read_text())
        except (OSError, ValueError) as local_err:
            try:
                text = self.fs.r2.get_text(self.fs.spec_key())
            except Exception as e:  # noqa: BLE001
                raise _StartRefused(f"the run's spec is unreadable ({local_err}; R2: {e})") from e
            if text is None:
                raise _StartRefused(f"the run's spec is unreadable ({local_err})") from local_err
            return FleetSpec.model_validate_json(text)

    def _load_state(self) -> FleetState:
        """The state a previous loop of this run left (a restart), else a fresh one."""
        path = self.job_dir / STATE_FILE
        if not path.exists():
            return initial_state(self.spec)
        try:
            st = FleetState.model_validate_json(path.read_text())
        except (OSError, ValueError) as e:
            raise _StartRefused(f"{STATE_FILE} is unreadable: {e}") from e
        if st.spec_digest != self.spec.digest():
            raise _StartRefused(f"{STATE_FILE} belongs to a different spec")
        return st

    def _record_pid(self, now: datetime) -> None:
        """Record this process as the run's loop — runtime and manifest — and move the run to
        ``running``. Raises when either write fails: then nothing may be rented."""
        from lab.backends.skypilot import cluster_name_for

        self.jobs.write_runtime(
            self.run_id,
            runner_pid=self.pid,
            runner_start_time=process_start_time(self.pid),
            cluster=cluster_name_for(self.run_id, project=self.spec.project),
        )

        def fields(cur: JobManifest) -> dict[str, Any]:
            fleet = (cur.fleet or FleetRuntime()).model_copy(update={
                "loop_pid": self.pid,
                "tasks_total": len(self.spec.tasks),
                "loop_heartbeat_at": now,
            })
            out: dict[str, Any] = {"fleet": fleet}
            if cur.status is JobState.queued:
                out["status"] = JobState.running
            if cur.started_at is None:
                out["started_at"] = now
            return out

        m = self.jobs.update_manifest(self.run_id, only_if_active=True, fields_from=fields)
        if m.status not in _TERMINAL and (m.fleet is None or m.fleet.loop_pid != self.pid):
            raise OSError("the manifest does not name this loop after recording it")

    def _another_loop(self, m: JobManifest) -> int | None:
        """The pid of a *different* live loop recorded for this run, if any."""
        rt: dict[str, Any] = {}
        try:
            rt = self.jobs.read_runtime(self.run_id)
        except (OSError, ValueError):
            pass
        pid = (m.fleet.loop_pid if m.fleet is not None else None) or rt.get("runner_pid")
        if not pid or int(pid) == self.pid:
            return None
        return int(pid) if fleet_loop_alive(self.jobs, m) else None

    # -- the run -------------------------------------------------------------------------------
    def run(self) -> None:
        now = self.now()
        try:
            self.spec = self._load_spec()
            self.dspec = self._decision_spec(self.spec)
            self.state = self._load_state()
        except _StartRefused as e:
            _log(f"refusing to start: {e}")
            self._end_unstarted(str(e), rented=(self.job_dir / STATE_FILE).exists())
            return
        try:
            m = self.jobs.read_manifest(self.run_id)
        except Exception as e:  # noqa: BLE001
            _log(f"refusing to start: the manifest is unreadable ({e})")
            return
        if m.status in _TERMINAL:
            _log(f"run {self.run_id} is already {m.status.value}: nothing to run")
            if self._ever_rented():
                self._finalize(_Stop(None, f"the run was already {m.status.value}"), now)
            return
        other = self._another_loop(m)
        if other is not None:
            _log(f"refusing to start: loop pid {other} is already running {self.run_id}")
            return
        try:
            self._record_pid(now)
        except Exception as e:  # noqa: BLE001 — unrecorded, the loop must not rent
            _log(f"could not record this loop's pid ({type(e).__name__}: {e}): renting nothing")
            self._refuse(f"fleet loop could not record its pid ({type(e).__name__}: {e})", now)
            return
        if self.spec.verifier:
            try:
                self._verifier = _load_verifier(self.repo, self.spec.verifier)
            except Exception as e:  # noqa: BLE001
                self._refuse(f"verifier {self.spec.verifier} could not be loaded: {e}", now)
                return
        _log(
            f"run {self.run_id}: {len(self.spec.tasks)} task(s), budget "
            f"${self.spec.budget_usd:.2f}, {self.spec.mode.value} mode, pid {self.pid}"
        )
        self._ticks()

    def _ticks(self) -> None:
        ticks = 0
        errors = 0
        while True:
            started = self.clock()
            stop = self._stop_requested()
            try:
                self._tick(stop)
                errors = 0
            except Exception as e:  # noqa: BLE001 — a tick bug must not leave machines unwatched
                errors += 1
                _log(f"tick failed ({errors}/{MAX_TICK_ERRORS}): {type(e).__name__}: {e}\n"
                     + traceback.format_exc())
                if errors >= MAX_TICK_ERRORS:
                    reason = f"fleet loop error: {type(e).__name__}: {e}"
                    self._finalize(_Stop(JobState.failed, reason), self.now(), waited=False)
                    return
            if self.state.stopped_reason is not None:
                self._finalize(stop, self.now())
                return
            ticks += 1
            if self.max_ticks is not None and ticks >= self.max_ticks:
                return
            self.sleep(max(0.0, self.spec.tick_s - (self.clock() - started)))

    def _stop_requested(self) -> _Stop | None:
        if _SIGNALS:
            return _Stop(JobState.failed, f"fleet loop stopped by {_SIGNALS[0]}")
        if (self.job_dir / STOP_FILE).exists():
            return _Stop(JobState.cancelled, CANCELLED)
        try:
            m = self.jobs.read_manifest(self.run_id)
        except Exception:  # noqa: BLE001 — unreadable is not "ended"
            return None
        if m.status in _TERMINAL:
            return _Stop(None, f"the run was ended elsewhere ({m.status.value})")
        return None

    @staticmethod
    def _decision_spec(spec: FleetSpec) -> FleetSpec:
        """The spec the decision core sees: accelerators in Vast's spelling."""
        if not spec.accelerators:
            return spec
        return spec.model_copy(update={
            "accelerators": [vast_gpu_name(a) for a in spec.accelerators],
        })

    def _ever_rented(self) -> bool:
        """Has this run ever sent a create? The state is written to disk before every create
        call, and a rent advances ``next_machine_index`` whatever came of it."""
        return self.state.next_machine_index > 1 or bool(self.state.machines)

    # -- one tick ------------------------------------------------------------------------------
    def _tick(self, stop: _Stop | None) -> None:
        now = self.now()
        self._check_clock(now)
        self._written = set()
        rows = self._list()
        obs = self._observe(rows, now)
        self.state = apply_observation(self.state, obs, self.dspec, now)
        self._keep_verified()
        if stop is not None and self.state.stopped_reason is None:
            self.state = apply_action(self.dspec, self.state, StopAll(stop.reason), now)
            self._record(now, "stop_all", None, stop.reason)
            _log(f"stopping: {stop.reason}")
        offers = None
        if rows is not None and self.state.stopped_reason is None:
            offers = self._current_offers(now)
        for action in decide(self.dspec, self.state, offers, now):
            self._apply(action, now)
        self._write_assignments(now)
        self._persist(now)

    def _list(self) -> list[dict[str, Any]] | None:
        """This run's rentals, or ``None`` when they cannot be read whole (a row without a
        readable id or label counts as unreadable)."""
        try:
            rows = self.vast.instances_for_run(self.run_id, self.spec.project)
        except Exception as e:  # noqa: BLE001 — unreadable is "no news", never "gone"
            _log(f"listing this run's rentals failed: {type(e).__name__}: {e}")
            self._rows = {}
            return None
        by_id: dict[int, dict[str, Any]] = {}
        for r in rows:
            try:
                iid = int(r["id"])
                label = str(r["label"])
            except (KeyError, TypeError, ValueError):
                _log("a listed rental of this run has no readable id: listing unreadable")
                self._rows = {}
                return None
            by_id[iid] = {**r, "id": iid, "label": label}
        self._rows = by_id
        return list(by_id.values())

    @staticmethod
    def _key_of(label: str) -> str:
        """``lab-<slug>-<run_id>-mNN`` → ``mNN`` (the label already matched the run's
        anchored pattern)."""
        return label.rsplit("-", 1)[1]

    def _observe(self, rows: list[dict[str, Any]] | None, now: datetime) -> Observation:
        alive: set[int] | None = None
        keys: dict[int, str] | None = None
        billed: dict[str, float] = {}
        if rows is not None:
            alive, keys = set(), {}
            for row in sorted(rows, key=lambda r: int(r["id"])):
                iid, key = int(row["id"]), self._key_of(str(row["label"]))
                alive.add(iid)
                keys[iid] = key
                if self._place(iid, key, now):
                    dph = VastFleet.billed_dph(row)
                    if dph is not None:
                        billed[key] = dph
        statuses: dict[str, MachineStatus | None] = {}
        for key, m in sorted(self.state.machines.items()):
            if m.ended_at is None:
                statuses[key] = self._read_status(key)
        results, verified = self._read_results(now)
        return Observation(
            statuses=statuses, results=results, verified=verified,
            instances_alive=alive, billed_dph=billed, instance_keys=keys,
        )

    def _place(self, iid: int, key: str, now: datetime) -> bool:
        """Tie a listed instance of this run to its machine: ``True`` when it is (or now is,
        through adoption) the instance of machine ``key``; an instance no machine holds is
        destroyed — it is this run's (the label proves it) and bills outside the budget."""
        m = self.state.machines.get(key)
        if m is not None and m.instance_id == iid:
            return True
        if m is not None and m.instance_id is None:
            try:
                self.state = adopt_instance(self.dspec, self.state, key, iid, now)
            except ValueError as e:
                _log(f"instance {iid} could not be adopted for {key}: {e}")
            else:
                self._record(
                    now, "rent", key,
                    f"adopted instance {iid}: the label sweep found the rental that {key}'s "
                    "create (outcome unknown) made",
                    {"instance_id": float(iid)},
                )
                return True
        if any(o.instance_id == iid for o in self.state.machines.values()):
            return False
        outcome = self.vast.destroy(iid)
        self._record(
            now, "destroy", f"instance {iid}",
            f"instance {iid} carries this run's label ({key}) but no machine of the run holds "
            f"it: destroyed on sight (outcome {outcome})",
            {"instance_id": float(iid)},
        )
        return False

    def _read_status(self, key: str) -> MachineStatus | None:
        try:
            return self.fs.read_status(key)
        except Exception as e:  # noqa: BLE001 — unreadable is "no news"
            _log(f"status of {key} unreadable: {type(e).__name__}: {e}")
            return None

    def _read_results(
        self, now: datetime
    ) -> tuple[dict[tuple[str, int], ResultRecord | None], dict[tuple[str, int], bool]]:
        """Every running attempt's uploaded result, and the verdicts reached within this tick's
        verification budget (a result not verified in time stays pending to the next tick)."""
        results: dict[tuple[str, int], ResultRecord | None] = {}
        verified: dict[tuple[str, int], bool] = {}
        budget_s = min(VERIFY_BUDGET_MAX_S, self.spec.lease_s / 5)
        deadline = self.clock() + budget_s
        for task in sorted(self.state.tasks.values(), key=lambda t: t.task_id):
            for a in task.attempts:
                if a.outcome != "running":
                    continue
                rkey = (task.task_id, a.n)
                try:
                    r = self.fs.read_result(*rkey)
                except Exception as e:  # noqa: BLE001
                    _log(f"result of {task.task_id} attempt {a.n} unreadable: {e}")
                    r = None
                results[rkey] = r
                if r is None or (r.task_id, r.attempt, r.machine_key) != (*rkey, a.machine_key):
                    continue
                if r.exit_code != 0 or r.self_check == "failed":
                    continue  # failed or wrong whatever the files say: nothing to verify
                left = deadline - self.clock()
                if left <= 0:
                    continue
                try:
                    done, out = _bounded(functools.partial(self._verify, r), left)
                except Exception as e:  # noqa: BLE001 — a local fault is not the machine's
                    _log(f"verifying {task.task_id} attempt {a.n} failed locally: {e}")
                    continue
                if not done or out is None:
                    continue
                verdict, files = out
                if verdict is None:
                    continue
                verified[rkey] = verdict
                if verdict and files is not None:
                    self._verified_dirs[rkey] = files
                if not verdict:
                    self._record(
                        now, "skip", a.machine_key,
                        f"{task.task_id} attempt {a.n} from {a.machine_key} failed verification",
                    )
        return results, verified

    def _verify(self, r: ResultRecord) -> tuple[bool | None, Path | None]:
        """``(True, dir)`` when every listed file matches its digest and the verifier accepts
        the dir; ``(False, None)`` for a wrong result; ``(None, None)`` when it could not be
        decided here (R2 or local disk trouble), to retry next tick."""
        staging = self.job_dir / ".staging" / f"{_safe_dir(r.task_id)}-{r.attempt}-{uuid.uuid4().hex[:8]}"
        tar_path = staging / "result.tar.gz"
        try:
            got = self.fs.fetch_result_tar(r.task_id, r.attempt, tar_path)
        except Exception as e:  # noqa: BLE001 — transient: decide next tick
            _log(f"downloading {r.task_id} attempt {r.attempt} failed: {e}")
            shutil.rmtree(staging, ignore_errors=True)
            return None, None
        if got is None:  # the worker writes the tar before the JSON: a JSON without it is wrong
            shutil.rmtree(staging, ignore_errors=True)
            return False, None
        files = staging / "files"
        try:
            _extract_listed(tar_path, files, set(r.files))
        except OSError as e:
            _log(f"extracting {r.task_id} attempt {r.attempt} failed locally: {e}")
            shutil.rmtree(staging, ignore_errors=True)
            return None, None
        except Exception:  # noqa: BLE001 — a corrupt or hostile archive is a wrong result
            shutil.rmtree(staging, ignore_errors=True)
            return False, None
        ok = _files_match(files, r)
        if ok and self._verifier is not None:
            try:
                ok = bool(self._verifier(files))
            except Exception as e:  # noqa: BLE001 — an unverifiable result is not accepted
                _log(f"verifier raised on {r.task_id} attempt {r.attempt}: "
                     f"{type(e).__name__}: {e}")
                ok = False
        if not ok:
            shutil.rmtree(staging, ignore_errors=True)
            return False, None
        return True, files

    def _keep_verified(self) -> None:
        """Move each verified result whose attempt is now ``ok`` into ``tasks/<task_id>/``;
        drop the rest."""
        for (tid, n), files in list(self._verified_dirs.items()):
            task = self.state.tasks.get(tid)
            ok = task is not None and any(a.n == n and a.outcome == "ok" for a in task.attempts)
            if ok:
                dest = self.job_dir / TASKS_DIR / _safe_dir(tid)
                try:
                    if dest.exists():
                        shutil.rmtree(dest)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(files), str(dest))
                except OSError as e:
                    _log(f"keeping the verified output of {tid} failed: {e}")
            shutil.rmtree(files.parent, ignore_errors=True)
            del self._verified_dirs[(tid, n)]

    # -- offers --------------------------------------------------------------------------------
    def _current_offers(self, now: datetime) -> list[Offer] | None:
        """The cached offers, refreshed at most every :data:`OFFER_REFRESH_S` while there is
        pending work; ``None`` when a refresh failed (nothing is rented then)."""
        pending = any(t.state is TaskState.pending for t in self.state.tasks.values())
        stale = self._offers_at is None or self.clock() - self._offers_at >= OFFER_REFRESH_S
        if pending and stale:
            try:
                self._offers = self.vast.search(
                    gpu_names=self.dspec.accelerators,
                    disk_gb=self.spec.disk_gb,
                    dead=self.memo,
                    min_cuda=_min_cuda(self.spec.image),
                )
            except Exception as e:  # noqa: BLE001 — Vast unreadable: rent nothing
                _log(f"offer search failed: {type(e).__name__}: {e}")
                self._offers, self._offers_at = None, None
                return None
            self._offers_at = self.clock()
            if not self._offers and not self._offers_empty_noted:
                self._offers_empty_noted = True
                self._note(
                    now,
                    "no rentable offer matches "
                    f"{', '.join(self.dspec.accelerators or ['any GPU'])} (single GPU, "
                    f"reliability >= 0.95, disk >= {self.spec.disk_gb} GB, bandwidth <= "
                    "$0.02/GB): waiting for one",
                )
            elif self._offers:
                self._offers_empty_noted = False
        return list(self._offers) if self._offers is not None else []

    def _drop_offer(self, offer: Offer) -> None:
        if self._offers is not None:
            self._offers = [o for o in self._offers if o.offer_id != offer.offer_id]

    # -- acting --------------------------------------------------------------------------------
    def _apply(self, action: Action, now: datetime) -> None:
        if isinstance(action, StopAll):
            self.state = apply_action(self.dspec, self.state, action, now)
            self._record(now, "stop_all", None, action.reason)
            _log(f"stopping: {action.reason}")
        elif isinstance(action, Destroy):
            m = self.state.machines[action.machine_key]
            if action.strike:
                self._strike(m)
            outcome: Literal["confirmed", "failed", "unknown"] = (
                self.vast.destroy(m.instance_id) if m.instance_id is not None else "unknown"
            )
            self.state = apply_action(
                self.dspec, self.state, action, now, destroy_outcome=outcome
            )
            self._record(
                now, "destroy", action.machine_key,
                f"{action.reason} -> destroy {outcome}",
                {"instance_id": float(m.instance_id or 0), "strike": float(action.strike)},
            )
        elif isinstance(action, Release):
            if action.strike:
                self._strike(self.state.machines[action.machine_key])
            self.state = apply_action(self.dspec, self.state, action, now)
            self._record(now, "release", action.machine_key, action.reason,
                         {"strike": float(action.strike)})
        elif isinstance(action, Extend):
            self.state = apply_action(self.dspec, self.state, action, now)
            self._record(now, "extend", action.machine_key, action.reason,
                         {"add_usd": action.add_usd})
        elif isinstance(action, Assign):
            self._assign(action, now)
        elif isinstance(action, Rent):
            self._rent(action, now)

    def _strike(self, m: MachineRecord) -> None:
        """A strike on the physical host in ``DeadHostMemo`` (advisory; never raises). The
        machine id is read from this tick's listing while the instance still exists, else
        from the offer it was rented from."""
        row = self._rows.get(m.instance_id) if m.instance_id is not None else None
        mid: Any = row.get("machine_id") if row is not None else None
        try:
            host = int(mid) if mid is not None else m.vast_machine_id
        except (TypeError, ValueError):
            host = m.vast_machine_id
        self.memo.record(machine_key("vast", host))

    def _assign(self, action: Assign, now: datetime) -> None:
        m = self.state.machines[action.machine_key]
        assignment = self._assignment(m, now, run=(action.task_id, action.attempt))
        try:
            self.fs.write_assignment(m.key, assignment)
        except Exception as e:  # noqa: BLE001 — never apply an Assign the worker cannot see
            self._record(
                now, "skip", m.key,
                f"not assigned: writing {action.task_id} attempt {action.attempt} for {m.key} "
                f"failed ({type(e).__name__}: {e}); retried next tick",
            )
            return
        self._written.add(m.key)
        self.state = apply_action(self.dspec, self.state, action, now)
        self._record(now, "assign", m.key, action.reason, {"attempt": float(action.attempt)})

    def _rent(self, action: Rent, now: datetime) -> None:
        stop = self._stop_requested()
        if stop is not None:
            self._record(now, "skip", None, f"not renting: {stop.reason}")
            return
        index = self.state.next_machine_index
        key = f"m{index:02d}"
        offer = action.offer
        # What the state will hold if the outcome is unknown: its deadline is the box's own.
        pending = apply_action(self.dspec, self.state, action, now, rent_unknown=True)
        try:
            onstart = self._onstart(key, self._worker_deadline(pending.machines[key]))
        except Exception as e:  # noqa: BLE001 — nothing was sent: nothing can exist
            self._drop_offer(offer)
            self._record(now, "skip", key, f"not renting offer {offer.offer_id}: the onstart "
                         f"could not be built ({type(e).__name__}: {e})")
            return
        before = self.state
        # Written ahead: from the moment the call is sent a rental may exist and bill.
        self.state = pending
        self._save_state_local()
        result = self.vast.rent(
            offer,
            label=fleet_label(self.run_id, index, project=self.spec.project),
            image=self.spec.image,
            disk_gb=self.spec.disk_gb,
            onstart=onstart,
            env={},  # visible to the whole account: never anything secret
        )
        numbers = {
            "offer_id": float(offer.offer_id), "dph": offer.dph_total,
            "slice_usd": action.slice_usd,
        }
        if result.instance_id is not None:
            self.state = apply_action(
                self.dspec, before, action, now, instance_id=result.instance_id
            )
            numbers["instance_id"] = float(result.instance_id)
            self._record(now, "rent", key, f"{action.reason} -> instance {result.instance_id}",
                         numbers)
        elif result.refused:
            self.state = apply_action(self.dspec, before, action, now)
            self._drop_offer(offer)
            self._record(now, "rent", key, f"{action.reason} -> refused by Vast, nothing "
                         f"created ({result.error})", numbers)
        else:
            self._drop_offer(offer)
            self._record(
                now, "rent", key,
                f"{action.reason} -> outcome unknown ({result.error}): its slice stays "
                "committed until the label sweep finds the rental or two listings show nothing",
                numbers,
            )

    # -- what machines are told ----------------------------------------------------------------
    @property
    def _life_cap_s(self) -> float:
        """The longest a machine may live: ``max_run_s``, within its URLs' life."""
        return float(min(self.spec.max_run_s, R2_URL_MAX_S - URL_SLACK_S))

    @property
    def _url_ttl_s(self) -> int:
        """Every pre-signed URL outlives the machine that holds it (whose life is capped)."""
        return int(min(R2_URL_MAX_S, self._life_cap_s + URL_SLACK_S))

    def _worker_deadline(self, m: MachineRecord) -> datetime:
        """The deadline a machine is told: its slice's, never past its capped life."""
        cap = datetime.fromtimestamp(
            m.rented_at.timestamp() + self._life_cap_s, tz=timezone.utc
        )
        return min(m.deadline_at, cap)

    def _onstart(self, key: str, deadline: datetime) -> str:
        ttl = self._url_ttl_s
        args = worker_args(
            machine_key=key,
            assign_url=self.fs.presign_get(self.fs.assign_key(key), ttl),
            status_url=self.fs.presign_put(self.fs.status_key(key), ttl),
            deadline_epoch=deadline.timestamp(),
            deadman_s=float(self.spec.deadman_s),
            run_id=self.run_id,
        )
        return build_onstart(self.fs.presign_get(self.fs.worker_key(), ttl), args)

    def _task(self, task_id: str) -> FleetTask:
        return next(t for t in self.spec.tasks if t.task_id == task_id)

    def _assignment(
        self,
        m: MachineRecord,
        now: datetime,
        *,
        run: tuple[str, int] | None = None,
        release: bool = False,
    ) -> Assignment:
        """Machine ``m``'s instruction: ``release``, ``run`` (``run``: the task and attempt —
        the same object keys on every re-issue, freshly signed) or ``idle``. ``seq`` and
        ``loop_heartbeat_at`` move forward on every write: the worker's dead-man runs on the
        heartbeat, its watchdog on ``deadline_at``."""
        ttl = self._url_ttl_s
        task: FleetTask | None = None
        tar_url = json_url = None
        if run is not None and not release:
            task = self._task(run[0])
            tar_url = self.fs.presign_put(self.fs.result_tar_key(*run), ttl)
            json_url = self.fs.presign_put(self.fs.result_json_key(*run), ttl)
        return Assignment(
            seq=int(now.timestamp() * 1000),
            action="release" if release else "run" if task is not None else "idle",
            task=task,
            attempt=run[1] if task is not None and run is not None else None,
            result_tar_put_url=tar_url,
            result_json_put_url=json_url,
            bundle_url=self.fs.presign_get(self.fs.bundle_key(), ttl),
            command=task_command(self.spec.command),
            uv_project=self.spec.uv_project,
            cycles_metric=self.spec.cycles_metric,
            task_timeout_s=self.spec.task_timeout_s,
            loop_heartbeat_at=self.now(),
            deadline_at=self._worker_deadline(m),
        )

    def _in_flight(self, key: str) -> tuple[str, int] | None:
        runs = [
            (a.started_at, t.task_id, a.n)
            for t in self.state.tasks.values()
            for a in t.attempts
            if a.machine_key == key and a.outcome == "running"
        ]
        if not runs:
            return None
        _, tid, n = max(runs)
        return tid, n

    def _write_assignments(self, now: datetime) -> None:
        """Every live machine's assignment, every tick (those an Assign wrote this tick
        excepted): ``release`` once it is ending, else its running task, else ``idle``."""
        for key, m in sorted(self.state.machines.items()):
            if m.ended_at is not None or key in self._written:
                continue
            release = m.phase is MachinePhase.releasing or self.state.stopped_reason is not None
            run = None if release else self._in_flight(key)
            try:
                self.fs.write_assignment(key, self._assignment(m, now, run=run, release=release))
                self._written.add(key)
            except Exception as e:  # noqa: BLE001 — the worker's dead-man covers a lasting gap
                _log(f"writing {key}'s assignment failed: {type(e).__name__}: {e}")

    # -- persistence ---------------------------------------------------------------------------
    def _save_state_local(self) -> None:
        atomic_write_text(self.job_dir / STATE_FILE, self.state.model_dump_json())

    def _runtime(self, cur: JobManifest, now: datetime) -> FleetRuntime:
        tail = self.spec.billing_tail_s
        tasks = self.state.tasks.values()
        live = [m for m in self.state.machines.values() if m.ended_at is None]
        return (cur.fleet or FleetRuntime()).model_copy(update={
            "tasks_total": len(self.spec.tasks),
            "tasks_verified": sum(t.state is TaskState.verified for t in tasks),
            "tasks_failed": sum(t.state is TaskState.failed for t in tasks),
            "cycles_verified": self.state.verified_cycles(),
            "spent_usd": self.state.spent_usd(now, billing_tail_s=tail),
            "committed_usd": self.state.committed_usd(now, billing_tail_s=tail),
            "machines_live": len(live),
            "machines_total": len(self.state.machines),
            "loop_pid": self.pid,
            "loop_heartbeat_at": now,
            "stopped_reason": self.state.stopped_reason,
        })

    def _persist(self, now: datetime) -> None:
        """State and decisions to disk and R2, and the manifest's ``fleet`` figures. A failed
        R2 write is reported and retried next tick (the whole local file is sent each time)."""
        self._save_state_local()
        try:
            self.fs.write_state(self.state)
        except Exception as e:  # noqa: BLE001
            _log(f"writing the state to R2 failed: {type(e).__name__}: {e}")
        path = self.job_dir / DECISIONS_FILE
        if self._decisions:
            with path.open("a") as f:
                for d in self._decisions:
                    f.write(d.model_dump_json() + "\n")
            self._decisions = []
            self._decisions_dirty = True
        if self._decisions_dirty:
            try:
                self.fs.r2.put_text(self.fs.decisions_key(), path.read_text())
                self._decisions_dirty = False
            except Exception as e:  # noqa: BLE001
                _log(f"writing the decisions to R2 failed: {type(e).__name__}: {e}")
        try:
            self.jobs.update_manifest(
                self.run_id, only_if_active=True,
                fields_from=lambda cur: {"fleet": self._runtime(cur, now)},
            )
        except Exception as e:  # noqa: BLE001
            _log(f"updating the manifest failed: {type(e).__name__}: {e}")

    # -- ending --------------------------------------------------------------------------------
    def _finalize(self, stop: _Stop | None, now: datetime, *, waited: bool = True) -> None:
        """Destroy every rental of the run, confirm it by listing, and record the verdict.

        ``waited``: the stopping tick already sent its destroys, so the first re-list waits
        :data:`TEARDOWN_SPACING_S` for Vast's listing to catch up."""
        if self.state.stopped_reason is None:
            reason = stop.reason if stop is not None else "stopped"
            self.state = apply_action(self.dspec, self.state, StopAll(reason), now)
            self._record(now, "stop_all", None, reason)
        outcomes: dict[int, str] = {}
        remaining: list[int] | None = None
        errors: list[str] = []
        rounds = 0
        if not self._ever_rented():
            remaining = []
            via = LOOP_NOTHING_RENTED_VIA
        else:
            via = LOOP_TEARDOWN_VIA
            if waited:
                self.teardown_sleep(TEARDOWN_SPACING_S)
            while True:
                now = self.now()
                self._written = set()
                rows = self._list()
                ids = sorted(int(r["id"]) for r in rows) if rows is not None else None
                if rows is not None:
                    self.state = apply_observation(
                        self.state,
                        Observation(
                            statuses={}, results={}, verified={},
                            instances_alive=set(ids or []),
                            instance_keys={int(r["id"]): self._key_of(str(r["label"]))
                                           for r in rows},
                        ),
                        self.dspec, now,
                    )
                else:
                    errors.append("the listing was unreadable")
                newest = max((m.rented_at for m in self.state.machines.values()), default=None)
                settled = newest is None or (now - newest).total_seconds() >= NEW_RENTAL_GRACE_S
                if ids is not None and not ids and settled:
                    remaining = []
                    break
                if rounds >= TEARDOWN_ROUNDS:
                    remaining = ids
                    break
                rounds += 1
                targets = ids if ids is not None else sorted(
                    m.instance_id for m in self.state.machines.values()
                    if m.ended_at is None and m.instance_id is not None
                )
                for iid in targets:
                    outcome = self.vast.destroy(iid)
                    outcomes[iid] = outcome
                    holder = next(
                        (m for m in self.state.machines.values() if m.instance_id == iid), None
                    )
                    if holder is not None and holder.ended_at is None:
                        self.state = apply_action(
                            self.dspec, self.state,
                            Destroy(holder.key, reason="teardown round"), now,
                            destroy_outcome=outcome,
                        )
                    self._record(
                        now, "destroy", holder.key if holder else f"instance {iid}",
                        f"teardown round {rounds}/{TEARDOWN_ROUNDS}: instance {iid} still "
                        f"listed -> destroy {outcome}",
                        {"instance_id": float(iid)},
                    )
                self._write_assignments(now)
                self._persist(now)
                self.teardown_sleep(TEARDOWN_SPACING_S)
        verdict = teardown_verdict(outcomes, remaining)
        detail: dict[str, Any] = {
            "status": verdict,
            "via": via,
            "rounds": rounds,
            "outcomes": {str(k): v for k, v in sorted(outcomes.items())},
            "remaining": remaining,
        }
        if errors:
            detail["errors"] = errors[-3:]
        self._record_end(stop, verdict, detail)
        shutil.rmtree(self.job_dir / ".staging", ignore_errors=True)

    def _record_end(self, stop: _Stop | None, verdict: str, detail: dict[str, Any]) -> None:
        now = self.now()
        total = len(self.spec.tasks)
        verified = sum(
            self.state.tasks[t.task_id].state is TaskState.verified
            for t in self.spec.tasks if t.task_id in self.state.tasks
        )
        why = self.state.stopped_reason or (stop.reason if stop else "stopped")
        if verified == total:
            status, end_reason = JobState.succeeded, f"all {total} tasks verified"
        elif stop is not None and stop.status is not None:
            status, end_reason = stop.status, f"{stop.reason}: {verified}/{total} tasks verified"
        else:
            head = _headline(why)
            status = JobState.failed
            end_reason = f"{head}: {verified}/{total} tasks verified" + (
                f" ({why})" if head != why else ""
            )
        self._persist(now)
        if stop is not None and stop.status is None:
            _log(f"run already ended elsewhere; teardown {verdict}: {detail}")
            return
        try:
            self.jobs.update_manifest(
                self.run_id,
                only_if_active=True,
                fields_from=lambda cur: {"fleet": self._runtime(cur, now)},
                status=status,
                ended_at=now,
                end_reason=end_reason[:300],
                teardown_status=verdict,
                teardown_detail=detail,
            )
        except Exception as e:  # noqa: BLE001
            _log(f"recording the run's end failed: {type(e).__name__}: {e}")
        if verdict != TEARDOWN_CONFIRMED:
            _log(f"teardown {verdict}: machines may still be billing — verify on Vast and run "
                 f"`lab reconcile` ({detail})")
        _log(f"run {self.run_id} {status.value}: {end_reason}; teardown {verdict}")

    def _refuse(self, reason: str, now: datetime) -> None:
        """Startup refused after the state was loaded: end the run without renting."""
        if self._ever_rented():
            self._finalize(_Stop(JobState.failed, reason), now, waited=False)
        else:
            self._end_unstarted(reason, rented=False)

    def _end_unstarted(self, reason: str, *, rented: bool) -> None:
        """End a run the loop never rented for (``rented``: it may have, and cannot tell)."""
        verdict = "unknown" if rented else TEARDOWN_CONFIRMED
        detail = {"status": verdict,
                  "via": LOOP_UNNAMED_VIA if rented else LOOP_NOTHING_RENTED_VIA}
        try:
            self.jobs.update_manifest(
                self.run_id, only_if_active=True, status=JobState.failed,
                ended_at=self.now(), end_reason=scrub(reason)[:300],
                teardown_status=verdict, teardown_detail=detail,
            )
        except Exception as e:  # noqa: BLE001
            _log(f"recording the refusal failed: {type(e).__name__}: {e}")


def run_loop(
    run_id: str,
    *,
    home: Path,
    repo: Path,
    vast: VastFleet,
    store: FleetStore,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    max_ticks: int | None = None,
    wall: Callable[[], float] = time.time,
    memo: DeadHostMemo | None = None,
    teardown_sleep: Callable[[float], None] | None = None,
) -> None:
    """Run fleet run ``run_id`` to its end (see the module docstring).

    ``clock`` is an elapsed-time clock (:func:`elapsed_clock` in production), ``wall`` the wall
    clock read once at start. ``max_ticks`` (tests) returns after that many ticks *without*
    ending the run. ``memo`` defaults to the job store's ``DeadHostMemo``. ``teardown_sleep``
    (default ``sleep``) spaces the teardown rounds: the process passes one a signal cannot cut
    short, since a signal is exactly what starts a teardown."""
    FleetLoop(
        run_id, home=home, repo=repo, vast=vast, store=store, clock=clock, sleep=sleep,
        wall=wall, memo=memo, max_ticks=max_ticks, teardown_sleep=teardown_sleep,
    ).run()


# ------------------------------------------------------------------------------- the process


def _loop_vast_client() -> Any:
    """The SDK client for the loop: built through ``skypilot._get_vast_client`` (the seam the
    test suite guards), one attempt per request (a retried create can be answered "offer gone"
    by the rental its first attempt made, which would read as a refusal), a bounded timeout."""
    from lab.backends import skypilot

    client = skypilot._get_vast_client()
    http = getattr(client, "client", None)
    if http is not None:
        if hasattr(http, "retry"):
            http.retry = 1
        if hasattr(http, "timeout"):
            http.timeout = VAST_CALL_TIMEOUT_S
    return client


def _on_signal(signum: int, frame: FrameType | None) -> None:
    _SIGNALS.append(signal.Signals(signum).name)


def _sleep_unless_signalled(seconds: float) -> None:
    end = time.monotonic() + seconds
    while not _SIGNALS:
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(1.0, left))


def main(argv: list[str] | None = None) -> int:
    """``python -m lab.fleet.loop <run_id>``: the job store from ``$LAB_FLEET_HOME`` (else
    ``./runs``), the repo = the cwd."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m lab.fleet.loop <run_id>", file=sys.stderr)
        return 2
    run_id = args[0]
    home = Path(os.environ.get(HOME_ENV) or Path.cwd() / "runs")
    repo = Path.cwd()
    _SIGNALS.clear()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _on_signal)
    from lab.backends.fleet import _r2_store
    from lab.env import load_lab_env

    try:
        load_lab_env(repo)
        r2 = _r2_store()
        if r2 is None:
            raise RuntimeError("R2 is not configured (LAB_R2_ENDPOINT and credentials)")
        vast = VastFleet(BoundedClient(_loop_vast_client(), VAST_CALL_BOUND_S))
    except Exception as e:  # noqa: BLE001 — nothing rented yet: end the run, say why
        _log(f"fleet loop could not start: {type(e).__name__}: {e}")
        loop = FleetLoop(
            run_id, home=home, repo=repo, vast=VastFleet(None), store=None,  # type: ignore[arg-type]
            clock=elapsed_clock, sleep=time.sleep, wall=time.time, memo=None, max_ticks=None,
        )
        loop._end_unstarted(f"fleet loop could not start: {type(e).__name__}: {e}",
                            rented=(loop.job_dir / STATE_FILE).exists())
        return 1
    run_loop(
        run_id, home=home, repo=repo, vast=vast, store=FleetStore(r2, run_id),
        clock=elapsed_clock, sleep=_sleep_unless_signalled, wall=time.time,
        teardown_sleep=time.sleep,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
