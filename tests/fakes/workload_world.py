"""An in-process "cluster" for workloads: the real controller, HTTP server and workload service on a
temporary volume, and a fake kube whose worker Jobs are **real processes** running the fixture
``experiments/example_workload.py`` with the real worker SDK (:mod:`lab.workload`).

:class:`WorkloadWorld` wires it the way the controller pod does: through
:func:`lab.openshift.admin.build_controller` itself (store and service on the volume,
``load_all``, ``rebuild_workers``, ``begin_serving``, the window and worker-count readers), with a
tick loop that mirrors :func:`lab.openshift.controller.run_forever` but keeps what each tick said
(:attr:`WorkloadWorld.tick_errors`, :attr:`WorkloadWorld.tick_failures`). Its clock is the real
one (``datetime.now(UTC)``); the schedule is open all day (``00:00-24:00``, caps ``CPU=0``).

**Timing.** The production lease is 300 s (P2-R21); a world runs on ``lease_ttl_s`` (default
7.5 s). The world does not monkeypatch: it **sets the module attributes** below to their
production values scaled by ``lease_ttl_s / 300`` -- one clock, scaled -- and
:meth:`WorkloadWorld.stop` restores them. Both modules matter: :mod:`lab.openshift.workload.
service` imports ``LEASE_TTL_S`` and ``VERIFY_GRACE_S`` *by name* from :mod:`~lab.openshift.
workload.decide`, so setting only ``decide``'s would leave the service's copies (what a claim
tells the worker) at production values.

========================================  ==========  ========
attribute                                 production  default
========================================  ==========  ========
``decide.LEASE_TTL_S``                    300         7.5
``decide.RESTART_GRACE_S``                300         7.5
``decide.VERIFY_GRACE_S``                 120         3
``decide.CANCEL_RUNNING_AFTER_S``         120         3
``service.LEASE_TTL_S``                   300         7.5
``service.VERIFY_GRACE_S``                120         3
``service.HEARTBEAT_S``                   20          0.5
``service.CLAIM_WAIT_MAX_S``              30          0.75
``controller.RECORD_GRACE_S``             120         3
========================================  ==========  ========

The worker processes need no setting: the SDK takes its lease and heartbeat periods from each
claim's answer. ``RECORD_GRACE_S`` is scaled too (``record_grace_s`` overrides it): an abrupt pod
loss (:meth:`ProcessKube.kill_worker`) leaves no segment record, and at 120 s the killed worker's
job -- and so its item's fence, and its group -- would wait two minutes of a world whose lease is
three seconds. A normal exit is never judged by it: the reaper writes the record *before* the
Job's phase says the pod ended. The controller's ``release_poll_s`` is 0.05 s (an instance
setting), so a release confirms as soon as the process is gone. ``claim_wait_s`` overrides the
scaled ``CLAIM_WAIT_MAX_S``: the SDK's own claim wait is not scaled (30 s), so with the scaled
cap every empty claim answer looks early to it and an idle worker sleeps up to 1 s between
long-polls -- which never happens on a real cluster, where the two are equal. A world whose
idle workers must see a stop as promptly as real ones (the acceptance test) passes the
production 30 s. Constants are process-global:
**one world at a time** -- building a second while one is live raises, so a leaked or nested
world fails loudly instead of leaving the constants scaled.

**Memory.** The controller runs in *this* process, so its memory is this process's
(:meth:`WorkloadWorld.controller_rss_kib`: ``VmRSS`` now, and ``RUSAGE_SELF``'s peak -- which
covers the test and pytest too, and is a high-water mark of the whole session). A worker's peak
is its own ``VmHWM`` (``/proc/<pid>/status``), sampled every ``sample_s`` while it runs
(:attr:`Worker.peak_rss_kib`, :meth:`ProcessKube.peak_rss_kib`). Not ``ru_maxrss``, of
``RUSAGE_CHILDREN`` or of the worker's own ``wait4``: Linux folds the memory image a child had
before ``exec`` -- its parent's, this whole test process -- into the child's ``ru_maxrss``, so in
a long session every "worker peak" read as the test process's size (961 MB, measured).
"""

from __future__ import annotations

import contextlib
import http.client
import os
import resource
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

from fakes.fake_kube import FakeKube
from fakes.ocp_world import record_segment, sched_cm

import lab.openshift.controller as controller_mod
from lab.openshift import admin
from lab.openshift import client as ocp_client
from lab.openshift.client import ControllerClient
from lab.openshift.kube import KJob, KPod, PodIssue
from lab.openshift.objects import DATA_MOUNT
from lab.openshift.state import VolumeStore
from lab.openshift.workload import decide, service

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "experiments" / "example_workload.py"
SRC = REPO / "src"
NAMESPACE = "ns1"
#: The admin token of the world's server (what ``LAB_OCP_TOKEN`` is to the controller pod).
TOKEN = "workload-world-admin-token"
#: ``delete_job``: SIGTERM, then SIGKILL this long after if the process is still there.
KILL_AFTER_S = 5.0
#: The production lease the scaled constants are relative to (P2-R21).
PRODUCTION_LEASE_S = 300.0
#: Tick errors kept from each end of a run: the first ones (usually the root cause) and the last.
TICK_ERRORS_KEPT = 100
#: :meth:`WorkloadWorld.stalled`: no tick finished for this long means the tick loop is stuck.
TICK_STALE_S = 60.0
#: How often each live worker's ``VmHWM`` is read (its peak is a lower bound by at most the
#: growth of its last interval).
SAMPLE_S = 0.1

_SCALED: tuple[tuple[ModuleType, str], ...] = (
    (decide, "LEASE_TTL_S"), (decide, "RESTART_GRACE_S"), (decide, "VERIFY_GRACE_S"),
    (decide, "CANCEL_RUNNING_AFTER_S"), (service, "LEASE_TTL_S"), (service, "VERIFY_GRACE_S"),
    (service, "HEARTBEAT_S"), (service, "CLAIM_WAIT_MAX_S"), (controller_mod, "RECORD_GRACE_S"),
)
#: The production values, read once at import (before any world has scaled them).
_PRODUCTION: dict[tuple[ModuleType, str], float] = {k: float(getattr(*k)) for k in _SCALED}
assert _PRODUCTION[(decide, "LEASE_TTL_S")] == _PRODUCTION[(service, "LEASE_TTL_S")] == \
    PRODUCTION_LEASE_S, "the service's lease is not decide's: re-check the scaling table"


#: Whether a world has scaled the constants and not restored them yet (one world at a time).
_scaled_by: list[str] = []
_scaled_lock = threading.Lock()


def _scale(lease_ttl_s: float, record_grace_s: float | None,
           claim_wait_s: float | None = None) -> dict[tuple[ModuleType, str], Any]:
    """Set every scaled constant; return what was there before (for :func:`_restore`). Raises
    while another world holds them: the constants are process-global."""
    if not lease_ttl_s > 0:
        raise ValueError(f"lease_ttl_s must be > 0, not {lease_ttl_s!r}")
    with _scaled_lock:
        if _scaled_by:
            raise RuntimeError(
                f"a WorkloadWorld is already live ({_scaled_by[0]}): stop() it first -- the "
                "scaled timing constants are process-global, one world at a time")
        _scaled_by.append(f"lease_ttl_s={lease_ttl_s:g}, built by thread "
                          f"{threading.current_thread().name}")
    factor = lease_ttl_s / PRODUCTION_LEASE_S
    saved = {k: getattr(*k) for k in _SCALED}
    try:
        for (mod, name), value in _PRODUCTION.items():
            setattr(mod, name, value * factor)
        if record_grace_s is not None:
            controller_mod.RECORD_GRACE_S = record_grace_s
        if claim_wait_s is not None:
            service.CLAIM_WAIT_MAX_S = claim_wait_s
    except BaseException:
        _restore(saved)  # and the guard with it: a half-scaled world is no world
        raise
    return saved


def _restore(saved: dict[tuple[ModuleType, str], Any]) -> None:
    for (mod, name), value in saved.items():
        setattr(mod, name, value)
    with _scaled_lock:
        _scaled_by.clear()


def _on_volume(value: str, root: Path) -> str:
    """A path under the pods' mount of the volume (``/lab-data``) as the same path under
    ``root``; anything else unchanged."""
    if value == DATA_MOUNT or value.startswith(DATA_MOUNT + "/"):
        return str(root) + value[len(DATA_MOUNT):]
    return value


# ---------------------------------------------------------------------- worker processes


@dataclass
class Worker:
    """One worker Job's process (its segment's pod). ``returncode`` is set by its reaper once
    the process is reaped (Popen's: negative for a signal)."""

    job_id: str
    segment: int
    name: str  # the segment Job's
    proc: subprocess.Popen[bytes]
    log_path: Path
    #: Taken just before the spawn, as :attr:`ended_at` is just after the reap: the process
    #: lived within ``[started_at, ended_at]``, so overlaps computed from them are upper bounds.
    started_at: datetime
    reaper: threading.Thread | None = None
    killer: threading.Timer | None = None
    returncode: int | None = None
    #: The controller deleted its Job while it ran (a stop, as at a window close or a cancel).
    deleted: bool = False
    #: Ended abruptly (:meth:`ProcessKube.kill_worker`, or the world stopping): no record. Set
    #: only for a process the SIGKILL really ended (the reaper checks the wait status).
    killed: bool = False
    #: When its reaper reaped it.
    ended_at: datetime | None = None
    #: Its own peak RSS (KiB): the largest ``VmHWM`` read while it ran; ``None`` if it ended
    #: before the first read.
    peak_rss_kib: int | None = None

    @property
    def pid(self) -> int:
        return self.proc.pid

    def log(self) -> str:
        """Its stdout and stderr so far (the job's ``logs.txt``)."""
        try:
            return self.log_path.read_text(errors="replace")
        except OSError:
            return ""


class ProcessKube(FakeKube):
    """:class:`~fakes.fake_kube.FakeKube` whose workload worker Jobs run as real processes.

    ``create_job`` of a Job whose spec (``<root>/jobs/<lab-job-id>/spec.json``) names a
    ``workload_id`` starts ``python <entrypoint>`` with the ``run`` container's env from the
    manifest -- every value under ``/lab-data`` rewritten to ``root`` (``LAB_DATA``,
    ``LAB_WORKER_TOKEN_FILE``, ...), ``LAB_CONTROLLER_URL`` pointed at the world's server -- plus
    what the pod wrapper gives an entrypoint (``LAB_STOP_FILE`` = ``<job dir>/.stop-s<N>``,
    ``LAB_RUN_DIR``, ``LAB_CHECKPOINT_DIR``, ``LAB_RESUME``, ``PYTHONUNBUFFERED``), ``PYTHONPATH``
    = this repo's ``src``, ``HOME`` inside the job directory, and ``worker_env`` last. Output goes
    to the job's ``logs.txt``. The Job is ``running`` at once. Any other Job is FakeKube's
    (``pending``).

    A reaper thread per process, on its exit, appends the segment record the wrapper writes
    (:func:`~fakes.ocp_world.record_segment`: ``finished`` with the exit code -- ``128+N`` for
    signal N, as a shell reports it -- or ``paused`` for a process the controller's delete
    stopped, as the wrapper reads a stop), *then* sets the Job's phase (``succeeded`` for 0, else
    ``failed``), so the controller never sees an ended Job without its record.

    ``delete_job`` of a live process is a foreground delete: SIGTERM, SIGKILL
    :data:`KILL_AFTER_S` later, and the Job stays listed with its pod until the process is gone.
    :meth:`kill_worker` is an abrupt pod loss. Every KubeOps call, and the reapers, hold one lock:
    the controller's tick thread and the reapers share these dicts."""

    def __init__(self, root: Path, *, configmaps: dict[str, dict[str, str]] | None = None,
                 worker_env: Mapping[str, str] | None = None, entrypoint: Path = FIXTURE,
                 kill_after_s: float = KILL_AFTER_S, controller_url: str = "",
                 sample_s: float = SAMPLE_S) -> None:
        super().__init__(configmaps=dict(configmaps or {}))
        self.root = root
        self.store = VolumeStore(root)
        self.worker_env = dict(worker_env or {})
        self.entrypoint = entrypoint
        self.kill_after_s = kill_after_s
        #: Where workers reach the controller (the world sets it once its server has a port).
        self.controller_url = controller_url
        self._lock = threading.RLock()
        self._workers: dict[str, Worker] = {}  # by segment Job name
        self._closed = False
        self.sample_s = sample_s
        self._sampling = threading.Event()  # set: stop sampling
        self._sampler: threading.Thread | None = None

    # ------------------------------------------------------------------ KubeOps, locked

    def list_lab_jobs(self) -> list[KJob]:
        with self._lock:
            return super().list_lab_jobs()

    def pods_for(self, job_name: str) -> list[KPod]:
        with self._lock:
            return super().pods_for(job_name)

    def read_configmap(self, name: str) -> dict[str, str] | None:
        with self._lock:
            return super().read_configmap(name)

    def mark_cancelled(self, job_id: str, value: str) -> None:
        with self._lock:
            super().mark_cancelled(job_id, value)

    def emit_event(self, job_name: str, reason: str, message: str, *,
                   uid: str | None = None) -> None:
        with self._lock:
            super().emit_event(job_name, reason, message, uid=uid)

    def pod_issue(self, job_name: str) -> PodIssue | None:
        with self._lock:
            return super().pod_issue(job_name)

    def segment_record_from_log(self, job_name: str, segment: int) -> dict[str, Any] | None:
        with self._lock:
            return super().segment_record_from_log(job_name, segment)

    def create_job(self, manifest: dict[str, Any]) -> None:
        with self._lock:
            super().create_job(manifest)  # injected errors and 409s first, as FakeKube's
            if self._closed:
                return  # the world is stopping: the Job stays pending, nothing is started
            labels = manifest["metadata"].get("labels") or {}
            jid, segment = labels["lab-job-id"], int(labels["lab-segment"])
            if self.store.spec(jid).workload_id is None:
                return  # not a worker: FakeKube's pending Job
            name = manifest["metadata"]["name"]
            self._spawn(name, jid, segment, manifest)
            self.set_phase(name, "running")

    def delete_job(self, name: str) -> None:
        with self._lock:
            w = self._workers.get(name)
            alive = w is not None and w.returncode is None
            if alive:
                self.lingering.add(name)  # foreground: the Job stays until its pod is gone
            super().delete_job(name)
            if w is None or not alive or w.deleted:
                return
            w.deleted = True
            _signal(w, signal.SIGTERM)
            w.killer = threading.Timer(self.kill_after_s, self._kill_if_alive, args=(w,))
            w.killer.daemon = True
            w.killer.start()

    # ------------------------------------------------------------------ processes

    def _spawn(self, name: str, jid: str, segment: int, manifest: dict[str, Any]) -> None:
        job_dir = self.store.job_dir(jid)
        containers = manifest["spec"]["template"]["spec"]["containers"]
        run = next(c for c in containers if c.get("name") == "run")
        env = {"PATH": os.environ.get("PATH") or os.defpath}
        for e in run.get("env") or []:
            if "value" in e:
                env[e["name"]] = _on_volume(str(e["value"]), self.root)
        (job_dir / "run").mkdir(exist_ok=True)
        env.update({
            "LAB_CONTROLLER_URL": self.controller_url,
            "LAB_STOP_FILE": str(job_dir / f".stop-s{segment}"),
            "LAB_RUN_DIR": str(job_dir / "run"),
            "LAB_CHECKPOINT_DIR": str(job_dir / "checkpoint"),
            "LAB_RESUME": "0",
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(SRC),
            "HOME": str(job_dir / "home"),
        })
        env.update(self.worker_env)
        log_path = job_dir / "logs.txt"
        spawned = datetime.now(UTC)  # before the process can exist
        with log_path.open("ab") as log:
            proc = subprocess.Popen(
                [sys.executable, str(self.entrypoint)], env=env, cwd=job_dir,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        w = Worker(jid, segment, name, proc, log_path, spawned)
        self._workers[name] = w
        if self._sampler is None:
            self._sampler = threading.Thread(target=self._sample_loop, name="worker-rss",
                                             daemon=True)
            self._sampler.start()
        w.reaper = threading.Thread(target=self._reap, args=(w,), name=f"reaper {name}",
                                    daemon=True)
        w.reaper.start()

    def _sample_loop(self) -> None:
        while not self._sampling.wait(self.sample_s):
            for w in self.live_workers():
                hwm = _status_kib(w.pid, "VmHWM")  # None once it is a zombie (no memory left)
                if hwm is not None and w.returncode is None:
                    w.peak_rss_kib = max(w.peak_rss_kib or 0, hwm)

    def _reap(self, w: Worker) -> None:
        rc = w.proc.wait()  # Popen holds its waitpid lock meanwhile: no poll() reaps it first
        ended = datetime.now(UTC)
        code = rc if rc >= 0 else 128 - rc
        with self._lock:
            w.returncode, w.ended_at = rc, ended
            if w.killed and rc != -signal.SIGKILL:
                w.killed = False  # it ended on its own before the SIGKILL landed: not a loss
            if w.killer is not None:
                w.killer.cancel()
            if not w.killed:  # the wrapper's record first: then the phase says it ended
                outcome = "paused" if w.deleted and code != 0 else "finished"
                record_segment(self.store, w.job_id, w.segment, outcome, started=w.started_at,
                               ended=ended, entry_started=w.started_at, exit_code=code)
            job = self.jobs.get(w.name)
            if job is None:
                return
            if job.deleting:
                self.drop_pods(w.name)  # the foreground delete completes
            elif w.killed:  # the pod is lost: no pod, the Job failed (backoffLimit 0)
                job.phase = "failed"
                self.pods[w.name] = []
            else:
                self.set_phase(w.name, "succeeded" if code == 0 else "failed")

    def _kill_if_alive(self, w: Worker) -> None:
        with self._lock:
            if w.returncode is None:
                _signal(w, signal.SIGKILL)

    # ------------------------------------------------------------------ test helpers

    def kill_worker(self, job_id: str) -> None:
        """An abrupt pod loss: SIGKILL the job's process; no segment record is written (the
        wrapper died with it), and the Job is ``failed`` with no pod. Returns once it is
        reaped. ``KeyError`` when the job has no live process -- including one that has already
        exited on its own and is only waiting for its reaper: that exit is its own, recorded as
        such, never a kill."""
        with self._lock:
            live = [w for w in self._workers.values()
                    if w.job_id == job_id and w.returncode is None]
            targets = [w for w in live if not _exited(w)]
            if not targets:
                why = "it already exited on its own" if live else "nothing alive"
                raise KeyError(f"no live worker process for job {job_id} ({why})")
            for w in targets:
                w.killed = True
                _signal(w, signal.SIGKILL)
        for w in targets:
            if w.reaper is not None:
                w.reaper.join(30.0)

    def freeze_worker(self, job_id: str, timeout_s: float = 5.0) -> bool:
        """SIGSTOP the job's live process (a scheduler stall, as far as it can tell), so a test
        can read what it holds without the answer moving; :meth:`thaw_worker` undoes it, and a
        SIGKILL ends a frozen process as any other. Returns once it is stopped (a signal is
        delivered asynchronously), or has exited meanwhile. ``False`` when there is none."""
        with self._lock:
            live = [w for w in self._workers.values()
                    if w.job_id == job_id and w.returncode is None and not _exited(w)]
            for w in live:
                _signal(w, signal.SIGSTOP)
        for w in live:
            deadline = time.monotonic() + timeout_s
            while (w.returncode is None and _proc_state(w.pid) not in ("T", "t", "Z", "X", "")
                   and time.monotonic() < deadline):
                time.sleep(0.002)
        return bool(live)

    def thaw_worker(self, job_id: str) -> None:
        """SIGCONT the job's live process (a no-op for one not frozen, or gone)."""
        with self._lock:
            for w in self._workers.values():
                if w.job_id == job_id and w.returncode is None:
                    _signal(w, signal.SIGCONT)

    def workers(self) -> list[Worker]:
        """Every worker process started, in start order."""
        with self._lock:
            return list(self._workers.values())

    def live_workers(self) -> list[Worker]:
        """The worker processes not yet reaped."""
        with self._lock:
            return [w for w in self._workers.values() if w.returncode is None]

    def worker_peaks_kib(self) -> list[int]:
        """Each worker process's own peak RSS so far (KiB, its ``VmHWM``), in start order; one
        that ended before it was first read is left out."""
        with self._lock:
            return [w.peak_rss_kib for w in self._workers.values()
                    if w.peak_rss_kib is not None]

    def peak_rss_kib(self) -> int:
        """The largest peak RSS of any one worker process (KiB, its own ``VmHWM``); 0 before
        any was read. Not ``RUSAGE_CHILDREN`` (every child the test process ever reaped, as a
        high-water mark that cannot be reset), nor a child's ``ru_maxrss`` (which includes the
        parent's image from before ``exec``)."""
        return max(self.worker_peaks_kib(), default=0)

    def orphans(self) -> list[int]:
        """The pids of this process's children that still exist and are (or were) workers:
        ours by pid, or running the entrypoint -- running, or a zombie never reaped. Empty
        where ``/proc`` is not there to ask."""
        proc_dir = Path("/proc")
        if not proc_dir.is_dir():
            return []
        me, mine = os.getpid(), {w.pid for w in self.workers()}
        out: list[int] = []
        for d in proc_dir.iterdir():
            if not d.name.isdigit():
                continue
            try:
                stat = (d / "stat").read_text()
                ppid = int(stat.rsplit(")", 1)[1].split()[1])
                cmdline = (d / "cmdline").read_bytes()
            except (OSError, ValueError, IndexError):
                continue  # gone meanwhile
            if ppid == me and (int(d.name) in mine or str(self.entrypoint).encode() in cmdline):
                out.append(int(d.name))
        return sorted(out)

    def close(self, timeout_s: float = 30.0) -> None:
        """Start no more processes; SIGKILL every live one and wait until each is reaped."""
        self._sampling.set()
        if self._sampler is not None:
            self._sampler.join(timeout_s)
        with self._lock:
            self._closed = True
            workers = list(self._workers.values())
            for w in workers:
                if w.killer is not None:
                    w.killer.cancel()
                if w.returncode is None:
                    w.killed = True
                    _signal(w, signal.SIGKILL)
        for w in workers:
            if w.reaper is not None:
                w.reaper.join(timeout_s)
            with contextlib.suppress(subprocess.TimeoutExpired):
                w.proc.wait(timeout_s)  # reaped by its reaper already; a no-op then


def _signal(w: Worker, sig: int) -> None:
    """``os.kill`` of a process its reaper has not reaped (only the reaper reaps, and it sets
    ``returncode`` under the kube's lock, so the pid is still ours)."""
    if w.returncode is not None or w.proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        os.kill(w.pid, sig)


def _proc_state(pid: int) -> str:
    """The state letter of ``/proc/<pid>/stat`` (``T`` stopped, ``Z`` zombie); ``""`` when it
    cannot be read (gone, or no ``/proc``)."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return ""
    return fields[0] if fields else ""


def _exited(w: Worker) -> bool:
    """Whether ``w``'s process has exited (a zombie its reaper has not reaped yet), asked
    without reaping it (``WNOWAIT``)."""
    try:
        res = os.waitid(os.P_PID, w.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return True  # reaped already
    return res is not None


# ---------------------------------------------------------------------- the client's transport


class HttpTransport:
    """The real client's transport, straight to the world's server over loopback HTTP."""

    def __init__(self, port: int) -> None:
        self.port = port

    def permission(self, method: str) -> str:
        return "test"

    def request(self, method: str, path: str, *, body: bytes | None = None,
                headers: dict[str, str] | None = None,
                timeout: float = 60.0) -> ocp_client.Response:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        resp = ocp_client._exchange(conn, method, path, body, headers or {})
        return ocp_client._TunnelResponse(resp, conn, None)


# ---------------------------------------------------------------------- the world


class WorkloadWorld:
    """The controller pod and its cluster, in this process (see the module docstring)."""

    def __init__(self, root: Path, *, lease_ttl_s: float = 7.5, tick_s: float = 0.5,
                 record_grace_s: float | None = None, claim_wait_s: float | None = None,
                 worker_env: Mapping[str, str] | None = None,
                 entrypoint: Path = FIXTURE) -> None:
        self.root = root
        self.tick_s = tick_s
        self._saved = _scale(lease_ttl_s, record_grace_s, claim_wait_s)
        try:
            self.kube = ProcessKube(
                root, worker_env=worker_env, entrypoint=entrypoint,
                configmaps={"lab-schedule": sched_cm("00:00-24:00", "CPU=0"), "lab-cancel": {}})
            # The controller pod's own wiring, in its own order (admin.build_controller).
            self.controller, self.server = admin.build_controller(
                NAMESPACE, kube=self.kube,
                environ={"LAB_OCP_TOKEN": TOKEN, "LAB_OCP_DATA": str(root)},
                port=0, host="127.0.0.1")
        except BaseException:
            _restore(self._saved)
            raise
        self.controller.release_poll_s = 0.05
        self.port: int = self.server.server_address[1]
        self.kube.controller_url = f"http://127.0.0.1:{self.port}"
        self.store: VolumeStore = self.controller.store
        workloads = self.controller.workloads
        assert workloads is not None
        self.workloads: service.WorkloadService = workloads
        #: The ticks' ``TickSummary.errors``: the first and the last TICK_ERRORS_KEPT of them
        #: (:attr:`tick_errors`), and how many there were in all; and the tracebacks of ticks
        #: that raised (``run_forever`` logs and carries on; so does this loop).
        self._errors_first: list[str] = []
        self._errors_last: deque[str] = deque(maxlen=TICK_ERRORS_KEPT)
        self.tick_error_count = 0
        self.tick_failures: list[str] = []
        self.ticks = 0
        #: ``time.monotonic()`` when the last tick finished (``None``: none yet), and the
        #: longest and total time a tick took.
        self.last_tick_at: float | None = None
        self.tick_max_s = 0.0
        self.tick_total_s = 0.0
        self._started_at: float | None = None
        self._halt = threading.Event()
        self._ticker: threading.Thread | None = None
        self._http: threading.Thread | None = None
        self._stopped = False

    def start(self) -> None:
        """Serve the API and tick every ``tick_s`` (both on daemon threads)."""
        if self._http is not None or self._stopped:
            raise RuntimeError("a world starts once")
        self._started_at = time.monotonic()
        self._http = threading.Thread(target=self.server.serve_forever, name="world-http",
                                      daemon=True)
        self._http.start()
        self._ticker = threading.Thread(target=self._tick_loop, name="world-tick", daemon=True)
        self._ticker.start()

    def _tick_loop(self) -> None:
        while not self._halt.is_set():
            began = time.monotonic()
            try:
                summary = self.controller.tick(datetime.now(UTC))
            except Exception:  # noqa: BLE001 -- as run_forever: the loop outlives any one tick
                self.tick_failures.append(traceback.format_exc())
            else:
                for e in summary.errors:
                    self._keep_error(e)
            ended = time.monotonic()
            self.ticks += 1
            self.last_tick_at = ended
            self.tick_max_s = max(self.tick_max_s, ended - began)
            self.tick_total_s += ended - began
            self._halt.wait(max(0.0, self.tick_s - (ended - began)))

    def _keep_error(self, error: str) -> None:
        self.tick_error_count += 1
        if len(self._errors_first) < TICK_ERRORS_KEPT:
            self._errors_first.append(error)
        else:
            self._errors_last.append(error)

    @property
    def tick_errors(self) -> list[str]:
        """The ticks' errors kept: the first TICK_ERRORS_KEPT, then the last TICK_ERRORS_KEPT
        (:attr:`tick_error_count` says how many there were; those between are dropped)."""
        return self._errors_first + list(self._errors_last)

    def stalled(self, stale_s: float = TICK_STALE_S) -> str | None:
        """Why the world is not running, or ``None`` while it is: the tick thread died, no tick
        finished in ``stale_s`` (a hung tick), or the HTTP thread died. A scenario checks this
        while it waits, so a broken world fails at once instead of at its time budget."""
        if self._ticker is None or self._http is None or self._started_at is None:
            return "the world was never started"
        if self._stopped:
            return "the world was stopped"
        if not self._ticker.is_alive():
            return f"the tick thread died after {self.ticks} ticks"
        if not self._http.is_alive():
            return "the HTTP server thread died"
        since = time.monotonic() - (self.last_tick_at or self._started_at)
        if since > stale_s:
            return (f"no tick finished for {since:.0f}s (tick {self.ticks + 1} is stuck; the "
                    f"longest finished tick took {self.tick_max_s:.2f}s)")
        return None

    def is_ticking(self, stale_s: float = TICK_STALE_S) -> bool:
        return self.stalled(stale_s) is None

    def controller_rss_kib(self) -> dict[str, int | None]:
        """The controller's memory -- which is this process's, since it runs here: ``current``
        (``VmRSS`` from ``/proc/self/status``; ``None`` without ``/proc``) and ``peak``
        (``RUSAGE_SELF``'s ``ru_maxrss``: this process's high-water mark since it started, test
        and pytest included, never reset). The kernel syncs the two counters separately, so
        ``current`` can read a little above ``peak``."""
        return {"current": _vm_rss_kib(),
                "peak": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)}

    def stop(self) -> None:
        """Stop ticking, kill and reap every worker process, shut the server, and restore the
        scaled constants. Safe to call more than once, and on a world never started."""
        if self._stopped:
            return
        self._stopped = True
        try:
            self._halt.set()
            if self._ticker is not None:
                self._ticker.join(60.0)
            self.kube.close()
            if self._http is not None:
                self.server.shutdown()  # blocks forever unless serve_forever is running
                self._http.join(10.0)
            self.server.server_close()
        finally:
            _restore(self._saved)

    def client(self) -> ControllerClient:
        """The real :class:`~lab.openshift.client.ControllerClient`, with the admin token, bound
        to this world's server (P3-R1)."""
        return ControllerClient(None, NAMESPACE, TOKEN, transport=HttpTransport(self.port))

    def diagnose(self, wid: str | None = None, *, log_lines: int = 15) -> str:
        """What a failing test should print: the workload's status (read from the service, not
        over HTTP), every worker process and its log's tail, and the ticks' errors."""
        lines: list[str] = [f"ticks: {self.ticks}"]
        if wid is not None:
            try:
                lines.append(f"status: {self.workloads.status(wid)}")
            except Exception as e:  # noqa: BLE001 -- a diagnosis never raises
                lines.append(f"status: unreadable: {type(e).__name__}: {e}")
        for w in self.kube.workers():
            try:
                rec = self.store.record(w.job_id)
                state = f"{rec.state.value} ({rec.end_reason})"
            except Exception as e:  # noqa: BLE001
                state = f"unreadable: {type(e).__name__}"
            lines.append(f"worker {w.job_id} pid {w.pid} rc {w.returncode} job {state}")
            lines += [f"  | {ln}" for ln in w.log().splitlines()[-log_lines:]]
        stall = self.stalled() if self._started_at is not None else None
        if stall is not None:
            lines.append(f"world not running: {stall}")
        lines.append(f"tick errors: {self.tick_error_count} in all; the longest tick took "
                     f"{self.tick_max_s:.2f}s")
        kept = self.tick_errors
        head, tail = kept[:20], kept[20:][-20:]
        lines += [f"tick error: {e}" for e in head]
        if self.tick_error_count > len(head) + len(tail):
            lines.append(f"tick error: ... {self.tick_error_count - len(head) - len(tail)} "
                         "more ...")
        lines += [f"tick error: {e}" for e in tail]
        raised = self.tick_failures
        lines += [f"tick raised: {f}" for f in (raised if len(raised) <= 4
                                                 else raised[:2] + raised[-2:])]
        return "\n".join(lines)


def _status_kib(pid: int | str, field: str) -> int | None:
    """A ``kB`` field of ``/proc/<pid>/status`` (``VmRSS``, ``VmHWM``), or ``None``: no such
    process, no ``/proc``, or no memory left to report (a zombie)."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith(field + ":"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _vm_rss_kib() -> int | None:
    """This process's resident set now (``VmRSS``, KiB), or ``None`` where ``/proc`` is not."""
    return _status_kib("self", "VmRSS")
