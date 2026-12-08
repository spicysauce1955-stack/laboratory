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
setting), so a release confirms as soon as the process is gone. Constants are process-global:
one world at a time.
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

_SCALED: tuple[tuple[ModuleType, str], ...] = (
    (decide, "LEASE_TTL_S"), (decide, "RESTART_GRACE_S"), (decide, "VERIFY_GRACE_S"),
    (decide, "CANCEL_RUNNING_AFTER_S"), (service, "LEASE_TTL_S"), (service, "VERIFY_GRACE_S"),
    (service, "HEARTBEAT_S"), (service, "CLAIM_WAIT_MAX_S"), (controller_mod, "RECORD_GRACE_S"),
)
#: The production values, read once at import (before any world has scaled them).
_PRODUCTION: dict[tuple[ModuleType, str], float] = {k: float(getattr(*k)) for k in _SCALED}
assert _PRODUCTION[(decide, "LEASE_TTL_S")] == _PRODUCTION[(service, "LEASE_TTL_S")] == \
    PRODUCTION_LEASE_S, "the service's lease is not decide's: re-check the scaling table"


def _scale(lease_ttl_s: float, record_grace_s: float | None) -> dict[tuple[ModuleType, str], Any]:
    """Set every scaled constant; return what was there before (for :func:`_restore`)."""
    if not lease_ttl_s > 0:
        raise ValueError(f"lease_ttl_s must be > 0, not {lease_ttl_s!r}")
    factor = lease_ttl_s / PRODUCTION_LEASE_S
    saved = {k: getattr(*k) for k in _SCALED}
    for (mod, name), value in _PRODUCTION.items():
        setattr(mod, name, value * factor)
    if record_grace_s is not None:
        controller_mod.RECORD_GRACE_S = record_grace_s
    return saved


def _restore(saved: dict[tuple[ModuleType, str], Any]) -> None:
    for (mod, name), value in saved.items():
        setattr(mod, name, value)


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
    started_at: datetime
    reaper: threading.Thread | None = None
    killer: threading.Timer | None = None
    returncode: int | None = None
    #: The controller deleted its Job while it ran (a stop, as at a window close or a cancel).
    deleted: bool = False
    #: Ended abruptly (:meth:`ProcessKube.kill_worker`, or the world stopping): no record.
    killed: bool = False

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
                 kill_after_s: float = KILL_AFTER_S, controller_url: str = "") -> None:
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
        with log_path.open("ab") as log:
            proc = subprocess.Popen(
                [sys.executable, str(self.entrypoint)], env=env, cwd=job_dir,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        w = Worker(jid, segment, name, proc, log_path, datetime.now(UTC))
        self._workers[name] = w
        w.reaper = threading.Thread(target=self._reap, args=(w,), name=f"reaper {name}",
                                    daemon=True)
        w.reaper.start()

    def _reap(self, w: Worker) -> None:
        rc = w.proc.wait()
        ended = datetime.now(UTC)
        code = rc if rc >= 0 else 128 - rc
        with self._lock:
            w.returncode = rc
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
        reaped. ``KeyError`` when the job has no live process."""
        with self._lock:
            live = [w for w in self._workers.values()
                    if w.job_id == job_id and w.returncode is None]
            if not live:
                raise KeyError(f"no live worker process for job {job_id}")
            for w in live:
                w.killed = True
                _signal(w, signal.SIGKILL)
        for w in live:
            if w.reaper is not None:
                w.reaper.join(30.0)

    def workers(self) -> list[Worker]:
        """Every worker process started, in start order."""
        with self._lock:
            return list(self._workers.values())

    def live_workers(self) -> list[Worker]:
        """The worker processes not yet reaped."""
        with self._lock:
            return [w for w in self._workers.values() if w.returncode is None]

    def peak_rss_kib(self) -> int:
        """The largest peak RSS of any reaped child of this process (``RUSAGE_CHILDREN``; KiB
        on Linux) -- every worker this world reaped included."""
        return int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)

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
    with contextlib.suppress(ProcessLookupError):
        w.proc.send_signal(sig)  # a no-op once Popen has reaped it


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
                 record_grace_s: float | None = None,
                 worker_env: Mapping[str, str] | None = None,
                 entrypoint: Path = FIXTURE) -> None:
        self.root = root
        self.tick_s = tick_s
        self._saved = _scale(lease_ttl_s, record_grace_s)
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
        #: Each tick's ``TickSummary.errors`` (the latest 500), and the tracebacks of ticks that
        #: raised (``run_forever`` logs and carries on; so does this loop).
        self.tick_errors: deque[str] = deque(maxlen=500)
        self.tick_failures: list[str] = []
        self.ticks = 0
        self._halt = threading.Event()
        self._ticker: threading.Thread | None = None
        self._http: threading.Thread | None = None
        self._stopped = False

    def start(self) -> None:
        """Serve the API and tick every ``tick_s`` (both on daemon threads)."""
        if self._http is not None or self._stopped:
            raise RuntimeError("a world starts once")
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
                self.tick_errors.extend(summary.errors)
            self.ticks += 1
            self._halt.wait(max(0.0, self.tick_s - (time.monotonic() - began)))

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
        lines += [f"tick error: {e}" for e in list(self.tick_errors)[-20:]]
        lines += [f"tick raised: {f}" for f in self.tick_failures[-3:]]
        return "\n".join(lines)
