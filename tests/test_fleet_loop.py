"""`lab.fleet.loop`: the laptop-side control loop of a Vast fleet run, end to end on fakes.

A :class:`World` is one simulated clock driving a fake Vast account (:class:`FakeVast`), a fake
R2 bucket (:class:`FakeS3`, whose pre-signed URLs are "fetchable" against its blobs) and one
simulated worker per rental. The worker reads the arguments the loop baked into its onstart,
polls its assignment through the pre-signed GET, heartbeats its status through the pre-signed
PUT, "runs" tasks in simulated time, delivers results (tar first, then the JSON) and ends its own
rental on ``release``, at its deadline or when the loop's heartbeat stops (the real worker's
contract, ``lab.fleet.worker``). Nothing touches real infrastructure.

The account always holds another project's ``lab-break-hashes-…`` rental and a sibling run of
this project: the loop must never read, count or touch either.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import sys
import tarfile
import threading
import time
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fakes.fake_s3 import FakeS3
from fakes.fake_vast import FakeVast, FakeVastError
from helpers import make_manifest

import lab.fleet.loop as loop_mod
import lab.fleet.priors as fleet_priors
from lab.backends.fleet import (
    DECISIONS_FILE,
    LOOP_DIED,
    SPEC_FILE,
    STATE_FILE,
    STOP_FILE,
    TASKS_DIR,
    destroy_round,
)
from lab.fleet.coord import FleetStore
from lab.fleet.decide import DESTROY_LEAD_TICKS, LOOP_GAP_ALLOWANCE_TICKS, Destroy, Rent
from lab.fleet.loop import run_loop, task_command
from lab.fleet.model import (
    Assignment,
    FileDigest,
    FleetMode,
    FleetRuntime,
    FleetSpec,
    FleetState,
    FleetTask,
    MachinePhase,
    MachineRecord,
    MachineStatus,
    ResultRecord,
    TaskState,
    unseen_dph,
)
from lab.fleet.priors import Prior
from lab.fleet.vast import VastFleet, fleet_label
from lab.models import BackendInfo, JobState, ResourceRequest
from lab.placement import DeadHostMemo, machine_key
from lab.storage import R2Store
from lab.store import JobStore

REPO = Path(__file__).resolve().parents[1]
_eval_spec = importlib.util.spec_from_file_location("fleet_eval", REPO / "scripts/fleet_eval.py")
assert _eval_spec is not None and _eval_spec.loader is not None
fe = importlib.util.module_from_spec(_eval_spec)
sys.modules.setdefault("fleet_eval", fe)
_eval_spec.loader.exec_module(fe)

PROJECT = "laboratory"
RUN = "20261217-120000-abc123"
OTHER_RUN = "20261217-090000-ffffff"
FOREIGN = "lab-break-hashes-20261216-161551-f8f88d-m01"
FOREIGN_ID, SIBLING_ID = 7001, 7002
T0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).timestamp()
R2_MAX_S = 604800


# ------------------------------------------------------------------------------------ the world


def _offer(i: int, dph: float = 0.30, gpu: str = "RTX 4090", **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": i, "machine_id": 1000 + i, "gpu_name": gpu, "num_gpus": 1, "dph_total": dph,
        "reliability": 0.99, "cpu_cores_effective": 16.0, "compute_cap": 890,
        "cuda_max_good": 12.9, "disk_space": 200.0, "inet_down_cost": 0.005,
        "inet_up_cost": 0.005, "geolocation": "US", "dlperf": 50.0,
    }
    d.update(kw)
    return d


def _onstart_args(onstart: str) -> tuple[str, dict[str, str]]:
    """The worker URL and arguments baked into a boot script: Vast's detached ``nohup sh``
    line, or RunPod's and Salad's foreground ``exec sh`` (the same tokens in the same places)."""
    line = next(ln for ln in onstart.splitlines() if ln.startswith(("nohup sh ", "exec sh ")))
    tok = shlex.split(line)
    args: dict[str, str] = {}
    i = 6
    while i + 1 < len(tok) and tok[i].startswith("--"):
        args[tok[i]] = tok[i + 1]
        i += 2
    return tok[4], args


class SimWorker:
    """The worker's observable contract, in simulated time."""

    def __init__(self, world: World, iid: int, onstart: str) -> None:
        self.world, self.iid = world, iid
        worker_url, args = _onstart_args(onstart)
        assert world.s3.fetch_url(worker_url) == b"WORKER"  # the supervisor's pre-signed GET
        self.key = args["--machine-key"]
        self.assign_url, self.status_url = args["--assign-url"], args["--status-url"]
        self.deadline = float(args["--deadline-epoch"])
        self.deadman_s = float(args["--deadman-s"])
        assert args["--run-id"] == RUN
        self.boot_at = world.true_wall() + world.boot_s
        self.assign: Assignment | None = None
        self.hb: float | None = None
        self.hb_seen = self.boot_at
        self.current: tuple[str, int, float] | None = None
        self.done: set[tuple[str, int]] = set()
        self.alive = True
        self.end_reason: str | None = None
        self.gpu = ""  # set by World.create_instance: what a task takes depends on it
        self.next_poll_at = 0.0  # World.busy_poll_s set: when the next assignment read is due
        self.delivered_at: float | None = None  # its last result's PUT, until a new task starts
        self.idle_at: float | None = None  # World.status_lag_s: when "idle" is published
        self.lagging: tuple[str, int] | None = None  # the run whose "idle" lags
        # a live attempt (spec 3.3-3.4): the version it holds (LAB_LIVE_IN), the versions it
        # wrote this attempt with when, the lines its task wrote (LAB_LIVE_OUT), the outbox's
        # messages and drops, how many of the task's scripted lines are written, the next poll
        self.live_held = -1
        self.live_seen: list[tuple[int, float]] = []
        self.live_lines: list[bytes] = []
        self.live_msgs: list[dict[str, Any]] = []
        self.live_dropped = 0
        self.live_written = 0
        self.live_next_poll = 0.0

    @property
    def task_s(self) -> float:
        if self.key in self.world.task_s_by_key:
            return self.world.task_s_by_key[self.key]
        return self.world.task_s_by_gpu.get(self.gpu, self.world.task_s)

    def end(self, reason: str) -> None:
        self.alive, self.end_reason = False, reason
        self.world.remove(self.iid)

    def _poll_due(self, now: float) -> bool:
        """Every step, or -- ``World.busy_poll_s`` set -- the real worker's cadence: every
        ``idle_poll_s`` with no task, every ``busy_poll_s`` while one runs, and at once on going
        idle."""
        return self.world.busy_poll_s is None or now >= self.next_poll_at - 1e-9

    def _poll(self, now: float) -> None:
        w = self.world
        if w.busy_poll_s is not None:
            idle_s = w.idle_poll_s if w.idle_poll_s is not None else w.busy_poll_s
            self.next_poll_at = now + (idle_s if self.current is None else w.busy_poll_s)
        try:
            body = self.world.s3.fetch_url(self.assign_url)
        except Exception:  # noqa: BLE001 — not written yet
            return
        a = Assignment.model_validate_json(body)
        if self.assign is not None and a.seq < self.assign.seq:
            return
        self.assign = a
        self.deadline = a.deadline_at.timestamp()
        hb = a.loop_heartbeat_at.timestamp()
        if self.hb is None or hb > self.hb:
            self.hb, self.hb_seen = hb, now

    def _publish(self, phase: str, now: float, run: tuple[str, int] | None = None) -> None:
        a = self.assign
        rate = (a.task.cycles / self.task_s * self.world.rate_scale_by_key.get(self.key, 1.0)
                if self.world.rates and run and a is not None and a.task is not None else None)
        st = MachineStatus(
            machine_key=self.key, seq_seen=self.assign.seq if self.assign else -1, phase=phase,
            task_id=run[0] if run else None, attempt=run[1] if run else None,
            heartbeat_at=datetime.fromtimestamp(now, timezone.utc), rate_cps=rate,
            gpu_name=self.world.smi.get(self.gpu), boot=self.world.boot_timeline,
        )
        self.world.s3.put_url(self.status_url, st.model_dump_json().encode())

    @staticmethod
    def _iso(t: float) -> str:
        return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds")

    def _live_state(self, a: Assignment) -> dict[str, Any] | None:
        assert a.live_state_url is not None
        try:
            doc = json.loads(self.world.s3.fetch_url(a.live_state_url))
        except Exception:  # noqa: BLE001 — not published yet
            return None
        return doc if isinstance(doc, dict) else None

    def _live_saw(self, version: int, now: float) -> None:
        self.live_held = version
        self.live_seen.append((version, now))
        self.world.live_seen_log.append((self.key, version, self.world.t))

    def _live_prime(self, a: Assignment, now: float) -> bool:
        """R-P7: a live task starts only once the state is read (and LAB_LIVE_IN written). As
        the real worker, the version it reads is no sighting (it may have been published
        before this machine booted) -- unless ``World.prime_sighting``, a worker that says it
        is one."""
        doc = self._live_state(a)
        if doc is None:
            return False
        self.live_seen, self.live_lines, self.live_msgs = [], [], []
        self.live_dropped = self.live_written = 0
        if self.world.prime_sighting:
            self._live_saw(int(doc["version"]), now)
        else:
            self.live_held = int(doc["version"])
        assert a.live_poll_s is not None
        self.live_next_poll = now + a.live_poll_s
        return True

    def _live_step(self, a: Assignment, now: float) -> None:
        """While a live task runs: the state every ``live_poll_s``, the task's scripted lines
        (``World.live_script``: seconds after its start, line), each read at once (the real
        worker checks its file at least every second) and the outbox PUT when anything is new."""
        assert a.task is not None and a.live_poll_s is not None and self.current is not None
        new = False
        if now >= self.live_next_poll - 1e-9:
            self.live_next_poll = now + a.live_poll_s
            doc = self._live_state(a)
            if doc is not None and int(doc["version"]) > self.live_held:
                self._live_saw(int(doc["version"]), now)
                new = True
        script = self.world.live_script.get(a.task.task_id, [])
        while (self.live_written < len(script)
               and self.current[2] + script[self.live_written][0] <= now + 1e-9):
            line = script[self.live_written][1]
            raw = line if isinstance(line, bytes) else json.dumps(line).encode()
            self.live_written += 1
            self.live_lines.append(raw)
            self.world.live_written_log.append((a.task.task_id, len(self.live_lines),
                                                self.world.t))
            payload: Any = None
            if len(raw) <= 4096:
                try:
                    payload = json.loads(raw)
                except ValueError:
                    payload = None
            if isinstance(payload, dict):
                self.live_msgs.append({"seq": len(self.live_lines), "read_at": self._iso(now),
                                       "payload": payload})
            else:
                self.live_dropped += 1
            new = True
        if new:
            self._live_upload(a, now, final=False)

    def _live_upload(self, a: Assignment, now: float, *, final: bool) -> None:
        assert a.task is not None and a.live_outbox_put_url is not None
        w, tid = self.world, a.task.task_id
        if tid in w.outbox_put_fails or (not final and tid in w.outbox_put_fails_running):
            return
        body = w.outbox_raw.get(tid)
        if body is None:
            body = json.dumps({
                "task_id": tid, "attempt": a.attempt, "machine": self.key, "clock_offset_s": 0.0,
                "messages": self.live_msgs,
                "seen": [{"version": v, "at": self._iso(t)} for v, t in self.live_seen],
                "dropped": self.live_dropped, "final": final,
            }).encode()
        w.s3.put_url(a.live_outbox_put_url, body)

    def _deliver(self, a: Assignment, started: float, now: float) -> None:
        assert a.task is not None and a.attempt is not None
        assert a.result_tar_put_url and a.result_json_put_url
        files = {
            "out.txt": f"{a.task.task_id} attempt {a.attempt}\n".encode(),
            "machine.txt": self.key.encode(),
        }
        if a.live_state_url is not None and self.live_lines:  # LAB_LIVE_OUT is in LAB_RUN_DIR
            files["live_out.jsonl"] = b"".join(ln + b"\n" for ln in self.live_lines)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            packed = dict(files)
            if self.key in self.world.bloat:  # an archive far bigger than its record lists
                packed["junk.bin"] = os.urandom(3 << 20)
            for name, data in packed.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        digests = {
            n: {"bytes": len(d), "sha256": hashlib.sha256(d).hexdigest()}
            for n, d in files.items()
        }
        if self.key in self.world.tamper:
            digests["out.txt"]["sha256"] = "0" * 64
        rec = ResultRecord(
            task_id=a.task.task_id, attempt=a.attempt, machine_key=self.key,
            exit_code=1 if (a.task.task_id, a.attempt) in self.world.fail_exit else 0,
            cycles=a.task.cycles,
            started_at=datetime.fromtimestamp(started, timezone.utc),
            ended_at=datetime.fromtimestamp(now, timezone.utc),
            files=digests, self_check="none",  # type: ignore[arg-type]
        )
        self.world.s3.put_url(a.result_tar_put_url, buf.getvalue())
        self.world.s3.put_url(a.result_json_put_url, rec.model_dump_json().encode())

    def step(self) -> None:
        w = self.world
        now = w.true_wall()
        if not self.alive:
            return
        if now < self.boot_at:
            if now >= self.deadline:
                self.end("deadline before boot")
            return
        if self._poll_due(now):
            self._poll(now)
        if now >= self.deadline:
            self.end("deadline")
            return
        age = max(now - self.hb_seen, now - self.hb if self.hb is not None else 0.0)
        if age > self.deadman_s:
            self.end("dead-man")
            return
        a = self.assign
        if a is None:
            self._publish("booting", now)
            return
        if a.action == "release":
            if not w.ignore_release:
                self.end("released")
                return
        if self.idle_at is not None:  # a delivered result whose "idle" status lags
            if now < self.idle_at:
                self._publish("uploading", now, self.lagging)
                return
            self.idle_at = None
        if a.action == "run" and a.task is not None and a.attempt is not None:
            run = (a.task.task_id, a.attempt)
            if run not in self.done:
                if self.current is None or self.current[:2] != run:
                    if a.live_state_url is not None and not self._live_prime(a, now):
                        self._publish("idle", now)  # R-P7: no start before the state is read
                        return
                    self.current = (*run, now)
                    if self.delivered_at is not None:  # result PUT -> next task started
                        w.gaps.append((self.key, self.delivered_at, now))
                        self.delivered_at = None
                if a.live_state_url is not None:
                    self._live_step(a, now)
                if now - self.current[2] >= self.task_s:
                    if a.live_state_url is not None:  # the last outbox, before the result
                        self._live_upload(a, now, final=True)
                    self._deliver(a, self.current[2], now)
                    self.done.add(run)
                    self.current = None
                    self.delivered_at = now
                    w.deliveries.append(w.t)  # simulated seconds, as world.t
                    self.next_poll_at = now  # the real worker's poll wakes on going idle
                    if w.status_lag_s:
                        self.idle_at, self.lagging = now + w.status_lag_s, run
                        self._publish("uploading", now, run)
                        return
                    self._publish("idle", now)
                    return
                self._publish("running", now, run)
                return
        self.current = None
        self._publish("idle", now)


class SimLiveTimer:
    """The loop's live pass thread in simulated time (``lab.fleet.loop.LiveTimer``'s waits):
    the thread runs only while the main thread is inside :meth:`World.sleep`, which hands it
    the turn at each step on or after the time it waits for and takes it back once it waits
    again (or ends) -- one thread at a time, so a run stays deterministic, while the passes
    still run during whatever the main thread sleeps through (an offer search, a slow write).
    The main thread's own waits step the world and end early once ``wake`` is set."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.cv = threading.Condition()
        self.due: float | None = None  # what the parked pass thread waits for
        self.turn = False  # the pass thread runs (the main thread waits in step())
        self.gone = True

    # the main thread
    def starting(self) -> None:
        with self.cv:
            self.due, self.turn, self.gone = None, False, False

    def started(self) -> None:
        with self.cv:
            assert self.cv.wait_for(lambda: self.due is not None or self.gone, timeout=60)

    def halted(self) -> None:
        with self.cv:
            self.cv.notify_all()

    def wait_main(self, seconds: float, wake: threading.Event) -> None:
        w = self.world
        end = w.t + seconds
        while w.t < end - 1e-9 and not wake.is_set() and not loop_mod._SIGNALS:
            w.sleep(min(w.step_s, end - w.t))

    def step(self) -> None:
        """From World.sleep, after the workers' step: the pass thread's turn if it is due."""
        with self.cv:
            if self.due is None or self.world.t < self.due - 1e-9:
                return
            self.turn = True
            self.cv.notify_all()
            assert self.cv.wait_for(lambda: not self.turn, timeout=60), "a live pass hung"

    # the pass thread
    def wait_pass(self, until: float, halt: threading.Event) -> bool:
        with self.cv:
            self.due, self.turn = until, False
            self.cv.notify_all()
            self.cv.wait_for(lambda: self.turn or halt.is_set())
            self.due = None
            return not halt.is_set()

    def ended(self) -> None:
        with self.cv:
            self.due, self.turn, self.gone = None, False, True
            self.cv.notify_all()


class World(FakeVast):
    """One clock, a fake Vast account, a fake R2 bucket and the simulated workers."""

    def __init__(
        self,
        offers: list[dict[str, Any]] | None = None,
        *,
        boot_s: float = 60.0,
        task_s: float = 120.0,
        billed_factor: float = 1.0,
    ) -> None:
        super().__init__(
            offers=offers if offers is not None else [_offer(i) for i in range(1, 5)],
            instances=[
                {"id": FOREIGN_ID, "label": FOREIGN, "machine_id": 77, "dph_total": 0.9},
                {"id": SIBLING_ID, "label": fleet_label(OTHER_RUN, 1, project=PROJECT),
                 "machine_id": 78, "dph_total": 0.4},
            ],
        )
        self.t = 0.0
        self.jump_at: float | None = None
        self.jump = 0.0
        self.boot_s, self.task_s, self.billed_factor = boot_s, task_s, billed_factor
        self.task_s_by_gpu: dict[str, float] = {}  # a task's time on a model (else task_s)
        self.task_s_by_key: dict[str, float] = {}  # ... on one machine (before the model's)
        self.rates = False  # workers report an in-task rate while running (--cycles-metric)
        self.boot_timeline: dict[str, float] | None = None  # MachineStatus.boot, as sent
        self.rate_scale_by_key: dict[str, float] = {}  # a machine's in-task rate off by this
        self.s3 = FakeS3()
        self.r2 = R2Store("https://r2.fake.test", "bkt", client=self.s3)
        self.workers: dict[int, SimWorker] = {}
        self.ignore_release = False
        self.tamper: set[str] = set()
        self.bloat: set[str] = set()
        self.ambiguous_offers: set[int] = set()
        self.refuse_offers: set[int] = set()
        # offer id -> the HTTP statuses its next creates fail with, in order (then it rents)
        self.refuse_http: dict[int, list[int]] = {}
        self.on_create: list[Any] = []
        self.row_dph: Any = "billed"  # what a listed row carries as dph_total; else this value
        # the workers' step (simulated seconds between two looks at the world), and their
        # assignment reads: every step (None), else the real worker's two intervals
        self.step_s = 5.0
        self.idle_poll_s: float | None = None
        self.busy_poll_s: float | None = None
        self.status_lag_s = 0.0  # after a delivery, "uploading" this long before "idle"
        self.gaps: list[tuple[str, float, float]] = []  # (machine, result PUT, next task start)
        self.deliveries: list[float] = []  # when (world.t) each result JSON was PUT
        # rented model -> the GPU name its workers' statuses carry (nvidia-smi's spelling);
        # a model not in it: no gpu_name, as from a worker that predates it
        self.smi: dict[str, str] = {}
        # live runs: R2's clock is the true wall (every response's Date); each task's scripted
        # LAB_LIVE_OUT lines (seconds after its start, a payload or raw bytes); tasks whose
        # outbox PUTs all fail, or fail while the task runs (the last one lands); an outbox body
        # sent instead of the real one; who saw which version when, which line was written when
        # (simulated seconds, as world.t)
        self.s3.clock = self.true_wall
        self.live_script: dict[str, list[tuple[float, dict[str, Any] | bytes]]] = {}
        self.outbox_put_fails: set[str] = set()
        self.outbox_put_fails_running: set[str] = set()
        self.outbox_raw: dict[str, bytes] = {}
        self.live_seen_log: list[tuple[str, int, float]] = []
        self.live_written_log: list[tuple[str, int, float]] = []
        self.fail_exit: set[tuple[str, int]] = set()  # (task, attempt) that exit non-zero
        self.prime_sighting = False  # workers report the version their prime read as seen
        self.live_timer = SimLiveTimer(self)  # the loop's live pass thread, in this clock

    # clocks
    def true_wall(self) -> float:
        return T0 + self.t

    def loop_wall(self) -> float:
        jumped = self.jump if self.jump_at is not None and self.t >= self.jump_at else 0.0
        return T0 + self.t + jumped

    def clock(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        end = self.t + s
        while self.t < end - 1e-9:
            self.t = min(end, self.t + self.step_s)
            for w in list(self.workers.values()):
                w.step()
            self.live_timer.step()

    # the account
    def remove(self, iid: int) -> None:
        self.instances = [i for i in self.instances if i["id"] != iid]

    def ours(self) -> list[dict[str, Any]]:
        return [i for i in self.instances if i["id"] not in (FOREIGN_ID, SIBLING_ID)]

    def create_instance(self, **kw: Any) -> dict[str, Any]:
        for hook in self.on_create:
            hook(kw)
        r = self._rec("create_instance", **kw)
        if r is not None:
            return r  # type: ignore[no-any-return]
        offer = next((o for o in self.offers if o["id"] == kw["id"]), None)
        if self.refuse_http.get(kw["id"]):
            code = self.refuse_http[kw["id"]].pop(0)
            raise FakeVastError(f"{code} Client Error", code)
        if offer is None or kw["id"] in self.refuse_offers:
            return {"success": False, "error": "invalid_args", "msg": "no_such_ask"}
        self.offers = [o for o in self.offers if o["id"] != kw["id"]]
        self.next_id += 1
        iid = self.next_id
        self.instances.append({
            "id": iid, "label": kw["label"], "machine_id": offer["machine_id"],
            "dph_total": (round(offer["dph_total"] * self.billed_factor, 6)
                          if self.row_dph == "billed" else self.row_dph),
            "gpu_name": offer["gpu_name"], "actual_status": "running",
            "onstart": kw["onstart_cmd"], "extra_env": kw["env"],
        })
        self.workers[iid] = SimWorker(self, iid, kw["onstart_cmd"])
        self.workers[iid].gpu = offer["gpu_name"]
        if kw["id"] in self.ambiguous_offers:
            raise FakeVastError("HTTPSConnectionPool(host='console.vast.ai'): Read timed out.")
        return {"success": True, "new_contract": iid, "instance_api_key": "k" * 64}

    def destroy_instance(self, **kw: Any) -> dict[str, Any]:
        out = super().destroy_instance(**kw)
        w = self.workers.get(kw["id"])
        if w is not None:
            w.alive = False
        return out

    def calls_named(self, name: str) -> list[dict[str, Any]]:
        return [kw for n, kw in self.calls if n == name]


def _setup(
    tmp_path: Path,
    world: World,
    *,
    n_tasks: int = 4,
    budget: float = 3.0,
    machines: int = 2,
    command: str = "python x.py",
    verifier: str | None = None,
    common: Sequence[str] = (),
    **spec_kw: Any,
) -> tuple[JobStore, FleetSpec]:
    store = JobStore(tmp_path / "runs")
    m = make_manifest(RUN, command).model_copy(update={
        "backend": BackendInfo(provisioner="fleet"),
        "resources": ResourceRequest(accelerators="RTX_4090", cloud="vast"),
        "fleet": FleetRuntime(tasks_total=n_tasks),
    })
    store.create(m)
    fields: dict[str, Any] = dict(
        budget_usd=budget, mode=FleetMode.fixed, accelerators=["RTX_4090"], machines=machines,
        image="vastai/base-image:cuda-12.8.1-auto", verifier=verifier,
    )
    fields.update(spec_kw)  # an optimise run overrides mode, accelerators and machines
    spec = FleetSpec(
        run_id=RUN, project=PROJECT, command=command,
        tasks=[
            FleetTask(task_id=f"t{i}", overrides=[f"n={i}", *common], seed=i, cycles=10.0)
            for i in range(n_tasks)
        ],
        **fields,
    )
    (store.job_dir(RUN) / SPEC_FILE).write_text(spec.model_dump_json())
    fs = FleetStore(world.r2, RUN)
    world.s3.blobs[fs.bundle_key()] = b"BUNDLE"
    world.s3.blobs[fs.worker_key()] = b"WORKER"
    (tmp_path / "repo").mkdir(exist_ok=True)
    return store, spec


def _run(world: World, store: JobStore, tmp_path: Path, *, max_ticks: int | None = 200,
         **kw: Any) -> None:
    kw.setdefault("live_timer", world.live_timer)  # a live run's pass thread, in its clock
    run_loop(
        RUN, home=store.home, repo=tmp_path / "repo",
        vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
        store=FleetStore(world.r2, RUN), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, max_ticks=max_ticks, **kw,
    )


def _decisions(store: JobStore) -> list[dict[str, Any]]:
    p = store.job_dir(RUN) / DECISIONS_FILE
    return [json.loads(ln) for ln in p.read_text().splitlines()] if p.exists() else []


def _state(store: JobStore) -> FleetState:
    return FleetState.model_validate_json((store.job_dir(RUN) / STATE_FILE).read_text())


def _state_at(states: list[tuple[float, bytes]], t: float) -> FleetState:
    return FleetState.model_validate_json(next(b for at, b in states if at == t))


def _record_writes(world: World, key: str) -> list[tuple[float, bytes]]:
    """Every PUT to ``key`` (by the loop: the workers write through URLs)."""
    seen: list[tuple[float, bytes]] = []
    orig = world.s3.put_object

    def put_object(Bucket: str, Key: str, Body: Any) -> None:
        if Key == key:
            seen.append((world.t, Body if isinstance(Body, bytes) else Body.encode()))
        orig(Bucket=Bucket, Key=Key, Body=Body)

    world.s3.put_object = put_object  # type: ignore[method-assign]
    return seen


#: What the backend's dead-loop cleanup writes, and the evaluation harness reads as "the loop
#: died / never ran: the run measured nothing" (scripts/fleet_eval.py ``loop_failure``).
DEAD_LOOP_REASONS = (LOOP_DIED, "fleet loop never started")
DEAD_LOOP_VIAS = ("fleet destroy round", "none")


def _assert_not_a_dead_loop(m: Any) -> None:
    reasons = [m.end_reason or "", (m.fleet.stopped_reason if m.fleet else None) or ""]
    assert not any(r.startswith(DEAD_LOOP_REASONS) for r in reasons), reasons
    via = str((m.teardown_detail or {}).get("via") or "")
    assert via and not via.startswith(DEAD_LOOP_VIAS), via


def _assert_foreign_untouched(world: World) -> None:
    ids = {i["id"] for i in world.instances}
    assert {FOREIGN_ID, SIBLING_ID} <= ids
    destroyed = {kw["id"] for kw in world.calls_named("destroy_instance")}
    assert not destroyed & {FOREIGN_ID, SIBLING_ID}


# ------------------------------------------------------------------------------------ tests


def test_loop_end_to_end_fixed_fleet_with_fakes(tmp_path: Path) -> None:
    world = World()
    store, spec = _setup(tmp_path, world)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    assert m.fleet is not None
    assert m.fleet.tasks_verified == 4 and m.fleet.tasks_total == 4
    assert m.fleet.loop_pid == os.getpid()
    assert 0 < m.fleet.spent_usd <= spec.budget_usd
    assert m.fleet.machines_live == 0
    state = _state(store)
    assert all(t.state is TaskState.verified for t in state.tasks.values())
    assert state.stopped_reason is not None
    for i in range(4):  # verified outputs downloaded
        assert (store.job_dir(RUN) / TASKS_DIR / f"t{i}" / "out.txt").read_text().startswith(
            f"t{i} attempt")
    assert world.ours() == []  # every rental of the run is gone
    _assert_foreign_untouched(world)
    assert len(world.calls_named("create_instance")) == 2
    fs = FleetStore(world.r2, RUN)
    assert FleetState.model_validate_json(world.s3.blobs[fs.state_key()]) == state
    assert world.s3.blobs[fs.decisions_key()].decode() == (
        store.job_dir(RUN) / DECISIONS_FILE).read_text()
    kinds = [d["kind"] for d in _decisions(store)]
    assert kinds.count("rent") == 2 and kinds.count("assign") == 4 and "stop_all" in kinds


#: Optimise-mode market: model, $/h, a task's seconds on it. 400 cheap rows of the two cheapest
#: models hide the dearer ones from a search that stops at the 300 cheapest.
OPT_MODELS = [("RTX 3060", 0.05, 240.0), ("RTX 3070", 0.08, 160.0), ("RTX 3090", 0.12, 90.0),
              ("RTX 4090", 0.30, 40.0)]


def _opt_world() -> World:
    offers, i = [], 1
    for gpu, dph, _ in OPT_MODELS:
        for k in range(200 if dph < 0.1 else 6):
            offers.append(_offer(i, round(dph + k * 1e-5, 6), gpu))
            i += 1
    world = World(offers)
    world.honor_search = True  # like Vast: order, limit and the price floor are honoured
    world.task_s_by_gpu = {g: t for g, _, t in OPT_MODELS}
    world.rates = True
    return world


def test_loop_end_to_end_optimise_with_fakes(tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """The loop drives optimise mode: the offer search reaches past the 300 cheapest rows, so
    the opening spread sees every model; each tick passes the in-task rates of the attempts in
    flight; every rent and release records the figures it was decided on (``action.numbers``,
    the reason first, so ``fleet_eval`` reads them); the manifest carries the projection; and
    ``fleet_eval.summarize_run`` reads the run's files whole."""
    world = _opt_world()
    # $4.50: a spread share of $0.075 fits the 3090's first slice at its unseen price (R39)
    store, spec = _setup(tmp_path, world, n_tasks=16, budget=4.5, mode=FleetMode.optimize,
                         accelerators=None, machines=None, max_machines=8)
    seen: list[tuple[set[str] | None, dict[str, float]]] = []
    real_decide = loop_mod.decide

    def spy(sp: FleetSpec, st: FleetState, offers: Any, now: datetime, **kw: Any) -> Any:
        rates = dict(kw.get("in_task_rates") or {})
        for key in rates:  # only a machine with an attempt in flight has an in-task rate
            assert any(a.machine_key == key and a.outcome == "running"
                       for t in st.tasks.values() for a in t.attempts), key
        seen.append(({o.gpu_name for o in offers} if offers is not None else None, rates))
        return real_decide(sp, st, offers, now, **kw)

    monkeypatch.setattr(loop_mod, "decide", spy)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    assert m.fleet is not None and 0 < m.fleet.spent_usd <= spec.budget_usd
    _assert_foreign_untouched(world)
    assert world.ours() == []
    # the search's price bands: every model reaches the decision core on the first tick
    first = next(models for models, _ in seen if models is not None)
    assert len(first) >= spec.explore_models == 4
    searches = world.calls_named("search_offers")
    assert len(searches) >= 2 and any("dph_total>=" in kw["query"] for kw in searches)
    # in-task rates passed while tasks ran
    assert any(rates for _, rates in seen)
    assert all(v > 0 for _, rates in seen for v in rates.values())

    ds = _decisions(store)
    rents = [d for d in ds if d["kind"] == "rent" and "-> instance" in d["reason"]]
    assert rents
    for d in rents:
        assert {"regime_code", "basis_code", "budget_usd", "offer_id", "dph", "slice_usd",
                "instance_id"} <= set(d["numbers"]), d
        assert d["reason"].startswith(("baseline:", "opening spread:", "warm start:",
                                       "budget-bound", "cap-bound", "exploration",
                                       "the fleet is empty")), d["reason"]
    spread = [d for d in rents if d["reason"].startswith("opening spread:")]
    assert len({d["reason"].split("best-priced ")[1].split(" at")[0] for d in spread}) >= 2
    assert any("remaining_work_time_s" in d["numbers"] and "projected_total_usd" in d["numbers"]
               for d in rents)
    releases = [d for d in ds if d["kind"] == "release"]
    assert releases and all({"strike", "regime_code"} <= set(d["numbers"]) for d in releases)
    # the manifest's projection: at the end, everything verified, it is what was spent
    assert m.fleet.projected_total_usd is not None
    assert m.fleet.projected_total_usd == pytest.approx(m.fleet.spent_usd, rel=1e-6)

    # the evaluation harness reads the run's files whole
    s = fe.summarize_run(fe.load_run(store.job_dir(RUN)))
    assert s["missing"] == [] and s["complete"] and s["loop_failure"] is None
    o = s["optimiser"]
    assert o["exploration_usd"] is not None and o["exploration_usd"] > 0
    assert o["exploration_rents_unmatched"] == 0
    assert o["projected_total"]["n"] > 0
    assert o["projected_total"]["final_manifest"] == pytest.approx(m.fleet.spent_usd, rel=1e-6)
    assert o["finish_prediction"]["n"] > 0
    assert o["rents"] == sum(d["kind"] == "rent" for d in ds)
    assert o["releases"] == len(releases) > 0
    assert 0 <= o["blind_rent_machines"] <= o["machines_total"]
    assert 0 <= o["blind_rent_usd"] <= s["spent_usd"] + 1e-9
    # one definition of spent (R13): the state-derived spend is the manifest's, tails included
    assert s["spent_state_usd"] == pytest.approx(m.fleet.spent_usd, rel=1e-9)
    assert not [p for p in s["problems"] if "spend disagrees" in p], s["problems"]


def test_eval_sees_no_spend_disagreement_on_a_healthy_fleet_run(tmp_path: Path) -> None:
    """A healthy simulated multi-machine run, billed above its offers (so every machine's
    deadline moved and its tail is priced at the billed rate): ``fleet_eval``'s state-derived
    spend is the decision core's, so it equals the manifest's and no "spend disagrees" fires.
    It used to fire on every such run: the eval left the billing tail out."""
    world = World(billed_factor=1.05)
    store, spec = _setup(tmp_path, world, machines=3)
    _run(world, store, tmp_path)
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded and m.fleet is not None
    assert m.fleet.machines_total >= 3
    s = fe.summarize_run(fe.load_run(store.job_dir(RUN)))
    assert s["spent_state_usd"] == pytest.approx(m.fleet.spent_usd, rel=1e-9)
    assert s["spent_usd"] == pytest.approx(m.fleet.spent_usd, rel=1e-9)
    assert not [p for p in s["problems"] if "spend disagrees" in p], s["problems"]


def test_loop_destroys_go_out_before_the_offer_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review fix 2: the offer search (in optimise mode up to 8 queries, 2 s apart) runs after
    the tick's actions, for the next tick, so it never stands between the tick's ``now`` and
    its destroys. Only on a tick with no live machine, where there is nothing to delay, does it
    run first. Vast calls here are really spaced (``min_interval_s`` 2 s of simulated time)."""
    monkeypatch.setattr(loop_mod, "OFFER_REFRESH_S", 0.0)  # every tick refreshes
    world = World(boot_s=10_000.0)  # no box ever comes up: each is destroyed at its window
    store, _ = _setup(tmp_path, world)
    run_loop(
        RUN, home=store.home, repo=tmp_path / "repo",
        vast=VastFleet(world, min_interval_s=2.0, clock=world.clock, sleep=world.sleep),
        store=FleetStore(world.r2, RUN), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, max_ticks=60,
    )
    ticks: list[list[str]] = []
    for name, _kw in world.calls:  # a tick starts with its listing (one call per page)
        if name == "show_instances_v1" and (not ticks or ticks[-1][-1] != name):
            ticks.append([])
        if ticks:
            ticks[-1].append(name)
    both = [t for t in ticks if "destroy_instance" in t and "search_offers" in t]
    assert both, "no tick both destroyed and searched"
    for t in both:
        last_destroy = max(i for i, n in enumerate(t) if n == "destroy_instance")
        assert last_destroy < t.index("search_offers"), t
    # the first tick (nothing live) searched before it rented
    first = ticks[0]
    assert first.index("search_offers") < first.index("create_instance")
    # each search's bands, and why it stopped, are in the loop's log
    assert "offer search: band 1 (cheapest): " in capsys.readouterr().err


def test_a_failed_offer_search_waits_out_the_refresh_interval(tmp_path: Path) -> None:
    """Final review minor 7: a search that failed dropped the cache and its time, so the next
    tick searched again -- every 30 s while Vast was down, against the one-search-per-
    ``OFFER_REFRESH_S`` bound. Its time is kept now: no search for ``OFFER_REFRESH_S`` after
    it, and offers read as unreadable (``None``: nothing rented) meanwhile. Once Vast answers,
    the run rents."""
    world = World()
    store, _ = _setup(tmp_path, world)
    times: list[float] = []
    real = world.search_offers

    def search_offers(**kw: Any) -> list[Any]:
        times.append(world.t)
        if world.t < 400.0:
            raise ConnectionError("console.vast.ai: connection refused")
        return real(**kw)

    world.search_offers = search_offers  # type: ignore[method-assign]
    _run(world, store, tmp_path, max_ticks=30)
    assert len(times) >= 4 and times[0] < 400.0 <= times[-1], times
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert all(g >= loop_mod.OFFER_REFRESH_S for g in gaps), times
    rents = [d for d in _decisions(store) if d["kind"] == "rent"]
    assert rents and min(_t_of(d["at"]) for d in rents) >= 400.0, rents


def test_loop_saves_the_state_before_any_search_on_a_live_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix round 2: the post-action offer refresh runs after ``_persist``. Whenever a search
    starts with machines live, the saved ``fleet_state.json`` is the state the tick's
    assignments were written from, so a loop killed mid-search leaves no worker holding a
    deadline (an extend's) the saved state does not commit."""
    monkeypatch.setattr(loop_mod, "OFFER_REFRESH_S", 0.0)  # every tick refreshes
    world = World(task_s=2500.0)  # long tasks: the boxes are extended while they run
    store, _ = _setup(tmp_path, world, n_tasks=6, machines=2, budget=3.0)
    state_file = store.job_dir(RUN) / loop_mod.STATE_FILE
    checked, unsaved = 0, []  # collected, not asserted in the spy: the loop catches a tick's
    real = loop_mod.FleetLoop._current_offers  # exceptions, which would hide the failure

    def spy(self: loop_mod.FleetLoop, now: datetime) -> Any:
        nonlocal checked
        if any(m.ended_at is None for m in self.state.machines.values()):
            if FleetState.model_validate_json(state_file.read_text()) != self.state:
                unsaved.append(now)
            checked += 1
        return real(self, now)

    monkeypatch.setattr(loop_mod.FleetLoop, "_current_offers", spy)
    _run(world, store, tmp_path, max_ticks=200)
    assert unsaved == [] and checked > 10, (len(unsaved), checked)
    extends = [d for d in _decisions(store) if d["kind"] == "extend"]
    assert extends  # the deadlines did move while searches ran


def test_loop_logs_once_per_machine_whose_listed_row_has_no_price(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R39: a machine listed in a row without a usable ``dph_total`` stays unpriced -- its money
    at the offer x 1.10 -- with the loop present every tick. That is logged, once per machine,
    so it would be seen live."""
    for row_dph in (None, "n/a", 0.0):
        world = World()
        world.row_dph = row_dph
        store, _ = _setup(tmp_path / str(row_dph), world)
        _run(world, store, tmp_path / str(row_dph), max_ticks=12)
        err = capsys.readouterr().err
        st = _state(store)
        keys = sorted(st.machines)
        assert len(keys) == 2
        for k in keys:
            assert err.count(f"{k}'s listed row has no usable dph_total") == 1, (row_dph, err)
            assert not st.machines[k].billed_dph  # never priced: None, or 0 (a misread)
            assert st.machines[k].dph == pytest.approx(
                unseen_dph(st.machines[k].offer_dph))
    world = World()  # priced rows: nothing logged
    store, _ = _setup(tmp_path / "priced", world)
    _run(world, store, tmp_path / "priced", max_ticks=12)
    assert "has no usable dph_total" not in capsys.readouterr().err


def test_destroy_record_numbers_carry_int_instance_ids_only() -> None:
    """A Destroy's record numbers (floats only) carry a Vast int instance id as itself and a
    machine with none as 0.0, as the Vast log always has, and leave a provider-prefixed str id
    out instead of raising on it: the record is written after the destroy and its state
    update, so a raise there would escape the cost-critical destroy path. (The loop cannot
    reach a str id here yet -- ``_vast_id`` refuses one first -- so the builder is tested.)"""
    at = datetime.fromtimestamp(T0, timezone.utc)

    def rec(iid: int | str | None, provider: str = "vast") -> MachineRecord:
        return MachineRecord(
            key="m01", provider=provider, instance_id=iid, offer_id=1,
            host_id=7 if provider == "vast" else None, gpu_name="RTX 4090", offer_dph=0.3,
            rented_at=at, slice_usd=1.0, deadline_at=at, phase=MachinePhase.booting)

    strike = Destroy("m01", reason="dead launch", strike=True)
    vast = loop_mod._destroy_numbers(rec(5001), strike)
    assert vast == {"instance_id": 5001.0, "strike": 1.0, "dead_launch": 1.0}
    assert list(vast) == ["instance_id", "strike", "dead_launch"]  # the log's key order
    assert loop_mod._destroy_numbers(rec(None), Destroy("m01", reason="r")) == {
        "instance_id": 0.0, "strike": 0.0, "dead_launch": 0.0}
    runpod = loop_mod._destroy_numbers(rec("runpod:abc", "runpod"), strike)
    assert runpod == {"strike": 1.0, "dead_launch": 1.0}
    # every id the loop records goes through the same rule
    assert loop_mod._id_numbers("offer_id", 42) == {"offer_id": 42.0}
    assert loop_mod._id_numbers("offer_id", "salad:g:batch@1#1") == {}
    assert loop_mod._id_numbers("instance_id", None) == {"instance_id": 0.0}


def test_loop_unknown_destroy_sets_teardown_unknown(tmp_path: Path) -> None:
    world = World()
    world.ignore_release = True  # a box that does not end itself
    world.raise_on["destroy_instance"] = RuntimeError("Vast answered 500")
    store, _ = _setup(tmp_path, world)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded  # every task verified; the teardown is the problem
    assert m.teardown_status == "unknown"
    assert m.teardown_detail is not None
    ours = sorted(i["id"] for i in world.ours())
    assert len(ours) == 2
    assert sorted(m.teardown_detail["remaining"]) == ours
    per_id = [sum(1 for kw in world.calls_named("destroy_instance") if kw["id"] == i)
              for i in ours]
    assert all(5 <= n <= 6 for n in per_id), per_id  # the stop tick, then retries
    _assert_foreign_untouched(world)


@pytest.mark.parametrize("broken", ["listing", "search"])
def test_loop_vast_unreadable_rents_nothing(tmp_path: Path, broken: str) -> None:
    world = World()
    if broken == "listing":
        world.raise_on["show_instances_v1"] = FakeVastError("502 Bad Gateway", 502)
    else:
        world.raise_on["search_offers"] = FakeVastError("429 Too Many Requests", 429)
    store, _ = _setup(tmp_path, world)
    _run(world, store, tmp_path, max_ticks=6)

    assert world.calls_named("create_instance") == []
    m = store.read_manifest(RUN)
    assert m.status is JobState.running
    assert m.fleet is not None and m.fleet.spent_usd == 0.0
    assert world.calls_named("destroy_instance") == []


def test_loop_stop_at_budget_reports_partial(tmp_path: Path) -> None:
    world = World(task_s=250.0)
    store, spec = _setup(tmp_path, world, n_tasks=8, budget=0.20)
    _run(world, store, tmp_path, max_ticks=400)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert m.end_reason is not None and m.end_reason.startswith("budget exhausted"), m.end_reason
    assert m.fleet is not None
    v = m.fleet.tasks_verified
    assert 0 < v < 8
    assert f"{v}/8 tasks verified" in m.end_reason
    assert 0 < m.fleet.spent_usd <= spec.budget_usd + 1e-9
    assert m.teardown_status == "succeeded"
    assert world.ours() == []
    _assert_foreign_untouched(world)


@pytest.mark.parametrize("failing", ["runtime", "manifest"])
def test_loop_records_pid_before_first_rent_and_refuses_if_it_cannot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    # the healthy case: the pid is recorded in both places by the time the first create is sent
    world = World()
    store, _ = _setup(tmp_path, world)
    seen: list[tuple[Any, Any]] = []
    world.on_create.append(lambda kw: seen.append((
        store.read_manifest(RUN).fleet.loop_pid,  # type: ignore[union-attr]
        store.read_runtime(RUN).get("runner_pid"),
    )))
    _run(world, store, tmp_path, max_ticks=1)
    assert seen and seen[0] == (os.getpid(), os.getpid())

    # a record that fails: nothing is ever rented
    world2 = World()
    store2, _ = _setup(tmp_path / "second", world2)

    def boom(*a: Any, **k: Any) -> Any:
        raise OSError("No space left on device")

    if failing == "runtime":
        monkeypatch.setattr(JobStore, "write_runtime", boom)
    else:
        monkeypatch.setattr(JobStore, "update_manifest", boom)
    _run(world2, store2, tmp_path / "second", max_ticks=3)
    assert world2.calls_named("create_instance") == []
    assert world2.calls_named("search_offers") == []
    if failing == "runtime":  # the manifest still works: the run ends, nothing rented
        m = store2.read_manifest(RUN)
        assert m.status is JobState.failed and "pid" in (m.end_reason or "")
        assert m.teardown_status == "succeeded"
        # R27: read as never started (VOID), never as the backend's dead-loop cleanup
        assert (m.end_reason or "").startswith(loop_mod.NEVER_STARTED_PREFIX + ": ")
        assert not str((m.teardown_detail or {}).get("via")).startswith(DEAD_LOOP_VIAS)


def test_loop_honours_stop_marker_before_first_rent(tmp_path: Path) -> None:
    world = World()
    store, _ = _setup(tmp_path, world)
    (store.job_dir(RUN) / STOP_FILE).write_text("{}")
    _run(world, store, tmp_path, max_ticks=3)

    assert world.calls_named("create_instance") == []
    m = store.read_manifest(RUN)
    assert m.status is JobState.cancelled
    assert (m.end_reason or "").startswith("cancelled by user")
    assert m.teardown_status == "succeeded"

    # a run already ended elsewhere: the loop rents nothing and changes nothing
    world2 = World()
    store2, _ = _setup(tmp_path / "second", world2)
    store2.update_manifest(RUN, status=JobState.failed, end_reason="ended elsewhere")
    _run(world2, store2, tmp_path / "second", max_ticks=3)
    assert world2.calls_named("create_instance") == []
    m2 = store2.read_manifest(RUN)
    assert m2.status is JobState.failed and m2.end_reason == "ended elsewhere"


def test_loop_honours_stop_marker_mid_run(tmp_path: Path) -> None:
    world = World(task_s=600.0)
    store, _ = _setup(tmp_path, world)
    marker = store.job_dir(RUN) / STOP_FILE
    orig_sleep = world.sleep

    def sleep(s: float) -> None:
        orig_sleep(s)
        if world.t >= 150 and not marker.exists():
            marker.write_text("{}")

    world.sleep = sleep  # type: ignore[method-assign]
    _run(world, store, tmp_path, max_ticks=50)
    m = store.read_manifest(RUN)
    assert m.status is JobState.cancelled
    assert m.end_reason == "cancelled by user: 0/4 tasks verified"
    assert m.teardown_status == "succeeded"
    assert world.ours() == []
    _assert_foreign_untouched(world)


def test_loop_rewrites_assignments_every_tick_with_fresh_heartbeat_and_deadline(
    tmp_path: Path,
) -> None:
    world = World(task_s=10_000.0, billed_factor=1.5)  # offer $0.30, billed $0.45
    store, spec = _setup(tmp_path, world, machines=1)
    fs = FleetStore(world.r2, RUN)
    writes = _record_writes(world, fs.assign_key("m01"))
    states = _record_writes(world, fs.state_key())
    _run(world, store, tmp_path, max_ticks=8)

    ticks = sorted({t for t, _ in states})
    assert len(ticks) == 8
    by_tick: dict[float, list[Assignment]] = {}
    for t, body in writes:
        by_tick.setdefault(t, []).append(Assignment.model_validate_json(body))
    assert sorted(by_tick) == ticks  # written on every tick, from the first
    assert all(len(v) == 1 for v in by_tick.values())
    seqs = [by_tick[t][0].seq for t in ticks]
    hbs = [by_tick[t][0].loop_heartbeat_at for t in ticks]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert all(b > a for a, b in zip(hbs, hbs[1:]))  # fresh every tick
    for (t, sbody) in states:
        st = FleetState.model_validate_json(sbody)
        assert by_tick[t][0].deadline_at == st.machines["m01"].deadline_at
    # The first slice pays the longer of slice_s and the boot window (allowance + destroy lead)
    # at $0.33, the offer's $0.30 x 1.10 while no billed price is seen (R39); the first
    # listing's billed $0.45 then moved the deadline in (the box is ready by the next tick, so
    # it is not topped back up to its window).
    rented = datetime.fromtimestamp(T0, timezone.utc)
    d0, d1 = by_tick[ticks[0]][0].deadline_at, by_tick[ticks[1]][0].deadline_at
    run_s = max(spec.slice_s, spec.boot_allowance_s + DESTROY_LEAD_TICKS * spec.tick_s)
    assert run_s > spec.slice_s  # the case the boot-window rule changes
    slice_usd = unseen_dph(0.30) * (run_s + spec.billing_tail_s) / 3600
    assert _state_at(states, ticks[0]).machines["m01"].slice_usd == pytest.approx(slice_usd)
    assert (d0 - rented).total_seconds() == pytest.approx(run_s, abs=1e-3)
    assert (d1 - rented).total_seconds() == pytest.approx(
        slice_usd / 0.45 * 3600 - spec.billing_tail_s, abs=1e-3)
    assert _state(store).machines["m01"].billed_dph == pytest.approx(0.45)
    assert any(a.action == "run" for a in by_tick[ticks[-1]])


def test_loop_ambiguous_rent_is_committed_then_adopted(tmp_path: Path) -> None:
    world = World(offers=[_offer(1, 0.20), _offer(2, 0.25), _offer(3, 0.30), _offer(4, 0.35)])
    world.ambiguous_offers = {1}  # created, but the reply was lost
    world.refuse_offers = {2}  # definitively refused: nothing created
    store, spec = _setup(tmp_path, world)
    fs = FleetStore(world.r2, RUN)
    states = _record_writes(world, fs.state_key())
    _run(world, store, tmp_path)

    first = FleetState.model_validate_json(states[0][1])
    m01 = first.machines["m01"]
    assert m01.instance_id is None and m01.phase.value == "requested"
    assert "m02" not in first.machines  # the refusal recorded nothing
    now0 = datetime.fromtimestamp(T0, timezone.utc)
    assert first.committed_usd(now0, billing_tail_s=spec.billing_tail_s) >= m01.slice_usd
    made = {iid for iid, w in world.workers.items() if w.key == "m01"}
    adopted_ids = {
        FleetState.model_validate_json(b).machines["m01"].instance_id for _, b in states[1:]
    }
    assert len(made) == 1 and adopted_ids - {None} == made, "the unknown create was not adopted"
    # the refused offer is not retried before the next refresh
    tries = [kw for kw in world.calls_named("create_instance") if kw["id"] == 2]
    assert len(tries) == 1
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded and m.teardown_status == "succeeded"
    assert world.ours() == []
    text = (store.job_dir(RUN) / DECISIONS_FILE).read_text()
    assert "outcome unknown" in text and "adopted" in text


@pytest.mark.parametrize("how", ["http_410", "no_such_ask"])
def test_loop_never_rents_an_offer_vast_refused_again(tmp_path: Path, how: str) -> None:
    """Task 13-live, run 2: an offer Vast refused (410 Gone) was chosen again 13 minutes later
    and refused again -- a refusal recorded no machine, and dropping the offer from the cached
    search lasted only until the next search listed it again. Here offer 1 is refused on every
    try and stays listed; two machines are wanted and only offer 2 can be one, so every tick
    has a free slot and every search (2 min apart) lists offer 1 again. Refused with a 4xx
    (410), it is tried once. Refused by an error reply with no HTTP status (``no_such_ask``)
    it is not memoised (Task 14 pre-review: fail open) and is tried again at later searches,
    as before Task 14."""
    world = World(offers=[_offer(1, 0.20), _offer(2, 0.25)])
    if how == "http_410":
        world.refuse_http = {1: [410] * 100}  # Vast's answer to every create of it
    else:
        world.refuse_offers = {1}
    store, _ = _setup(tmp_path, world, n_tasks=6, machines=2)
    _run(world, store, tmp_path)

    assert len(world.calls_named("search_offers")) >= 3  # listed again, more than once
    tries = [kw for kw in world.calls_named("create_instance") if kw["id"] == 1]
    refused = [d for d in _decisions(store)
               if d["kind"] == "rent" and "refused by Vast" in d["reason"]]
    if how == "http_410":
        assert len(tries) == 1, len(tries)
        assert _state(store).refused_offer_ids == [1]
        assert len(refused) == 1 and "never chosen again" in refused[0]["reason"]
    else:
        assert len(tries) >= 2, len(tries)
        assert _state(store).refused_offer_ids == []
        assert len(refused) == len(tries) and "stays eligible" in refused[0]["reason"]
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded and m.teardown_status == "succeeded"
    assert world.ours() == []


def test_loop_rents_past_a_refused_cheap_offer_still_listed(tmp_path: Path) -> None:
    """Task 14 pre-review round 2: in optimise mode a refused offer anchors nothing in the
    per-model price guard. The model's cheap offer refuses (410, memoised) and Vast keeps
    listing it; the $0.90 one, 4.5x its price, is the cheapest the run may rent, passes the
    guard and is rented -- the run is not shut out, and ends succeeded."""
    world = World(offers=[_offer(1, 0.20), _offer(2, 0.90)])
    world.refuse_http = {1: [410] * 100}
    store, _ = _setup(tmp_path, world, n_tasks=4, budget=5.0, mode=FleetMode.optimize,
                      accelerators=["RTX_4090"], machines=None, max_machines=2)
    _run(world, store, tmp_path, max_ticks=200)

    tries = [kw["id"] for kw in world.calls_named("create_instance")]
    assert tries[0] == 1 and tries.count(1) == 1 and 2 in tries, tries
    assert len(world.calls_named("search_offers")) >= 2  # listed again: not tried again
    assert _state(store).refused_offer_ids == [1]
    # the guard kept offer 2 out only while offer 1 could still be rented
    (refusal,) = [d for d in _decisions(store)
                  if d["kind"] == "rent" and "refused by Vast" in d["reason"]]
    skips = [d for d in _decisions(store) if d["kind"] == "skip"]
    assert all(d["at"] <= refusal["at"] and "offer 2" in d["reason"] for d in skips), skips
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded and m.teardown_status == "succeeded"
    assert world.ours() == []


def test_loop_rents_an_offer_again_after_a_rate_limit(tmp_path: Path) -> None:
    """Task 14 pre-review: a 429 on a create is a rate limit, not Vast refusing the offer.
    Nothing was created (its slice is released, as for any refusal), but the offer is not
    memoised: the next search lists it again and it is rented."""
    world = World(offers=[_offer(1, 0.20), _offer(2, 0.25)])
    world.refuse_http = {1: [429]}  # the first create of offer 1 only
    store, _ = _setup(tmp_path, world, n_tasks=6, machines=2)
    _run(world, store, tmp_path)

    tries = [kw for kw in world.calls_named("create_instance") if kw["id"] == 1]
    assert len(tries) == 2, len(tries)
    st = _state(store)
    assert st.refused_offer_ids == []
    assert [m.offer_id for m in st.machines.values()].count(1) == 1  # rented the second time
    (limited,) = [d for d in _decisions(store)
                  if d["kind"] == "rent" and "refused by Vast" in d["reason"]]
    assert "rate limit" in limited["reason"] and "stays eligible" in limited["reason"]
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded and m.teardown_status == "succeeded"
    assert world.ours() == []


def test_loop_uses_only_run_instances_for_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World()
    store, _ = _setup(tmp_path, world)
    seen: list[Any] = []
    real = loop_mod.apply_observation

    def spy(state: Any, obs: Any, spec: Any, now: Any) -> Any:
        seen.append(obs)
        return real(state, obs, spec, now)

    monkeypatch.setattr(loop_mod, "apply_observation", spy)
    _run(world, store, tmp_path)

    assert seen
    for obs in seen:
        if obs.instances_alive is not None:
            assert not obs.instances_alive & {FOREIGN_ID, SIBLING_ID}
        if obs.instance_keys is not None:
            assert not set(obs.instance_keys) & {FOREIGN_ID, SIBLING_ID}
        assert set(obs.billed_dph) <= {"m01", "m02"}
    assert store.read_manifest(RUN).status is JobState.succeeded
    _assert_foreign_untouched(world)


def test_loop_wall_clock_jump_does_not_destroy_healthy_boxes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(task_s=300.0)
    world.jump_at, world.jump = 200.0, 7200.0  # the laptop's wall clock leaps two hours
    store, _ = _setup(tmp_path, world)
    _run(world, store, tmp_path)

    ds = _decisions(store)
    stop_at = next(i for i, d in enumerate(ds) if d["kind"] == "stop_all")
    assert not [d for d in ds[:stop_at] if d["kind"] == "destroy"]
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded and m.teardown_status == "succeeded"
    assert all(w.end_reason in (None, "released") for w in world.workers.values())
    assert any(d["kind"] == "skip" and "wall clock" in d["reason"] for d in ds)
    assert "wall clock" in capsys.readouterr().err


def test_loop_presigned_expiry_covers_max_run(tmp_path: Path) -> None:
    world = World()
    store, spec = _setup(tmp_path, world)
    expiries: list[tuple[str, int]] = []
    orig = world.s3.generate_presigned_url

    def presign(ClientMethod: str, Params: dict[str, Any], ExpiresIn: int = 3600) -> str:
        expiries.append((ClientMethod, ExpiresIn))
        return orig(ClientMethod, Params, ExpiresIn)

    world.s3.generate_presigned_url = presign  # type: ignore[method-assign]
    _run(world, store, tmp_path)
    assert {m for m, _ in expiries} == {"get_object", "put_object"}
    assert all(spec.max_run_s <= e <= R2_MAX_S for _, e in expiries), sorted(set(expiries))

    # a machine never lives past max_run_s: its deadline is capped there, URLs outlive it
    world2 = World(task_s=10_000.0)
    store2, spec2 = _setup(tmp_path / "second", world2, machines=1, max_run_s=900)
    fs2 = FleetStore(world2.r2, RUN)
    writes = _record_writes(world2, fs2.assign_key("m01"))
    exp2: list[int] = []
    orig2 = world2.s3.generate_presigned_url

    def presign2(ClientMethod: str, Params: dict[str, Any], ExpiresIn: int = 3600) -> str:
        exp2.append(ExpiresIn)
        return orig2(ClientMethod, Params, ExpiresIn)

    world2.s3.generate_presigned_url = presign2  # type: ignore[method-assign]
    _run(world2, store2, tmp_path / "second", max_ticks=6)
    assert writes
    for _, body in writes:
        a = Assignment.model_validate_json(body)
        assert a.deadline_at.timestamp() <= T0 + 900
    _, args = _onstart_args(world2.calls_named("create_instance")[0]["onstart_cmd"])
    assert float(args["--deadline-epoch"]) <= T0 + 900
    assert all(900 <= e <= R2_MAX_S for e in exp2)


def test_loop_strikes_dead_launch_host_in_memo(tmp_path: Path) -> None:
    world = World(boot_s=100_000.0)  # never boots
    store, _ = _setup(tmp_path, world, machines=1, boot_allowance_s=300)
    _run(world, store, tmp_path, max_ticks=14)
    memo = DeadHostMemo.for_home(store.home)
    assert memo.strikes(machine_key("vast", 1001)) == 1
    ds = _decisions(store)
    assert any(d["kind"] == "destroy" and "dead launch" in d["reason"] for d in ds)


def test_loop_verifier_rejection_destroys_and_redoes(tmp_path: Path) -> None:
    world = World()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "verify.py").write_text(
        "from pathlib import Path\n\n"
        "def check(result_dir):\n"
        "    return (Path(result_dir) / 'machine.txt').read_text() != 'm01'\n"
    )
    store, _ = _setup(tmp_path, world, verifier="verify.py:check")
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert DeadHostMemo.for_home(store.home).strikes(machine_key("vast", 1001)) == 1
    for i in range(4):
        assert (store.job_dir(RUN) / TASKS_DIR / f"t{i}" / "machine.txt").read_text() != "m01"
    assert any(a.outcome == "wrong" for t in _state(store).tasks.values() for a in t.attempts)


def test_load_verifier_imports_a_module_beside_it(tmp_path: Path) -> None:
    """Regression (T7 smoke prep): ``experiments/modmult/verify.py`` imports its sibling
    ``derive``; the loader ran the file with no path to that directory, so the loop refused to
    start (``No module named 'derive'``). The directory is on ``sys.path`` while the file loads,
    and only then."""
    import sys

    sub = tmp_path / "repo" / "checks"
    sub.mkdir(parents=True)
    sibling = f"lab_t7_sibling_{os.getpid()}"
    (sub / f"{sibling}.py").write_text("ANSWER = True\n")
    (sub / "verify.py").write_text(
        f"from {sibling} import ANSWER\n\ndef check(result_dir):\n    return ANSWER\n"
    )
    before = list(sys.path)
    try:
        fn = loop_mod._load_verifier(tmp_path / "repo", "checks/verify.py:check")
        assert fn(tmp_path) is True
        assert sys.path == before
    finally:
        sys.modules.pop(sibling, None)


def test_load_verifier_loads_the_modmult_fixture_verifier() -> None:
    """The smoke's own verifier (``scripts/fleet_eval.py``'s ``VERIFIER``) loads through the
    loop's loader. Loading only: nothing is computed."""
    import sys

    repo = Path(__file__).resolve().parents[1]
    had_derive = "derive" in sys.modules
    try:
        fn = loop_mod._load_verifier(repo, "experiments/modmult/verify.py:check")
        assert callable(fn)
    finally:
        if not had_derive:
            sys.modules.pop("derive", None)


def test_loop_checksum_mismatch_is_a_wrong_result(tmp_path: Path) -> None:
    world = World()
    world.tamper = {"m01"}  # m01's records do not match its tars
    store, _ = _setup(tmp_path, world)
    _run(world, store, tmp_path)
    assert store.read_manifest(RUN).status is JobState.succeeded
    assert DeadHostMemo.for_home(store.home).strikes(machine_key("vast", 1001)) == 1
    st = _state(store)
    assert all(
        a.machine_key != "m01" for t in st.tasks.values() for a in t.attempts if a.outcome == "ok"
    )


def test_extraction_takes_only_members_the_size_its_record_lists(tmp_path: Path) -> None:
    """Final review minor 8: the archive's download is capped at what the record lists, but a
    gzip stream decompresses to far more -- a member listed at 10 bytes could unpack to
    gigabytes on the laptop. Only members whose size is the record's ``bytes`` for them are
    extracted, which bounds what lands on disk by the record; the one that differs is left
    out, so the hash check then fails it as a wrong result."""
    tar_path = tmp_path / "result.tar.gz"
    with tarfile.open(tar_path, "w:gz") as t:
        for name, data in (("out/a.txt", b"a" * 100), ("out/b.txt", b"b" * 5000),
                           ("unlisted.txt", b"c")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    files = {"out/a.txt": FileDigest(bytes=100, sha256="x"),
             "out/b.txt": FileDigest(bytes=10, sha256="y")}  # listed far smaller than it is
    dest = tmp_path / "files"
    loop_mod._extract_listed(tar_path, dest, files)
    assert (dest / "out/a.txt").read_bytes() == b"a" * 100
    assert not (dest / "out/b.txt").exists() and not (dest / "unlisted.txt").exists()


def test_loop_never_double_wraps_uv_run(tmp_path: Path) -> None:
    assert task_command("uv run python x.py") == "python x.py"
    assert task_command("python x.py") == "python x.py"
    assert task_command("  uv   run --with numpy python x.py") == "--with numpy python x.py"
    assert task_command("uvx run.py") == "uvx run.py"
    world = World(task_s=10_000.0)
    store, _ = _setup(tmp_path, world, machines=1, command="uv run python x.py")
    fs = FleetStore(world.r2, RUN)
    _run(world, store, tmp_path, max_ticks=4)
    a = Assignment.model_validate_json(world.s3.blobs[fs.assign_key("m01")])
    assert a.command == "python x.py"


def test_loop_sends_no_secrets_and_logs_no_presigned_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LAB_FLEET_END_CMD", "echo ended")
    monkeypatch.setenv("CONTAINER_API_KEY", "container-secret-value")
    world = World()
    store, _ = _setup(tmp_path, world)
    _run(world, store, tmp_path)
    for kw in world.calls_named("create_instance"):
        assert kw["env"] == {}
        assert "container-secret-value" not in json.dumps(kw)
        assert "LAB_FLEET_END_CMD" not in json.dumps(kw)
    fs = FleetStore(world.r2, RUN)
    for text in (
        (store.job_dir(RUN) / DECISIONS_FILE).read_text(),
        (store.job_dir(RUN) / STATE_FILE).read_text(),
        world.s3.blobs[fs.decisions_key()].decode(),
        store.manifest_path(RUN).read_text(),
    ):
        assert "sig=fake" not in text and "?method=" not in text
    # machine keys survive (lab.redact would have masked every *_key field)
    assert '"machine_key":"m01"' in (store.job_dir(RUN) / STATE_FILE).read_text()


def test_loop_end_never_carries_the_dead_loop_markers(tmp_path: Path) -> None:
    """The evaluation harness voids a run whose manifest says its loop died: the backend's
    ``end_reason`` markers, or a ``via`` written by its dead-loop destroy round. Every end the
    loop records itself must carry neither -- healthy, partial, cancelled or unconfirmed."""
    # the backend's own markers are what this test guards against (kept in step with it)
    probe = FakeVast()
    _, detail = destroy_round(VastFleet(probe, min_interval_s=0.0, sleep=lambda s: None),
                              RUN, PROJECT)
    assert str(detail["via"]).startswith(DEAD_LOOP_VIAS[0])
    assert loop_mod.LOOP_TEARDOWN_VIA == "fleet loop teardown"

    cases: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
        ("healthy", {}, {}),
        ("budget", {"task_s": 250.0}, {"n_tasks": 8, "budget": 0.20}),
        ("unknown", {}, {}),
        ("stop-first", {}, {}),
    ]
    for name, wkw, skw in cases:
        world = World(**wkw)
        if name == "unknown":
            world.ignore_release = True
            world.raise_on["destroy_instance"] = RuntimeError("Vast answered 500")
        store, _ = _setup(tmp_path / name, world, **skw)
        if name == "stop-first":
            (store.job_dir(RUN) / STOP_FILE).write_text("{}")
        _run(world, store, tmp_path / name, max_ticks=400)
        m = store.read_manifest(RUN)
        assert m.status in (JobState.succeeded, JobState.failed, JobState.cancelled), name
        _assert_not_a_dead_loop(m)
        expected = "fleet loop: nothing was rented" if name == "stop-first" else (
            "fleet loop teardown")
        assert m.teardown_detail is not None and m.teardown_detail["via"] == expected, name


class _LaggingListing(World):
    """Vast's listing catches up with a destroy only after ``LAG_S`` (a repeat destroy of a row
    still being removed is accepted, as Vast does)."""

    LAG_S = 45.0

    def __init__(self) -> None:
        super().__init__()
        self.gone_at: dict[int, float] = {}

    def destroy_instance(self, **kw: Any) -> dict[str, Any]:
        row = next((i for i in self.instances if i["id"] == kw["id"]), None)
        out = super().destroy_instance(**kw)
        if row is not None:
            self.gone_at.setdefault(kw["id"], self.t + self.LAG_S)
            self.instances.append(row)
        return out

    def show_instances_v1(self, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("after_token") is None:
            self.instances = [i for i in self.instances
                              if self.gone_at.get(i["id"], float("inf")) > self.t]
        return super().show_instances_v1(params)


def test_loop_signal_keeps_teardown_spacing(tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """A signal cuts the loop's tick sleeps short, never the teardown's spacing: that spacing is
    what lets Vast's listing catch up with a destroy. Collapsed, five instant rounds would read a
    rental Vast is still removing as alive and report a clean teardown as "unknown" (R10)."""
    world = _LaggingListing()
    store, _ = _setup(tmp_path, world, n_tasks=8)
    signals: list[str] = []
    monkeypatch.setattr(loop_mod, "_SIGNALS", signals)

    def tick_sleep(s: float) -> None:  # the process's tick sleep: returns at once once signalled
        if signals:
            return
        world.sleep(s)
        if world.t >= 200.0:
            signals.append("SIGTERM")

    run_loop(
        RUN, home=store.home, repo=tmp_path / "repo",
        vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
        store=FleetStore(world.r2, RUN), clock=world.clock, sleep=tick_sleep,
        wall=world.loop_wall, max_ticks=400, teardown_sleep=world.sleep,
    )
    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert (m.end_reason or "").startswith("fleet loop stopped by SIGTERM: "), m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    assert m.teardown_detail is not None and m.teardown_detail["remaining"] == []
    assert world.ours() == []
    _assert_not_a_dead_loop(m)
    _assert_foreign_untouched(world)


def test_loop_main_wires_a_signal_proof_teardown_sleep(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    import signal
    import time

    seen: dict[str, Any] = {}
    monkeypatch.setattr(loop_mod, "run_loop", lambda run_id, **kw: seen.update(kw))
    monkeypatch.setattr(signal, "signal", lambda *a: None)  # leave pytest's handlers alone
    monkeypatch.setattr(loop_mod, "_loop_r2_store",
                        lambda *_: R2Store("https://r2.fake.test", "bkt", client=FakeS3()))
    monkeypatch.setattr(loop_mod, "_loop_vast_client", lambda: FakeVast())
    monkeypatch.setenv(loop_mod.HOME_ENV, str(tmp_path / "runs"))
    monkeypatch.chdir(tmp_path)
    assert loop_mod.main([RUN]) == 0
    assert seen["sleep"] is loop_mod._sleep_unless_signalled
    assert seen["teardown_sleep"] is time.sleep


# ------------------------------------------------------------------------- fix round 1 (6b)

FAKE_KEY = "SECRETKEY" + "0123456789abcdef" * 2


def test_loop_never_logs_the_vast_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """vastai-sdk sends ``api_key`` in the query string, and requests quotes the URL without its
    scheme, so a ConnectionError carries the key past a scrub of ``https://…?`` queries. Every
    log line, decision and end reason must go out without it."""
    msg = ("HTTPConnectionPool(host='console.vast.ai', port=443): Max retries exceeded with url: "
           f"/api/v1/instances/?limit=25&api_key={FAKE_KEY} (Caused by NewConnectionError("
           "'<urllib3.connection.HTTPSConnection object>: Failed to establish a new connection'))")
    # a listing that fails, and an offer search that fails, the way the SDK's do
    world = World()
    store, _ = _setup(tmp_path / "a", world)
    world.raise_on["show_instances_v1"] = ConnectionError(msg)
    _run(world, store, tmp_path / "a", max_ticks=3)
    del world.raise_on["show_instances_v1"]
    world.raise_on["search_offers"] = ConnectionError(msg)
    _run(world, store, tmp_path / "a", max_ticks=3)
    # a tick that fails outright: its traceback is logged, and three in a row end the run
    world2 = World()
    store2, _ = _setup(tmp_path / "b", world2)

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError(msg)

    monkeypatch.setattr(loop_mod, "decide", boom)
    _run(world2, store2, tmp_path / "b", max_ticks=5)

    err = capsys.readouterr().err
    assert "api_key" in err and "Traceback" in err  # the failures were logged ...
    assert FAKE_KEY not in err  # ... without the key
    for st in (store, store2):
        for p in st.job_dir(RUN).rglob("*"):
            if p.is_file():
                assert FAKE_KEY not in p.read_text(errors="ignore"), p
    for w in (world, world2):
        assert not any(FAKE_KEY.encode() in b for b in w.s3.blobs.values())
    m2 = store2.read_manifest(RUN)
    assert m2.status is JobState.failed and "fleet loop error" in (m2.end_reason or "")


def _result_gets(
    world: World, *, gate: Any = None, fail: Exception | None = None
) -> list[tuple[float, str]]:
    """Every GET of a result archive, as (world time, key); ``gate`` (an Event) holds each GET
    until it is set, ``fail`` makes each one raise."""
    seen: list[tuple[float, str]] = []
    orig = world.s3.get_object

    def get_object(Bucket: str, Key: str) -> Any:
        if Key.endswith("result.tar.gz"):
            seen.append((world.t, Key))
            if fail is not None:
                raise fail
            if gate is not None:
                gate.wait(30)
        return orig(Bucket=Bucket, Key=Key)

    world.s3.get_object = get_object  # type: ignore[method-assign]
    return seen


def test_loop_verifies_a_result_slower_than_a_tick(tmp_path: Path) -> None:
    """A result whose download outlasts a tick's wait keeps one check in flight across ticks
    and is decided when it finishes -- never restarted (and re-downloaded) every tick."""
    import threading

    world = World()
    store, _ = _setup(tmp_path, world)
    gate = threading.Event()
    gets = _result_gets(world, gate=gate)

    def sleep(s: float) -> None:
        world.sleep(s)
        if world.t >= 600.0:
            gate.set()  # R2 answers after ~8 minutes of loop time

    try:
        run_loop(
            RUN, home=store.home, repo=tmp_path / "repo",
            vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
            store=FleetStore(world.r2, RUN), clock=world.clock, sleep=sleep,
            wall=world.loop_wall, max_ticks=400, verify_wait_s=0.01,
        )
    finally:
        gate.set()
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    counts = Counter(k for _, k in gets)
    assert len(counts) == 4 and set(counts.values()) == {1}, counts
    assert min(t for t, _ in gets) < 600.0  # downloads started long before R2 answered


def test_loop_stops_when_a_result_stays_undecided(tmp_path: Path) -> None:
    """A result that cannot be decided here (R2 keeps failing) is a local fault: the run stops
    with the cause once it has been undecided too long, and no machine is blamed for it."""
    world = World()
    store, _ = _setup(tmp_path, world)
    gets = _result_gets(world, fail=OSError("R2 read timed out"))
    _run(world, store, tmp_path, max_ticks=400, undecided_max_s=600.0)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    reason = m.end_reason or ""
    assert reason.startswith("result of t"), reason
    assert "could not be verified for 10m" in reason and "downloading it failed" in reason, reason
    memo = DeadHostMemo.for_home(store.home)
    assert memo.strikes(machine_key("vast", 1001)) == memo.strikes(machine_key("vast", 1002)) == 0
    assert not any(a.outcome == "wrong" for t in _state(store).tasks.values() for a in t.attempts)
    assert m.teardown_status == "succeeded"
    assert gets  # it kept trying: one download per result per tick at most
    per_tick = Counter((t, k) for t, k in gets)
    assert max(per_tick.values()) == 1



def test_loop_verifier_exception_is_a_local_fault(tmp_path: Path) -> None:
    """A verifier that raises says nothing about the machine: no strike, no destroy for it, no
    task burned. The run stops and says why."""
    world = World()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "verify.py").write_text("def check(result_dir):\n    raise ValueError('verifier bug')\n")
    store, _ = _setup(tmp_path, world, verifier="verify.py:check")
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert (m.end_reason or "").startswith("verifier raised: ValueError: verifier bug"), m.end_reason
    memo = DeadHostMemo.for_home(store.home)
    assert memo.strikes(machine_key("vast", 1001)) == memo.strikes(machine_key("vast", 1002)) == 0
    assert not any(a.outcome == "wrong" for t in _state(store).tasks.values() for a in t.attempts)
    assert not any(d["kind"] == "destroy" and (d.get("numbers") or {}).get("strike")
                   for d in _decisions(store))
    assert m.teardown_status == "succeeded"


def test_loop_stop_starts_no_verification(tmp_path: Path) -> None:
    """On a stop the tick spends nothing on results: its destroys go out first."""
    world = World()
    store, _ = _setup(tmp_path, world)
    gets = _result_gets(world)
    orig = world.s3.put_url

    def put_url(url: str, body: Any) -> Any:  # how the workers upload
        out = orig(url, body)
        if "result.json" in url:  # the user cancels as the first result lands
            (store.job_dir(RUN) / STOP_FILE).write_text("{}")
        return out

    world.s3.put_url = put_url  # type: ignore[method-assign]
    _run(world, store, tmp_path)
    m = store.read_manifest(RUN)
    assert m.status is JobState.cancelled
    assert gets == []


@pytest.mark.parametrize("why", ["no offer matches", "every offer is refused"])
def test_loop_ends_when_nothing_can_be_rented(tmp_path: Path, why: str) -> None:
    """R26: a run that can rent nothing does not wait forever: after 30 minutes with no machine
    alive or committed it ends failed, saying so."""
    world = World(offers=[]) if why == "no offer matches" else World()
    if why == "every offer is refused":
        world.refuse_offers = {1, 2, 3, 4}
    store, _ = _setup(tmp_path, world)
    _run(world, store, tmp_path, max_ticks=200)  # 100 minutes of ticks

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert (m.end_reason or "").startswith("no matching offers for 30m ("), m.end_reason
    assert world.ours() == []
    assert m.ended_at is not None
    waited = (m.ended_at - datetime.fromtimestamp(T0, timezone.utc)).total_seconds()
    assert 1800.0 <= waited < 1800.0 + 60.0
    _assert_not_a_dead_loop(m)


@pytest.mark.parametrize("why", ["pid", "spec", "onstart"])
def test_loop_refusal_reads_as_never_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """R27: a loop that refuses to start rents nothing and ends with the backend's
    never-started marker, which the evaluation harness reads as VOID."""
    from lab.backends import fleet as backend

    world = World()
    store, _ = _setup(tmp_path, world)

    def boom(*a: Any, **k: Any) -> Any:
        raise ValueError("onstart is 12,612 bytes, over the 12,000 budget")

    if why == "pid":
        def no_disk(*a: Any, **k: Any) -> Any:
            raise OSError("No space left on device")

        monkeypatch.setattr(JobStore, "write_runtime", no_disk)
    elif why == "spec":
        (store.job_dir(RUN) / SPEC_FILE).unlink()  # and none in R2
    else:
        monkeypatch.setattr(loop_mod, "payload_for", boom)
    _run(world, store, tmp_path, max_ticks=3)

    assert world.calls_named("create_instance") == []
    assert world.calls_named("search_offers") == []
    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert backend.LOOP_NEVER_STARTED.startswith(loop_mod.NEVER_STARTED_PREFIX)
    assert loop_mod.NEVER_STARTED_PREFIX == "fleet loop never started"  # the harness's prefix
    assert (m.end_reason or "").startswith(loop_mod.NEVER_STARTED_PREFIX + ": "), m.end_reason
    assert m.teardown_status == "succeeded"
    if why == "onstart":
        assert "onstart" in (m.end_reason or "") and "12,000" in (m.end_reason or "")


class _DestroyReplyLost(World):
    """A destroy that works, but whose reply never arrives (a read timeout): ``unknown``."""

    def destroy_instance(self, **kw: Any) -> dict[str, Any]:
        super().destroy_instance(**kw)
        raise FakeVastError("Read timed out. (read timeout=45)")


def test_loop_closes_machines_whose_destroy_reply_was_lost(tmp_path: Path) -> None:
    """A machine whose destroy outcome was unknown is closed by the teardown's listings (two
    readable ones without it), with its billing tail: the final spend is not short by it."""
    world = _DestroyReplyLost()
    world.ignore_release = True  # only the loop's destroys end machines
    store, spec = _setup(tmp_path, world)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    st = _state(store)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.teardown_status == "succeeded"
    assert world.ours() == []
    assert st.machines and all(x.ended_at is not None for x in st.machines.values())
    assert m.fleet is not None and m.fleet.machines_live == 0
    tail = spec.billing_tail_s
    expected = sum(
        x.dph * ((x.ended_at - x.rented_at).total_seconds() + tail) / 3600  # type: ignore[operator]
        for x in st.machines.values()
    )
    assert m.fleet.spent_usd == pytest.approx(expected)


def test_loop_r2_client_has_bounded_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow R2 must not stretch a tick past the lease: the loop's client bounds every call."""
    from lab import storage

    seen: dict[str, Any] = {}

    def from_env(cls: Any = None, *, config: Any = None) -> Any:
        seen["config"] = config
        return "store"

    monkeypatch.setattr(storage, "r2_enabled", lambda: True)
    monkeypatch.setattr(storage.R2Store, "from_env", classmethod(from_env))
    assert loop_mod._loop_r2_store() == "store"
    cfg = seen["config"]
    assert cfg.connect_timeout == 10 and cfg.read_timeout == 30
    assert cfg.retries == {"total_max_attempts": 3, "mode": "standard"}  # 2 retries


def test_task_dirs_never_collide() -> None:
    ids = ["a/b", "a_b", "a:b", "..", ".", "", "a b", "t1", "alpha=0.5,seed=3"]
    dirs = [loop_mod._safe_dir(i) for i in ids]
    assert len(set(dirs)) == len(ids), dirs
    assert loop_mod._safe_dir("t1") == "t1"  # a safe id is its own dir name
    assert loop_mod._safe_dir("alpha=0.5,seed=3") == "alpha=0.5,seed=3"
    assert all("/" not in d and d not in ("", ".", "..") for d in dirs)


def test_loop_keeps_a_verified_output_whose_move_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A verified result whose move into tasks/ fails is kept and moved later -- never deleted
    as if it had been moved (it is the only local copy)."""
    world = World()
    store, _ = _setup(tmp_path, world, n_tasks=2, machines=1)
    import shutil

    real_rename, real_move = os.rename, shutil.move
    failures = {"left": 2}

    def failing(real: Any) -> Any:
        def call(src: Any, dst: Any, *a: Any) -> Any:
            if failures["left"] > 0 and TASKS_DIR in Path(str(dst)).parts:
                failures["left"] -= 1
                raise OSError("disk hiccup")
            return real(src, dst, *a)
        return call

    monkeypatch.setattr(os, "rename", failing(real_rename))  # every way a move can go
    monkeypatch.setattr(shutil, "move", failing(real_move))
    _run(world, store, tmp_path)
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert failures["left"] == 0  # the moves did fail ...
    for i in range(2):  # ... and the outputs still arrived
        assert (store.job_dir(RUN) / TASKS_DIR / f"t{i}" / "out.txt").exists()


def test_result_download_is_streamed_and_capped(tmp_path: Path) -> None:
    from lab.storage import ObjectTooLarge

    s3 = FakeS3()
    r2 = R2Store("https://r2.fake.test", "bkt", client=s3)
    s3.blobs["big"] = os.urandom(3 << 20)
    assert r2.get_to_file("big", tmp_path / "a" / "big") == 3 << 20
    assert (tmp_path / "a" / "big").read_bytes() == s3.blobs["big"]
    with pytest.raises(ObjectTooLarge):
        r2.get_to_file("big", tmp_path / "b" / "big", max_bytes=1 << 20)
    assert not (tmp_path / "b" / "big").exists()  # no partial file left behind
    assert r2.get_to_file("missing", tmp_path / "c") is None


def test_loop_rejects_an_oversized_result_archive(tmp_path: Path) -> None:
    """An archive far bigger than the files its record lists is not downloaded whole: the
    download stops at the cap and the result is wrong (the machine is struck)."""
    world = World()
    world.bloat = {"m01"}
    store, _ = _setup(tmp_path, world)
    _run(world, store, tmp_path)
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert DeadHostMemo.for_home(store.home).strikes(machine_key("vast", 1001)) == 1
    assert any("larger than" in d["reason"] for d in _decisions(store))


# ------------------------------------------------------------------------- fix round 2 (6b)


@pytest.mark.parametrize(("body", "type_name"), [
    ("    ok = result_dir.exists()\n", "NoneType"),  # a missing ``return``
    ("    return 'yes'\n", "str"),
    ("    return 1\n", "int"),
], ids=["None", "str", "int"])
def test_loop_verifier_must_answer_true_or_false(
    tmp_path: Path, body: str, type_name: str
) -> None:
    """Only ``True`` and ``False`` are answers. Anything else (a forgotten ``return`` above all)
    is the verifier's fault, not the machine's: no strike, and the run stops saying so."""
    world = World()
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "verify.py").write_text("def check(result_dir):\n" + body)
    store, _ = _setup(tmp_path, world, verifier="verify.py:check")
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert (m.end_reason or "").startswith(
        f"verifier returned {type_name}, not a bool"), m.end_reason
    memo = DeadHostMemo.for_home(store.home)
    assert memo.strikes(machine_key("vast", 1001)) == memo.strikes(machine_key("vast", 1002)) == 0
    assert not any(a.outcome == "wrong" for t in _state(store).tasks.values() for a in t.attempts)
    assert m.teardown_status == "succeeded"


def test_loop_main_logs_a_crash_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Whatever escapes the loop (even out of its own error handling) is logged through the
    redactor and ends the process non-zero -- never printed raw by Python."""
    import signal

    msg = f"Max retries exceeded with url: /api/v1/instances/?limit=25&api_key={FAKE_KEY}"

    def crash(run_id: str, **kw: Any) -> None:
        try:
            raise ConnectionError(msg)
        except ConnectionError:
            raise RuntimeError(f"teardown failed too: {msg}")  # noqa: B904 — chained implicitly

    monkeypatch.setattr(loop_mod, "run_loop", crash)
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    monkeypatch.setattr(loop_mod, "_loop_r2_store",
                        lambda *_: R2Store("https://r2.fake.test", "bkt", client=FakeS3()))
    monkeypatch.setattr(loop_mod, "_loop_vast_client", lambda: FakeVast())
    monkeypatch.setenv(loop_mod.HOME_ENV, str(tmp_path / "runs"))
    monkeypatch.chdir(tmp_path)
    assert loop_mod.main([RUN]) != 0
    err = capsys.readouterr().err
    assert "fleet loop crashed" in err and "Traceback" in err and "api_key" in err
    assert "ConnectionError" in err  # the chained cause is logged too ...
    assert FAKE_KEY not in err  # ... and redacted


def test_loop_keeps_a_check_through_a_result_read_blip(tmp_path: Path) -> None:
    """A result JSON that cannot be read for a tick is no news: the check in flight is kept (one
    download per result) and so is its undecided clock."""
    import threading

    world = World()
    store, _ = _setup(tmp_path, world)
    gate = threading.Event()
    gets = _result_gets(world, gate=gate)
    blip: dict[str, Any] = {"at": None, "failed": 0}
    inner = world.s3.get_object

    def get_object(Bucket: str, Key: str) -> Any:
        if Key.endswith("result.json") and gets and world.t > gets[0][0]:
            if blip["at"] is None:
                blip["at"] = world.t
            if blip["at"] == world.t:  # every result read fails for one tick
                blip["failed"] += 1
                raise OSError("R2 read timed out (3 attempts)")
        return inner(Bucket=Bucket, Key=Key)

    world.s3.get_object = get_object  # type: ignore[method-assign]

    def sleep(s: float) -> None:
        world.sleep(s)
        if world.t >= 600.0:
            gate.set()

    try:
        run_loop(
            RUN, home=store.home, repo=tmp_path / "repo",
            vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
            store=FleetStore(world.r2, RUN), clock=world.clock, sleep=sleep,
            wall=world.loop_wall, max_ticks=400, verify_wait_s=0.01,
        )
    finally:
        gate.set()
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert blip["failed"] > 0
    counts = Counter(k for _, k in gets)
    assert len(counts) == 4 and set(counts.values()) == {1}, counts


def test_loop_a_slow_check_does_not_hold_every_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tick waits only for the checks it started itself: one slow result does not make every
    later tick wait out the whole verification budget."""
    import threading
    import time

    world = World()
    store, _ = _setup(tmp_path, world)
    gate = threading.Event()
    inner = world.s3.get_object

    def get_object(Bucket: str, Key: str) -> Any:
        if Key.endswith("/t0/1/result.tar.gz"):
            gate.wait(30)  # t0's download is slow
        return inner(Bucket=Bucket, Key=Key)

    world.s3.get_object = get_object  # type: ignore[method-assign]
    waits: list[float] = []
    real = loop_mod.FleetLoop._run_checks

    def timed(self: Any, queue: Any) -> None:
        t = time.monotonic()
        real(self, queue)
        waits.append(time.monotonic() - t)

    monkeypatch.setattr(loop_mod.FleetLoop, "_run_checks", timed)

    def sleep(s: float) -> None:
        world.sleep(s)
        if world.t >= 900.0:
            gate.set()

    try:
        run_loop(
            RUN, home=store.home, repo=tmp_path / "repo",
            vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
            store=FleetStore(world.r2, RUN), clock=world.clock, sleep=sleep,
            wall=world.loop_wall, max_ticks=400, verify_wait_s=0.25,
        )
    finally:
        gate.set()
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    held = [w for w in waits if w >= 0.2]
    assert len(held) <= 2, (len(held), len(waits))  # only the tick(s) that started t0's check


def test_unserved_cause_is_cleared_when_a_machine_is_alive(tmp_path: Path) -> None:
    """R26's cause belongs to the current stretch without a machine: one from before a machine
    was alive must not be reported for a later stretch."""
    world = World()
    store, _ = _setup(tmp_path, world)
    _run(world, store, tmp_path, max_ticks=3)  # machines rented and alive
    loop = loop_mod.FleetLoop(
        RUN, home=store.home, repo=tmp_path / "repo",
        vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
        store=FleetStore(world.r2, RUN), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, memo=None, max_ticks=None,
    )
    loop.spec = loop._load_spec()
    loop.state = loop._load_state()
    assert any(mc.ended_at is None for mc in loop.state.machines.values())
    loop._unserved_since, loop._unserved_cause = 0.0, "every offer tried was refused (old)"
    assert loop._unserved_stop() is None
    assert loop._unserved_since is None and loop._unserved_cause == ""


def test_loop_moves_an_output_stranded_by_a_failed_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """When the swap into tasks/ fails and so does the move back, the output is in the hidden
    incoming dir: the log says so, and the next tick moves it from there -- not from a staging
    path that no longer exists."""
    import shutil

    world = World()
    store, _ = _setup(tmp_path, world, n_tasks=1, machines=1)
    real_rename, real_move = os.rename, shutil.move
    failed = {"rename": 0, "back": 0}

    def rename(src: Any, dst: Any, *a: Any) -> Any:
        if ".incoming-" in str(src) and not failed["rename"]:
            failed["rename"] += 1
            raise OSError("disk hiccup")
        return real_rename(src, dst, *a)

    def move(src: Any, dst: Any, *a: Any) -> Any:
        if ".incoming-" in str(src) and ".staging" in str(dst) and not failed["back"]:
            failed["back"] += 1
            raise OSError("disk hiccup again")
        return real_move(src, dst, *a)

    monkeypatch.setattr(os, "rename", rename)
    monkeypatch.setattr(shutil, "move", move)
    _run(world, store, tmp_path)
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert failed == {"rename": 1, "back": 1}
    tasks = store.job_dir(RUN) / TASKS_DIR
    assert (tasks / "t0" / "out.txt").exists()
    assert not [p for p in tasks.iterdir() if p.name.startswith(".")]  # nothing left hidden
    err = capsys.readouterr().err
    assert ".t0.incoming-" in err  # the log named where the output really was


# ------------------------------------------------------------------- hand-off ticks (R38, Task 12)
#: The real worker's assignment reads (``lab.fleet.worker``): with no task, and while one runs.
IDLE_POLL_S, BUSY_POLL_S = 2.0, 10.0


def _handoff_world(**kw: Any) -> World:
    """Workers that look at the world every simulated second and read their assignment at the
    real worker's cadence; ~2.3-minute tasks (a 4090's in the evaluation workload)."""
    world = World(**{"task_s": 137.0, **kw})
    world.step_s = 1.0
    world.idle_poll_s, world.busy_poll_s = IDLE_POLL_S, BUSY_POLL_S
    return world


def _spy_handoffs(
    monkeypatch: pytest.MonkeyPatch, world: World, *, takes_s: float = 0.0
) -> list[dict[str, Any]]:
    """Every hand-off tick: when it started and ended, the Vast calls it made, and whether it
    was a retry for a status that still lagged (no new result). ``takes_s``: simulated time
    each one takes."""
    seen: list[dict[str, Any]] = []
    real = loop_mod.FleetLoop._handoff_tick

    def spy(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> Any:
        rec = {"t": world.t, "calls": len(world.calls), "retry": bool(self._handoff_keys)}
        try:
            return real(self, *a, **kw)
        finally:
            world.t += takes_s
            rec["calls"] = len(world.calls) - rec["calls"]
            rec["end"] = world.t
            seen.append(rec)

    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", spy)
    return seen


def _spy_ticks(monkeypatch: pytest.MonkeyPatch, world: World) -> list[float]:
    """When each scheduled tick started."""
    starts: list[float] = []
    real = loop_mod.FleetLoop._tick

    def spy(self: loop_mod.FleetLoop, stop: Any) -> None:
        starts.append(world.t)
        real(self, stop)

    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", spy)
    return starts


def test_handoff_tick_assigns_next_task_within_seconds(tmp_path: Path) -> None:
    """The measured idle gap (smoke-fixed.md: 9-33 s, mean 21 s) came from the loop noticing a
    result only on its 30 s tick, plus the worker's 10 s poll. With hand-off ticks, a result is
    seen within ``RESULT_POLL_S`` and the machine's next task goes out at once; the idle worker
    reads it within its 2 s idle poll. Simulated, same workload, with and without."""
    gaps: dict[str, list[float]] = {}
    for name, poll, idle in (("before", None, BUSY_POLL_S),
                             ("after", loop_mod.RESULT_POLL_S, IDLE_POLL_S)):
        home = tmp_path / name
        home.mkdir()
        world = _handoff_world()
        world.idle_poll_s = idle
        store, _ = _setup(home, world, n_tasks=12, machines=2)
        _run(world, store, home, result_poll_s=poll)
        m = store.read_manifest(RUN)
        assert m.status is JobState.succeeded, m.end_reason
        assert m.teardown_status == "succeeded"
        gaps[name] = [start - put for _, put, start in world.gaps]
        assert len(gaps[name]) == 10  # every task after each machine's first
        if name == "after":
            handoff = [d for d in _decisions(store) if d.get("tick") == "handoff"]
            assert [d["kind"] for d in handoff].count("assign") >= 8, handoff
            assert all(set(d) == {"at", "kind", "target", "reason", "numbers", "tick"}
                       for d in handoff)
            scheduled = [d for d in _decisions(store) if "tick" not in d]
            assert scheduled  # a scheduled tick's lines are unchanged: no "tick" key
            s = fe.summarize_run(fe.load_run(store.job_dir(RUN)))  # the eval still reads it
            assert s["problems"] == [] or not any("decisions" in p for p in s["problems"])
    after, before = gaps["after"], gaps["before"]
    # result PUT -> seen (<= one poll) -> handed off (the tick's work: no simulated time here)
    # -> read by the idle worker (<= one idle poll), on a 1 s simulation step
    bound = loop_mod.RESULT_POLL_S + IDLE_POLL_S + world.step_s
    assert max(after) <= bound, after
    mean_after, mean_before = sum(after) / len(after), sum(before) / len(before)
    assert mean_before >= 12.0, before  # the old shape: half a tick plus half a busy poll
    assert mean_after <= mean_before / 3, (mean_after, mean_before)


def test_booted_machine_gets_its_first_task_within_seconds(tmp_path: Path) -> None:
    """Every machine of every live run so far was first seen ready on a scheduled tick (all
    110 first assignments over Vast, RunPod and Salad were made on one), so each waited half a
    tick on average, up to a whole one, between booting and its first task. The result poll now also reads the status of each
    machine still booting, and one that reads ready gets its first task from a hand-off tick
    within ``RESULT_POLL_S`` -- with the same machines, boot and tasks, and without it."""
    first: dict[str, list[float]] = {}
    for name, poll in (("before", None), ("after", loop_mod.RESULT_POLL_S)):
        home = tmp_path / name
        home.mkdir()
        world = _handoff_world(boot_s=47.0)
        store, _ = _setup(home, world, n_tasks=4, machines=2)
        _run(world, store, home, result_poll_s=poll, max_ticks=6)
        st = _state(store)
        rented = {k: m.rented_at for k, m in st.machines.items()}
        assigns = [d for d in _decisions(store) if d["kind"] == "assign"]
        got: dict[str, float] = {}
        for d in assigns:
            k = d["target"]
            if k not in got:
                got[k] = (datetime.fromisoformat(d["at"]) - rented[k]).total_seconds()
                if name == "after":
                    assert d.get("tick") == "handoff", d
        assert set(got) == set(rented) == {"m01", "m02"}
        for k, m in st.machines.items():
            assert m.ready_at is not None
            assert (m.ready_at - m.rented_at).total_seconds() == pytest.approx(got[k])
        first[name] = sorted(got.values())
    assert first["before"] == [60.0, 60.0]  # booted at 47 s, seen on the 60 s tick
    bound = 47.0 + loop_mod.RESULT_POLL_S + 1.0  # boot, one poll, a simulated step
    assert all(47.0 <= t <= bound for t in first["after"]), first


def test_a_booted_machine_logs_where_its_boot_went(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """When a machine is first seen ready, the loop logs -- once -- its rent to ready and, from
    its worker's boot timeline (``MachineStatus.boot``), the container's start, the worker's
    and each boot stage's end, in seconds after the rent. A worker that sends none (an older
    one) gets the first part only."""
    world = _handoff_world(boot_s=47.0)
    t_rent = world.true_wall()
    world.boot_timeline = {"container_start": t_rent + 12.0, "worker_start": t_rent + 20.0,
                           "gpu": 0.5, "assignment": 0.9, "bundle": 1.4, "uv": 4.0,
                           "synced": 26.0}
    store, _ = _setup(tmp_path, world, n_tasks=4, machines=1)
    _run(world, store, tmp_path, max_ticks=4)
    lines = [ln for ln in capsys.readouterr().err.splitlines() if "boot of m01" in ln]
    assert len(lines) == 1, lines
    assert ("seen ready 50 s after its rent: container start +12 s, worker start +20 s, "
            "gpu +20 s, assignment +21 s, bundle +21 s, uv +24 s, synced +46 s") in lines[0]
    world2 = _handoff_world(boot_s=47.0)
    store2, _ = _setup(tmp_path / "old", world2, n_tasks=4, machines=1)
    _run(world2, store2, tmp_path / "old", max_ticks=4)
    lines = [ln for ln in capsys.readouterr().err.splitlines() if "boot of m01" in ln]
    assert len(lines) == 1 and lines[0].endswith("seen ready 50 s after its rent"), lines


def test_a_malformed_status_is_logged_once_per_machine(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review M-5: a status the loop cannot parse (a worker newer or older than the loop, or a
    damaged object) reads as no status -- as before -- but is now said in the loop's log, once
    per machine and error, not only in a note the ledger keeps for failed calls."""
    world = World()
    store, _ = _setup(tmp_path, world, n_tasks=2, machines=2)
    real_put = world.s3.put_url

    def put_url(url: str, data: bytes) -> Any:
        if "/m01/status.json" in url:  # m01's worker writes a phase this loop does not know
            data = json.dumps({**json.loads(data), "phase": "warming"}).encode()
        return real_put(url, data)

    world.s3.put_url = put_url  # type: ignore[method-assign]
    _run(world, store, tmp_path, max_ticks=8)
    err = capsys.readouterr().err
    bad = [ln for ln in err.splitlines() if "status of m01 malformed" in ln]
    assert len(bad) == 1, bad
    assert "warming" in bad[0] or "phase" in bad[0]
    assert not [ln for ln in err.splitlines() if "status of m02 malformed" in ln]


def test_handoff_tick_makes_no_vast_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hand-off tick reads R2 only: no listing, no offer search, no create, no destroy."""
    world = _handoff_world()
    store, _ = _setup(tmp_path, world, n_tasks=10, machines=2)
    seen = _spy_handoffs(monkeypatch, world)
    _run(world, store, tmp_path)
    assert store.read_manifest(RUN).status is JobState.succeeded
    assert len(seen) >= 3, seen  # the two boxes deliver in step: one hand-off serves both
    assert [h["calls"] for h in seen] == [0] * len(seen)
    assert world.calls  # the scheduled ticks did call Vast: the counter works
    assigned = [d for d in _decisions(store) if d.get("tick") == "handoff"
                and d["kind"] == "assign"]
    assert len(assigned) >= 6, assigned


def test_handoff_tick_never_rents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hand-off tick decides with the offers the last scheduled tick holds (no search of its
    own; no listing was read, so nothing ends on absence) -- while that cache is fresh: with no
    work pending it is not refreshed, and once it is older than ``OFFER_REFRESH_S + tick_s``
    the hand-off decides with none -- and carries out only what needs no
    Vast call -- assignments, extends, releases. A Rent, a Destroy or a StopAll is left to the
    scheduled tick, even when the decision core returns one: here one of each is injected into
    every hand-off tick's decisions."""
    world = _handoff_world()
    store, _ = _setup(tmp_path, world, n_tasks=10, machines=2)
    handing_off = [False]
    offers_seen: list[Any] = []
    cached: list[Any] = []
    real_decide = loop_mod.decide

    def spy_decide(sp: FleetSpec, st: FleetState, offers: Any, now: datetime, **kw: Any) -> Any:
        actions = list(real_decide(sp, st, offers, now, **kw))
        if offers:
            cached[:] = offers
        if handing_off[0]:
            pending = any(t.state is TaskState.pending for t in st.tasks.values())
            offers_seen.append(
                (list(offers) if offers is not None else None, list(cached), pending))
            live = sorted(k for k, m in st.machines.items()
                          if m.ended_at is None and m.instance_id is not None)
            actions += [Destroy(live[0], reason="injected destroy"),
                        Rent(cached[0], slice_usd=0.05, reason="injected rent")]
        return actions

    real_tick = loop_mod.FleetLoop._handoff_tick

    vast_calls_in_handoffs: list[int] = []

    def spy_tick(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> Any:
        handing_off[0] = True
        before = len(world.calls)
        try:
            return real_tick(self, *a, **kw)
        finally:
            handing_off[0] = False
            vast_calls_in_handoffs.append(len(world.calls) - before)

    monkeypatch.setattr(loop_mod, "decide", spy_decide)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", spy_tick)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    # the cache, as the scheduled tick before it left it (fixed mode searches once per refresh,
    # while work is pending); after the last task is handed out it ages out
    assert [p for _, _, p in offers_seen].count(True) >= 2
    assert all(o == c for o, c, p in offers_seen if p), offers_seen
    assert all(o is None or o == c for o, c, _ in offers_seen)
    assert vast_calls_in_handoffs == [0] * len(vast_calls_in_handoffs)  # no search, no call
    handoff = [d for d in _decisions(store) if d.get("tick") == "handoff"]
    assert {d["kind"] for d in handoff} <= {"assign", "extend", "release", "skip"}, handoff
    assert any(d["kind"] == "assign" for d in handoff)
    assert not any("injected" in d["reason"] for d in _decisions(store))
    assert len(world.calls_named("create_instance")) == 2  # the scheduled ticks' fleet of two
    stops = [d for d in _decisions(store) if d["kind"] == "stop_all"]
    assert stops and all("tick" not in d for d in stops)  # the run is ended by a scheduled tick


def test_scheduled_tick_not_starved_by_handoffs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Short tasks on four machines: nearly every poll finds a new result, so hand-off ticks run
    back to back, and each is made to take 3 s. The scheduled tick (listing, offer refresh)
    still comes every ``tick_s``, late by at most one hand-off tick's duration; hand-off ticks
    start at least ``RESULT_POLL_S`` apart."""
    world = _handoff_world(task_s=4.0)
    store, spec = _setup(tmp_path, world, n_tasks=120, machines=4)
    seen = _spy_handoffs(monkeypatch, world, takes_s=3.0)
    starts = _spy_ticks(monkeypatch, world)
    _run(world, store, tmp_path)
    assert store.read_manifest(RUN).status is JobState.succeeded
    assert len(starts) >= 6
    for a, b in zip(starts, starts[1:]):
        assert spec.tick_s - 1e-6 <= b - a <= spec.tick_s + 3.0 + 1e-6, starts
    busy = [(a, b) for a, b in zip(starts, starts[1:]) if b > 90.0]  # boxes up and working
    assert busy and all(sum(1 for h in seen if a < h["t"] < b) >= 3 for a, b in busy), (
        starts, [h["t"] for h in seen])
    hs = [h["t"] for h in seen]
    assert all(b - a >= loop_mod.RESULT_POLL_S - 1e-6 for a, b in zip(hs, hs[1:])), hs


def test_handoff_retries_a_status_that_lags_its_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker PUTs its "idle" status just after the result JSON; a hand-off tick that reads
    the status in between sees "uploading", which the decision core does not hand a task to.
    The machine is then retried on the next poll, not left to the scheduled tick."""
    world = _handoff_world()
    world.status_lag_s = 3.0
    store, _ = _setup(tmp_path, world, n_tasks=12, machines=2)
    seen = _spy_handoffs(monkeypatch, world)
    _run(world, store, tmp_path)
    assert store.read_manifest(RUN).status is JobState.succeeded
    assert any(h["retry"] for h in seen), seen
    gaps = [start - put for _, put, start in world.gaps]
    assert len(gaps) == 10
    # seen (<= one poll), status still "uploading", retried (one more poll), read (idle poll)
    assert max(gaps) <= 2 * loop_mod.RESULT_POLL_S + IDLE_POLL_S + world.step_s, gaps


def test_handoff_status_read_is_not_evidence_for_the_scheduled_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``decide`` destroys a silent machine only when status reads work *this tick*
    (``MachineRecord.status_read_at`` within ``tick_s``). A hand-off tick reads a few statuses
    between scheduled ticks; it must not answer that question for the next scheduled tick, so
    it leaves ``status_read_at`` as the scheduled tick set it."""
    world = _handoff_world()
    store, _ = _setup(tmp_path, world, n_tasks=10, machines=2)
    checked: list[bool] = []
    real = loop_mod.FleetLoop._handoff_tick

    def spy(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> Any:
        before = {k: m.status_read_at for k, m in self.state.machines.items()}
        try:
            return real(self, *a, **kw)
        finally:
            checked.append(all(self.state.machines[k].status_read_at == at
                               for k, at in before.items()))

    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", spy)
    _run(world, store, tmp_path)
    assert store.read_manifest(RUN).status is JobState.succeeded
    assert checked and all(checked)


def test_r2_read_rate_bounded(tmp_path: Path) -> None:
    """The R2 cost of hand-off ticks, stated and bounded. N = 20 machines busy on ~2.3-minute
    tasks (R ~ 8.6 results a minute), tick_s = 30 s, RESULT_POLL_S = 5 s. The loop's GETs a
    minute:

    * result JSONs: 2 scheduled ticks x N + 10 polls (5 between two ticks) x <= N in flight
      = <= 240 (before: 40);
    * statuses: 2 scheduled ticks x N, plus one per result in its hand-off tick = 40 + R;
    * archives: one per result, its check (as before) = R;

    so <= 280 + 2R, ~300 a minute (~5 a second), against 80 + R before. PUTs: the scheduled
    ticks' 2 x (N assignments + state + decisions) = 44 a minute as before, plus one
    assignment per result handed off (and per extend or release) -- a hand-off tick leaves the
    R2 mirrors of the state and decisions to the scheduled tick."""
    n = 20
    world = _handoff_world(offers=[_offer(i) for i in range(1, n + 5)])
    # 120-158 s a task (mean ~139 s): the boxes drift apart, as real ones do
    world.task_s_by_key = {f"m{i + 1:02d}": 120.0 + 2 * i for i in range(n)}
    store, spec = _setup(tmp_path, world, n_tasks=400, machines=n, budget=50.0)
    gets: list[tuple[float, str]] = []
    puts: list[tuple[float, str]] = []
    real_get, real_put = world.s3.get_object, world.s3.put_object

    def get_object(Bucket: str, Key: str) -> Any:
        gets.append((world.t, Key))
        return real_get(Bucket=Bucket, Key=Key)

    def put_object(Bucket: str, Key: str, Body: Any) -> None:
        puts.append((world.t, Key))
        real_put(Bucket=Bucket, Key=Key, Body=Body)

    world.s3.get_object = get_object  # type: ignore[method-assign]
    world.s3.put_object = put_object  # type: ignore[method-assign]
    _run(world, store, tmp_path, max_ticks=24)  # 12 minutes
    assert store.read_manifest(RUN).status is JobState.running  # still working: steady state

    lo, hi = 240.0, 720.0  # minutes 4-11: every box up and busy
    minutes = (hi - lo) / 60
    r = sum(1 for t in world.deliveries if lo <= t < hi)
    assert r >= 50
    got = [k for t, k in gets if lo <= t < hi]
    per_min = 60 / spec.tick_s
    polls = spec.tick_s / loop_mod.RESULT_POLL_S - 1
    # a result that landed just before the window may be handed off and checked inside it
    edge = n
    result_jsons = sum(k.endswith("/result.json") for k in got)
    statuses = sum(k.endswith("/status.json") for k in got)
    assert result_jsons <= minutes * per_min * (2 + polls) * n  # 240 a minute
    assert statuses <= minutes * per_min * n + r + edge  # 40 a minute + one per result
    assert len(got) <= minutes * per_min * (2 + polls) * n + minutes * per_min * n + 2 * r + 2 * edge
    sent = [k for t, k in puts if lo <= t < hi]
    assert len(sent) <= minutes * per_min * (n + 2) + r + edge


def test_handoff_check_wait_ends_when_the_scheduled_tick_is_due(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-off tick verifies with the same bounded checks, but waits for them only until the
    scheduled tick is due -- a slow check goes on in its thread -- so a verifier can never hold
    the scheduled tick (its listing, its destroys) back by the 60 s check budget."""
    world = _handoff_world()
    store, spec = _setup(tmp_path, world, n_tasks=10, machines=2)
    starts = _spy_ticks(monkeypatch, world)
    seen = _spy_handoffs(monkeypatch, world)
    waits: list[tuple[float, float]] = []
    real = loop_mod.FleetLoop._run_checks

    def spy(self: loop_mod.FleetLoop, queue: Any) -> None:
        waits.append((world.t, self._verify_wait()))
        real(self, queue)

    monkeypatch.setattr(loop_mod.FleetLoop, "_run_checks", spy)
    _run(world, store, tmp_path)
    assert store.read_manifest(RUN).status is JobState.succeeded
    budget = min(loop_mod.VERIFY_BUDGET_MAX_S, spec.lease_s / 5)
    assert budget > spec.tick_s  # else the cap could never bind
    handoff_at = {h["t"] for h in seen}
    assert handoff_at
    checked = 0
    for t, wait in waits:
        if t not in handoff_at:
            assert wait == budget  # a scheduled tick: the full budget, as before
            continue
        due = next(s for s in starts if s > t)  # the scheduled tick this hand-off preceded
        assert 0 < wait <= due - t + 1e-6, (t, wait, due)
        checked += 1
    assert checked


def _slow_r2(world: World, result_s: float, status_s: float) -> None:
    """Every result-JSON read takes ``result_s`` and every status read ``status_s`` simulated
    seconds (a slow R2)."""
    real_get = world.s3.get_object

    def get_object(Bucket: str, Key: str) -> Any:
        if Key.endswith("/result.json"):
            world.t += result_s
        elif Key.endswith("/status.json"):
            world.t += status_s
        return real_get(Bucket=Bucket, Key=Key)

    world.s3.get_object = get_object  # type: ignore[method-assign]


@pytest.mark.parametrize(("result_s", "status_s", "n", "spread"), [
    # the scheduled tick's own reads take 10 s; a poll over 20 attempts in flight takes 5 s,
    # so the interval's second poll would run on past the scheduled tick
    (0.25, 0.25, 20, True),
    # 8 machines in lockstep: a hand-off tick reads 8 statuses, 16 s, from 21 s into the
    # interval -- it would run on past the scheduled tick
    (0.0, 2.0, 8, False),
])
def test_scheduled_tick_not_starved_by_slow_r2_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result_s: float, status_s: float, n: int,
    spread: bool,
) -> None:
    """A slow R2. The poll stops reading once the scheduled tick is due, no hand-off tick
    starts then, and a hand-off tick reads statuses only until then: the scheduled tick (the
    listing, the deadline, dead-launch and silent destroys) comes every ``tick_s``, late by at
    most the one read that was in flight when it fell due. (At 0.5 s a read with 20 machines,
    the bounded poll never gets far enough for a hand-off at all: the loop is back to
    scheduled ticks only.)"""
    read_s = max(result_s, status_s)
    world = _handoff_world(offers=[_offer(i) for i in range(1, n + 5)])
    if spread:
        world.task_s_by_key = {f"m{i + 1:02d}": 120.0 + 2 * i for i in range(n)}
    store, spec = _setup(tmp_path, world, n_tasks=400, machines=n, budget=50.0)
    _slow_r2(world, result_s, status_s)
    starts = _spy_ticks(monkeypatch, world)
    started_before_due: list[float] = []
    real = loop_mod.FleetLoop._handoff_tick

    def spy(self: loop_mod.FleetLoop, fresh: Any, due: float) -> None:
        started_before_due.append(due - world.t)
        real(self, fresh, due)

    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", spy)
    _run(world, store, tmp_path, max_ticks=24)
    assert store.read_manifest(RUN).status is JobState.running  # still working: steady state
    assert len(starts) == 24
    for a, b in zip(starts, starts[1:]):
        assert spec.tick_s - 1e-6 <= b - a <= spec.tick_s + read_s + 1e-6, (a, b, starts)
    assert len(started_before_due) >= 3  # hand-off ticks still run
    assert all(x > 0 for x in started_before_due), started_before_due


def test_handoff_tick_is_not_an_observation_for_the_loop_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Time the loop is away (beyond LOOP_GAP_ALLOWANCE_TICKS ticks between two observations) is
    credited to every silence, lease and boot clock. A hand-off tick reads a few machines'
    statuses, not all, so it must not become the observation that credit is measured from:
    a machine it did not read would lose up to a tick of credit after an absence. Here the
    laptop sleeps 90 s right after a hand-off tick that did not read m02, and m02's status read
    then fails: its quiet time at that scheduled tick is the allowance, as with no hand-off."""
    world = _handoff_world()
    world.task_s_by_key = {"m01": 37.0, "m02": 5000.0}  # m01 hands off often, m02 never
    store, spec = _setup(tmp_path, world, n_tasks=40, machines=2)
    fail = {"key": ""}
    read: list[str] = []
    real_status = loop_mod.FleetLoop._read_status

    def read_status(self: loop_mod.FleetLoop, key: str, **kw: Any) -> Any:
        read.append(key)
        return None if key == fail["key"] else real_status(self, key, **kw)

    unchanged: list[bool] = []
    away: dict[str, Any] = {}
    real_handoff = loop_mod.FleetLoop._handoff_tick

    def handoff(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> None:
        before, n = self.state.observed_at, len(read)
        real_handoff(self, *a, **kw)
        unchanged.append(self.state.observed_at == before)
        m02 = self.state.machines.get("m02")
        if (not away and world.t >= 200.0 and m02 is not None and m02.ready_at is not None
                and "m02" not in read[n:]):
            away["at"] = world.t
            world.sleep(90.0)  # the laptop sleeps; the machines go on
            fail["key"] = "m02"

    real_tick = loop_mod.FleetLoop._tick

    def tick(self: loop_mod.FleetLoop, stop: Any) -> None:
        prev = self.state.observed_at
        real_tick(self, stop)
        if fail["key"]:
            fail["key"] = ""
            now = self.state.observed_at
            assert prev is not None and now is not None
            away["absent_s"] = (now - prev).total_seconds()
            heard = self.state.machines["m02"].heard_at
            assert heard is not None
            away["quiet_s"] = (now - heard).total_seconds()

    monkeypatch.setattr(loop_mod.FleetLoop, "_read_status", read_status)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", handoff)
    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", tick)
    _run(world, store, tmp_path, max_ticks=20)
    assert unchanged and all(unchanged)
    assert "quiet_s" in away, away
    allowance = LOOP_GAP_ALLOWANCE_TICKS * spec.tick_s
    assert away["absent_s"] > allowance + spec.tick_s  # a gap of over a tick was credited
    assert away["quiet_s"] == pytest.approx(allowance, abs=1e-6), away


def test_handoff_tick_never_shifts_the_clocks_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-off tick leaves ``observed_at`` as it was, so it must never credit a loop gap
    itself: the next scheduled tick would credit the same absence again, and a boot clock adds
    its credit up. After two scheduled ticks fail, the state's last observation is over
    LOOP_GAP_ALLOWANCE_TICKS old: a hand-off tick then does nothing, and the next scheduled
    tick credits the absence once."""
    world = _handoff_world(task_s=4.0)
    store, spec = _setup(tmp_path, world, n_tasks=200, machines=4)
    allowance = LOOP_GAP_ALLOWANCE_TICKS * spec.tick_s
    n_ticks = [0]
    real_tick = loop_mod.FleetLoop._tick

    def tick(self: loop_mod.FleetLoop, stop: Any) -> None:
        n_ticks[0] += 1
        if n_ticks[0] in (7, 8):  # t = 180 s and 210 s: the boxes are up and working
            raise RuntimeError("injected tick failure")
        real_tick(self, stop)

    handing = [False]
    entered: list[tuple[float, int]] = []  # (age of the last observation, folds it made)
    folds: list[float] = []  # each hand-off fold: age of the last observation past the allowance
    real_apply = loop_mod.apply_observation

    def apply(state: FleetState, obs: Any, sp: FleetSpec, now: datetime) -> FleetState:
        if handing[0]:
            assert state.observed_at is not None
            folds.append((now - state.observed_at).total_seconds() - allowance)
        return real_apply(state, obs, sp, now)

    real_handoff = loop_mod.FleetLoop._handoff_tick

    def handoff(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> None:
        assert self.state.observed_at is not None
        age, n = (self.now() - self.state.observed_at).total_seconds(), len(folds)
        handing[0] = True
        try:
            real_handoff(self, *a, **kw)
        finally:
            handing[0] = False
            entered.append((age, len(folds) - n))

    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", tick)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", handoff)
    monkeypatch.setattr(loop_mod, "apply_observation", apply)
    _run(world, store, tmp_path)
    assert store.read_manifest(RUN).status is JobState.succeeded
    assert folds and all(f <= 1e-6 for f in folds), folds  # no hand-off fold credits a gap
    stale = [(age, f) for age, f in entered if age > allowance]
    assert stale and all(f == 0 for _, f in stale), entered  # ... it skips the tick instead


def test_handoff_extend_rewrites_the_assignment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An Extend decided on a hand-off tick moves the machine's deadline in the state and is
    written to that machine's assignment at once, so its watchdog keeps it running to the new
    deadline (else it would end itself at the old one before the next scheduled tick). m01's
    short tasks make nearly every decision a hand-off tick's; m02 and m03 are busy on one long
    task each, so nothing but the extend itself writes their assignments there."""
    world = _handoff_world(task_s=4.0)
    world.task_s_by_key = {"m02": 5000.0, "m03": 5000.0}
    store, spec = _setup(tmp_path, world, n_tasks=4000, machines=3, budget=50.0)
    fs = FleetStore(world.r2, RUN)
    # (machine, the deadline its assignment carries, the one the loop tells it), per extend;
    # asserted after the run -- an assert in here would be caught as a failed hand-off tick
    checked: list[tuple[str, datetime, datetime]] = []
    real = loop_mod.FleetLoop._handoff_tick

    def spy(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> None:
        slices = {k: m.slice_usd for k, m in self.state.machines.items()}
        real(self, *a, **kw)
        for k, m in self.state.machines.items():
            if m.slice_usd > slices.get(k, m.slice_usd):  # extended on this hand-off tick
                told = Assignment.model_validate_json(world.s3.blobs[fs.assign_key(k)])
                checked.append((k, told.deadline_at, self._worker_deadline(m)))

    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", spy)
    _run(world, store, tmp_path, max_ticks=50)
    extends = [d for d in _decisions(store) if d["kind"] == "extend" and d.get("tick")]
    assert extends and checked, extends
    assert all(told == want for _, told, want in checked), checked
    assert {k for k, _, _ in checked} == {d["target"] for d in extends}
    assert {"m02", "m03"} <= {k for k, _, _ in checked}, checked


def test_no_silent_destroy_when_the_store_fails_after_a_handoff_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """m01's worker hangs (its status stops changing). Its silence crosses the lease at a
    scheduled tick that comes just after a hand-off tick read another machine's status -- and
    just after R2 stopped answering status reads. No status read works on that scheduled tick,
    so the silence is not proved to be m01's: m01 must not be destroyed or struck for it (its
    slice ends it). The hand-off tick's read is not the scheduled tick's evidence."""
    world = _handoff_world()
    world.task_s_by_key = {"m01": 5000.0, "m02": 6.0, "m03": 7.0}
    store, spec = _setup(tmp_path, world, n_tasks=400, machines=3, budget=50.0)
    outage = {"on": False, "at": 0.0}
    real_get = world.s3.get_object

    def get_object(Bucket: str, Key: str) -> Any:
        if outage["on"] and Key.endswith("/status.json"):
            raise RuntimeError("R2 is not answering")
        return real_get(Bucket=Bucket, Key=Key)

    world.s3.get_object = get_object  # type: ignore[method-assign]
    hung = {"done": False}
    read: list[str] = []
    real_status = loop_mod.FleetLoop._read_status

    def read_status(self: loop_mod.FleetLoop, key: str, **kw: Any) -> Any:
        s = real_status(self, key, **kw)
        if s is not None:
            read.append(key)
        return s

    real_handoff = loop_mod.FleetLoop._handoff_tick

    def handoff(self: loop_mod.FleetLoop, fresh: Any, due: float) -> None:
        if not hung["done"] and world.t >= 150.0:
            w = next(w for w in world.workers.values() if w.key == "m01")
            w.step = lambda: None  # type: ignore[method-assign]  # hung: alive, silent
            hung["done"] = True
        n = len(read)
        real_handoff(self, fresh, due)
        m01 = self.state.machines["m01"]
        if outage["on"] or m01.ended_at is not None or m01.heard_at is None:
            return
        quiet_at_due = T0 + due - m01.heard_at.timestamp()
        if quiet_at_due > spec.lease_s and len(read) > n:
            outage.update(on=True, at=world.t)  # right after this hand-off tick's reads

    monkeypatch.setattr(loop_mod.FleetLoop, "_read_status", read_status)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", handoff)
    _run(world, store, tmp_path, max_ticks=22)
    assert outage["on"], "the outage never began: no hand-off tick read a status in time"
    silent = [d for d in _decisions(store) if d["kind"] == "destroy" and "silent" in d["reason"]]
    assert not silent, silent
    assert store.read_manifest(RUN).status is JobState.running


class _HangingS3:
    """``world.s3`` as one R2 client sees it: while ``hung["on"]``, a call ``hangs(method,
    key)`` names (default: result-JSON reads) hangs to this client's own bound (``limit_s`` of
    simulated time: connect + read timeouts x attempts) and then fails, as botocore's timeouts
    end it. ``working``: the machines go on meanwhile (else only the clock moves)."""

    def __init__(self, world: World, limit_s: float, hung: dict[str, bool],
                 hangs: Any = None, *, working: bool = False) -> None:
        self.world, self.limit_s, self.hung = world, limit_s, hung
        self.hangs = hangs or (lambda method, key: method == "get" and key.endswith(
            "/result.json"))
        self.working = working

    def __getattr__(self, name: str) -> Any:
        return getattr(self.world.s3, name)

    def _hang(self, method: str, key: str) -> None:
        if self.hung["on"] and self.hangs(method, key):
            if self.working:
                self.world.sleep(self.limit_s)
            else:
                self.world.t += self.limit_s
            raise TimeoutError("Read timeout on endpoint URL")

    def get_object(self, Bucket: str, Key: str) -> Any:
        self._hang("get", Key)
        return self.world.s3.get_object(Bucket=Bucket, Key=Key)

    def put_object(self, Bucket: str, Key: str, Body: Any) -> None:
        self._hang("put", Key)
        self.world.s3.put_object(Bucket=Bucket, Key=Key, Body=Body)


def test_hung_poll_read_cannot_hold_the_scheduled_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The result poll is opportunistic, so its reads have their own short R2 limits (connect
    3 s, read 5 s, one attempt); the scheduled tick keeps the loop's (10 s, 30 s, 3 attempts).
    R2 answers every scheduled tick (each takes 6 s here) but hangs on result reads between
    them: a poll that starts just before the tick is due delays it by about the short limit,
    never the loop's 120 s."""
    world = _handoff_world()
    store, spec = _setup(tmp_path, world, n_tasks=40, machines=2)
    long_s = loop_mod.R2_ATTEMPTS * (loop_mod.R2_CONNECT_TIMEOUT_S + loop_mod.R2_READ_TIMEOUT_S)
    short_s = loop_mod.POLL_R2_ATTEMPTS * (
        loop_mod.POLL_R2_CONNECT_TIMEOUT_S + loop_mod.POLL_R2_READ_TIMEOUT_S)
    assert (long_s, short_s) == (120, 8)
    hung = {"on": False}

    def r2(limit_s: float) -> FleetStore:
        return FleetStore(R2Store("https://r2.fake.test", "bkt",
                                  client=_HangingS3(world, limit_s, hung)), RUN)

    starts: list[float] = []
    real_tick = loop_mod.FleetLoop._tick

    def tick(self: loop_mod.FleetLoop, stop: Any) -> None:
        starts.append(world.t)
        hung["on"] = False  # R2 answers the scheduled tick ...
        real_tick(self, stop)
        world.t += 6.0  # ... which takes 6 s: the interval's second poll starts at 24 s
        hung["on"] = 200.0 <= world.t < 400.0  # ... and hangs on the polls between ticks

    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", tick)
    run_loop(
        RUN, home=store.home, repo=tmp_path / "repo",
        vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
        store=r2(long_s), poll_store=r2(short_s), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, max_ticks=20,
    )
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    hung_gaps = [g for a, g in zip(starts, gaps) if 200.0 <= a + 6.0 < 400.0]
    assert hung_gaps and max(hung_gaps) > spec.tick_s  # a hung poll did run past due ...
    assert max(gaps) <= spec.tick_s + short_s + 1e-6, gaps  # ... by the short limit at most


def test_poll_r2_client_has_short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The result poll's own client: connect 3 s, read 5 s, one attempt (no retry)."""
    from lab import storage

    seen: dict[str, Any] = {}

    def from_env(cls: Any = None, *, config: Any = None) -> Any:
        seen["config"] = config
        return "poll store"

    monkeypatch.setattr(storage, "r2_enabled", lambda: True)
    monkeypatch.setattr(storage.R2Store, "from_env", classmethod(from_env))
    assert loop_mod._poll_r2_store() == "poll store"
    cfg = seen["config"]
    assert (cfg.connect_timeout, cfg.read_timeout) == (3, 5)
    assert cfg.retries == {"total_max_attempts": 1, "mode": "standard"}
    assert loop_mod._loop_r2_store() == "poll store"  # (the same fake) -- and the loop's
    cfg = seen["config"]
    assert (cfg.connect_timeout, cfg.read_timeout) == (10, 30)  # client keeps its limits
    # room in the pool for a tick's concurrent calls and the result checks at once
    assert cfg.max_pool_connections >= loop_mod.R2_IO_WORKERS + loop_mod.MAX_CHECKS


def test_main_gives_the_poll_its_own_r2_client(tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    import signal

    seen: dict[str, Any] = {}
    main_r2 = R2Store("https://r2.fake.test", "bkt", client=FakeS3())
    poll_r2 = R2Store("https://r2.fake.test", "bkt", client=FakeS3())
    monkeypatch.setattr(loop_mod, "run_loop", lambda run_id, **kw: seen.update(kw))
    monkeypatch.setattr(signal, "signal", lambda *a: None)  # leave pytest's handlers alone
    monkeypatch.setattr(loop_mod, "_loop_r2_store", lambda *_: main_r2)
    monkeypatch.setattr(loop_mod, "_poll_r2_store", lambda *_: poll_r2)
    monkeypatch.setattr(loop_mod, "_loop_vast_client", lambda: FakeVast())
    monkeypatch.setenv(loop_mod.HOME_ENV, str(tmp_path / "runs"))
    monkeypatch.chdir(tmp_path)
    assert loop_mod.main([RUN]) == 0
    assert seen["store"].r2 is main_r2 and seen["poll_store"].r2 is poll_r2
    # the live loop makes a tick's R2 calls several at once (Task 9: one after another they
    # took ~21 s of a 30 s tick at 8 machines)
    assert seen["io_workers"] == loop_mod.R2_IO_WORKERS > 1


def test_io_workers_env_parsed_and_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    """``LAB_FLEET_IO_WORKERS`` (1-64, default :data:`R2_IO_WORKERS`) is how many R2 calls a
    live loop makes at once: it reaches ``run_loop`` (the tick's calls and the live pass pool)
    and every R2 client's connection pool. A bad value is a startup error naming the variable:
    the run ends never started, nothing rented. At 160+ machines the scheduled tick's rewrite
    of every assignment, 8 PUTs at a time at ~1.5 s each, fills the 30 s tick (D=64 spec §7.4)."""
    import signal

    from lab import storage

    seen: dict[str, Any] = {}
    pools: list[int] = []
    fakes: list[FakeVast] = []

    def store(io_workers: int = loop_mod.R2_IO_WORKERS) -> R2Store:
        pools.append(io_workers)
        return R2Store("https://r2.fake.test", "bkt", client=FakeS3())

    def vast_client() -> FakeVast:
        fakes.append(FakeVast())
        return fakes[-1]

    monkeypatch.setattr(loop_mod, "run_loop", lambda run_id, **kw: seen.update(kw))
    monkeypatch.setattr(signal, "signal", lambda *a: None)  # leave pytest's handlers alone
    monkeypatch.setattr(loop_mod, "_loop_r2_store", store)
    monkeypatch.setattr(loop_mod, "_poll_r2_store", store)
    monkeypatch.setattr(loop_mod, "_loop_vast_client", vast_client)
    monkeypatch.chdir(tmp_path)
    env = loop_mod.IO_WORKERS_ENV
    assert env == "LAB_FLEET_IO_WORKERS"

    def run(raw: str | None, home: Path) -> int:
        seen.clear()
        pools.clear()
        if raw is None:
            monkeypatch.delenv(env, raising=False)
        else:
            monkeypatch.setenv(env, raw)
        monkeypatch.setenv(loop_mod.HOME_ENV, str(home))
        return loop_mod.main([RUN])

    # unset, or blank (unset, as everywhere in the lab): the measured default
    for raw in (None, "", "  "):
        assert run(raw, tmp_path / "runs") == 0
        assert seen["io_workers"] == loop_mod.R2_IO_WORKERS == 8
        assert pools == [8, 8, 8]  # the loop's client, the poll's and the live passes'
    for raw, want in (("1", 1), ("16", 16), (" 32 ", 32), ("64", 64)):
        assert run(raw, tmp_path / "runs") == 0
        assert seen["io_workers"] == want and pools == [want] * 3
    # the clients' connection pools are sized for that many calls plus the result checks
    configs: list[Any] = []
    monkeypatch.setattr(storage, "r2_enabled", lambda: True)
    monkeypatch.setattr(storage.R2Store, "from_env",
                        classmethod(lambda cls, *, config=None: configs.append(config)))
    real = loop_mod._bounded_r2_store
    for want in (1, 32, 64):
        real(10, 30, 3, want)
        assert configs[-1].max_pool_connections >= want + loop_mod.MAX_CHECKS
    real(10, 30, 3)
    assert configs[-1].max_pool_connections >= loop_mod.R2_IO_WORKERS + loop_mod.MAX_CHECKS
    # out of range or not a whole number: refused before any client is built or anything
    # rented, with the variable named in the log and in the run's end reason
    for i, raw in enumerate(("0", "65", "-3", "eight", "1.5", "8x", "1e1")):
        home = tmp_path / f"bad{i}" / "runs"
        js = JobStore(home)
        js.create(make_manifest(RUN, "python x.py").model_copy(update={
            "backend": BackendInfo(provisioner="fleet"),
            "resources": ResourceRequest(accelerators="RTX_4090", cloud="vast"),
            "fleet": FleetRuntime(tasks_total=1),
        }))
        fakes.clear()
        capsys.readouterr()
        assert run(raw, home) != 0, raw
        assert seen == {} and pools == [] and all(not f.calls for f in fakes), raw
        assert env in capsys.readouterr().err, raw
        m = js.read_manifest(RUN)
        assert m.status is JobState.failed, raw
        assert (m.end_reason or "").startswith(loop_mod.NEVER_STARTED_PREFIX + ": "), raw
        assert env in (m.end_reason or ""), raw
        assert m.teardown_status == "succeeded"  # nothing was rented
    assert loop_mod.io_workers_from_env({}) == loop_mod.R2_IO_WORKERS
    assert loop_mod.io_workers_from_env({env: "12"}) == 12
    with pytest.raises(ValueError, match=env):
        loop_mod.io_workers_from_env({env: "100"})


_TICK_LINE = re.compile(r"^\S+ lab-fleet-loop: \[tick\] n=(\d+) kind=(scheduled|handoff) "
                        r"s=(\d+\.\d{3}) machines=(\d+)$")


def test_every_tick_logs_its_kind_time_and_machines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ruling R-M3: one ``[tick] n=<int> kind=<scheduled|handoff> s=<seconds, 3 decimals>
    machines=<int>`` line per tick in ``fleet_loop.log`` (through the redacting ``_log``), for
    the D=64 analysis: ``n`` counts every tick of the loop process in order, ``s`` is the tick's
    own time on the loop's clock (not the wait after it), ``machines`` the machines it handled
    -- a scheduled tick every machine live at its start or end, a hand-off tick those it read
    a status for."""
    world = World()
    store, _ = _setup(tmp_path, world, n_tasks=6, machines=2)
    real_tick = loop_mod.FleetLoop._tick

    def slow_tick(self: Any, stop: Any) -> None:  # a scheduled tick that takes 7.25 s
        world.t += 7.25
        real_tick(self, stop)

    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", slow_tick)
    _run(world, store, tmp_path, max_ticks=40)
    lines = [ln for ln in capsys.readouterr().err.splitlines() if "[tick]" in ln]
    parsed = [_TICK_LINE.match(ln) for ln in lines]
    assert lines and all(parsed), lines
    ticks = [(int(m[1]), m[2], m[3], int(m[4])) for m in parsed if m is not None]
    assert [n for n, *_ in ticks] == list(range(1, len(ticks) + 1))
    scheduled = [t for t in ticks if t[1] == "scheduled"]
    handoff = [t for t in ticks if t[1] == "handoff"]
    assert scheduled and handoff  # results land between ticks: hand-offs ran
    assert all(s == "7.250" for _n, _k, s, _m in scheduled)
    assert scheduled[0][3] == 2  # the first tick rents both machines
    assert all(0 <= m <= 2 for *_, m in scheduled)
    assert all(1 <= m <= 2 and float(s) >= 0 for _n, _k, s, m in handoff)
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded  # the run itself is untouched by its log lines


@pytest.mark.parametrize(("what", "lag_s", "lockstep"), [
    # status reads hang; the poll is healthy, so hand-off ticks start and read statuses
    ("status", 0.0, False),
    # every call hangs; the idle statuses lag their results by 20 s, so the scheduled tick
    # leaves delivered machines awaiting a hand-off -- which must not start after a failed poll
    ("all", 20.0, False),
    # status reads and assignment writes hang, results do not: hand-off ticks start, and a
    # failed status read must end one before it writes anything
    ("status_and_puts", 0.0, False),
    # machines in lockstep: m01's status reads fine, m02's hangs, and writes hang -- the
    # hand-off tick must not decide (an Assign for m01 would hang on its write)
    ("m02_status_and_puts", 0.0, True),
    # only writes hang (the residual): a hand-off tick's first Assign write hangs to the loop
    # client's bound, and it writes nothing more -- late by one write's bound, not two
    ("puts", 0.0, True),
])
def test_hung_store_cannot_hold_the_scheduled_tick_through_a_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, lag_s: float, lockstep: bool,
) -> None:
    """R2 hangs between scheduled ticks (each call to its client's bound, the machines working
    on). A hand-off tick reads statuses through the poll's short client and, after a failed
    read, decides and writes nothing; none starts after a failed poll. The scheduled tick is
    then late by about the short limit (8 s) at most -- unless R2 hangs only on writes, when a
    hand-off tick's one assignment write (the loop's client: a write needs a definite outcome)
    holds it for that client's bound (120 s), once."""
    world = _handoff_world()
    world.status_lag_s = lag_s
    if not lockstep:
        world.task_s_by_key = {"m01": 37.0, "m02": 41.0, "m03": 43.0, "m04": 47.0}
    store, spec = _setup(tmp_path, world, n_tasks=400, machines=4, budget=50.0)
    long_s = loop_mod.R2_ATTEMPTS * (loop_mod.R2_CONNECT_TIMEOUT_S + loop_mod.R2_READ_TIMEOUT_S)
    short_s = loop_mod.POLL_R2_ATTEMPTS * (
        loop_mod.POLL_R2_CONNECT_TIMEOUT_S + loop_mod.POLL_R2_READ_TIMEOUT_S)
    hung = {"on": False}

    def hangs(method: str, key: str) -> bool:
        if what == "status":
            return method == "get" and key.endswith("/status.json")
        if what == "status_and_puts":
            return method == "put" or key.endswith("/status.json")
        if what == "m02_status_and_puts":
            return method == "put" or key.endswith("/m02/status.json")
        if what == "puts":
            return method == "put"
        return True

    def r2(limit_s: float) -> FleetStore:
        return FleetStore(R2Store("https://r2.fake.test", "bkt", client=_HangingS3(
            world, limit_s, hung, hangs, working=True)), RUN)

    starts: list[float] = []
    real_tick = loop_mod.FleetLoop._tick

    def tick(self: loop_mod.FleetLoop, stop: Any) -> None:
        starts.append(world.t)
        hung["on"] = False  # R2 answers the scheduled tick ...
        real_tick(self, stop)
        hung["on"] = 200.0 <= world.t < 500.0  # ... and hangs between ticks for a while

    handoffs: list[float] = []  # hand-off ticks started while R2 hung
    real_handoff = loop_mod.FleetLoop._handoff_tick

    def handoff(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> None:
        if hung["on"]:
            handoffs.append(world.t)
        real_handoff(self, *a, **kw)

    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", tick)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", handoff)
    run_loop(
        RUN, home=store.home, repo=tmp_path / "repo",
        vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
        store=r2(long_s), poll_store=r2(short_s), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, max_ticks=30,
    )
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert len(gaps) == 29
    if what == "puts":
        assert spec.tick_s + short_s < max(gaps) <= spec.tick_s + long_s + 1e-6, gaps
    else:
        assert max(gaps) <= spec.tick_s + short_s + 1e-6, gaps
    if what == "all":
        assert not handoffs  # every poll failed: no hand-off tick ran
    else:
        assert handoffs  # hand-off ticks ran into the hung store
    assert not [d for d in _decisions(store) if d["kind"] == "destroy" and "silent" in d["reason"]]


# ------------------------------------------------- a tick's R2 calls at once (Task 9 live finding)


def _latent_r2(world: World, delay_s: float, *, fail: Any = None) -> dict[str, Any]:
    """Every loop-side R2 object read and write takes ``delay_s`` of *real* time (the simulated
    clock does not move, so the simulation is unchanged). Records, per kind (``"get
    status.json"``, ``"put assignment.json"``, ...; prefixed ``tick``/``poll`` for result-JSON
    reads by where they came from), the most calls in flight at once, how many started, and
    which other kinds were in flight when one started. ``fail(kind)`` true: that call raises
    after its delay (an R2 error, not a missing key)."""
    rec: dict[str, Any] = {"peak": Counter(), "started": Counter(), "beside": {},
                           "in_tick": False}
    live: Counter[str] = Counter()
    lock = threading.Lock()
    real_get, real_put = world.s3.get_object, world.s3.put_object

    def timed(op: str, key: str, call: Any) -> Any:
        name = key.rsplit("/", 1)[-1]
        k = f"{op} {name}"
        if name == "result.json" and op == "get":
            k = f"{'tick' if rec['in_tick'] else 'poll'} {k}"
        with lock:
            rec["beside"].setdefault(k, set()).update(x for x, n in live.items() if n)
            live[k] += 1
            rec["started"][k] += 1
            rec["peak"][k] = max(rec["peak"][k], live[k])
        try:
            time.sleep(delay_s)
            if fail is not None and fail(k):
                raise RuntimeError("503 SlowDown")
            return call()
        finally:
            with lock:
                live[k] -= 1

    def get_object(Bucket: str, Key: str) -> Any:
        return timed("get", Key, lambda: real_get(Bucket=Bucket, Key=Key))

    def put_object(Bucket: str, Key: str, Body: Any) -> None:
        timed("put", Key, lambda: real_put(Bucket=Bucket, Key=Key, Body=Body))

    world.s3.get_object = get_object  # type: ignore[method-assign]
    world.s3.put_object = put_object  # type: ignore[method-assign]
    return rec


def _mark_ticks(monkeypatch: pytest.MonkeyPatch, rec: dict[str, Any]) -> None:
    real = loop_mod.FleetLoop._tick

    def tick(self: loop_mod.FleetLoop, stop: Any) -> None:
        rec["in_tick"] = True
        try:
            real(self, stop)
        finally:
            rec["in_tick"] = False

    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", tick)


def _busy_fleet(tmp_path: Path, n: int = 8) -> tuple[World, JobStore]:
    """``n`` machines, every one busy with a task for the whole test."""
    world = World(offers=[_offer(i) for i in range(1, n + 4)], task_s=100_000.0)
    store, _ = _setup(tmp_path, world, n_tasks=2 * n, machines=n, budget=50.0)
    return world, store


@pytest.mark.parametrize("workers", [1, loop_mod.R2_IO_WORKERS])
def test_tick_r2_calls_run_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers: int
) -> None:
    """Live (Task 9, 8 machines) every R2 call of a tick went one after another: ~0.3-0.5 s a
    read and ~1.5 s an assignment PUT made a scheduled tick ~21 s of its 30 s, so a result
    waited for a hand-off window that was a few seconds wide (idle gaps of 14-33 s), and 20
    machines would have taken ~55 s a tick. With ``io_workers`` the status reads, result
    reads, assignment writes, the persist's two mirror writes and the poll's reads each go
    several at once; with 1, one after another, as before."""
    world, store = _busy_fleet(tmp_path)
    rec = _latent_r2(world, 0.02)
    _mark_ticks(monkeypatch, rec)
    _run(world, store, tmp_path, max_ticks=5, io_workers=workers)
    assert store.read_manifest(RUN).status is JobState.running
    peak = rec["peak"]
    kinds = ("get status.json", "tick get result.json", "put assignment.json",
             "poll get result.json")
    assert all(rec["started"][k] >= 8 for k in kinds), rec["started"]
    if workers == 1:
        assert all(peak[k] == 1 for k in kinds), peak
        assert "put decisions.jsonl" not in rec["beside"]["put state.json"]
        return
    assert all(peak[k] > 1 for k in kinds), peak
    assert all(peak[k] <= workers for k in kinds), peak
    both = (rec["beside"]["put state.json"] | rec["beside"].get("put decisions.jsonl", set()))
    assert {"put state.json", "put decisions.jsonl"} & both  # the mirrors went together


def test_concurrent_run_decides_exactly_as_a_serial_one(tmp_path: Path) -> None:
    """The calls go at once, but what they return is folded in on the loop's thread in the
    order it always was: a whole run (rents, every assignment, extends, releases, the end)
    decides and records exactly the same with ``io_workers`` as one call after another."""
    out = {}
    for workers in (1, loop_mod.R2_IO_WORKERS):
        home = tmp_path / f"w{workers}"
        home.mkdir()
        world = World(offers=[_offer(i) for i in range(1, 12)], task_s=150.0)
        store, _ = _setup(home, world, n_tasks=30, machines=6, budget=20.0)
        _run(world, store, home, io_workers=workers)
        m = store.read_manifest(RUN)
        assert m.status is JobState.succeeded, m.end_reason
        out[workers] = (_decisions(store), _state(store).model_dump(mode="json"),
                        m.fleet.model_dump(mode="json", exclude={"loop_pid"}) if m.fleet else None)
    assert out[1] == out[loop_mod.R2_IO_WORKERS]


def _upgrade_world() -> World:
    """Optimise mode's two models: a cheap slow RTX 3060 and a 10x faster RTX 4090."""
    world = _handoff_world(offers=[
        *[_offer(i, round(0.05 + i * 1e-5, 6), "RTX 3060") for i in range(1, 9)],
        *[_offer(100 + i, round(0.30 + i * 1e-5, 6), "RTX 4090") for i in range(1, 9)],
    ])
    world.task_s_by_gpu = {"RTX 3060": 400.0, "RTX 4090": 40.0}
    world.rates = True
    world.honor_search = True
    return world


def _faulty_r2(world: World, rate: int) -> list[str]:
    """Deterministic R2 faults keyed by (op, key, simulated time): the same calls fail in a
    serial and a concurrent run, whatever order the threads run them in."""
    real_get, real_put = world.s3.get_object, world.s3.put_object
    hits: list[str] = []
    names = ("status.json", "result.json", "assignment.json", "state.json", "decisions.jsonl")

    def bad(op: str, key: str) -> bool:
        name = key.rsplit("/", 1)[-1]
        if name in names and hashlib.sha256(f"{op}|{key}|{world.t:.3f}".encode()).digest()[0] \
                % rate == 0:
            hits.append(f"{op} {name}")
            return True
        return False

    def get_object(Bucket: str, Key: str) -> Any:
        if bad("get", Key):
            raise RuntimeError("503 SlowDown")
        return real_get(Bucket=Bucket, Key=Key)

    def put_object(Bucket: str, Key: str, Body: Any) -> None:
        if bad("put", Key):
            raise RuntimeError("503 SlowDown")
        real_put(Bucket=Bucket, Key=Key, Body=Body)

    world.s3.get_object = get_object  # type: ignore[method-assign]
    world.s3.put_object = put_object  # type: ignore[method-assign]
    return hits


@pytest.mark.parametrize("rate", [2, 3])
@pytest.mark.parametrize("mode", ["fixed", "optimize"])
def test_concurrent_run_under_r2_faults_decides_exactly_as_a_serial_one(
    tmp_path: Path, mode: str, rate: int
) -> None:
    """The review's fault-injection probe (Task 9): with a third to a half of the status,
    result, assignment, state and decisions reads and writes failing, a whole run -- fixed, and
    optimise with hand-off upgrades -- still decides, records and ends exactly the same with
    ``io_workers`` as one call after another. A failure is folded in where the serial run
    folds it in, and stops what the serial run stops."""
    out = {}
    hits_by = {}
    for workers in (1, loop_mod.R2_IO_WORKERS):
        home = tmp_path / f"w{workers}"
        if mode == "fixed":
            world = World(offers=[_offer(i) for i in range(1, 12)], task_s=150.0)
            store, _ = _setup(home, world, n_tasks=30, machines=6, budget=20.0)
        else:
            world = _upgrade_world()
            store, _ = _setup(home, world, n_tasks=30, budget=5.0, mode=FleetMode.optimize,
                              accelerators=None, machines=None, max_machines=3)
        hits = _faulty_r2(world, rate)
        _run(world, store, home, io_workers=workers, max_ticks=150)
        m = store.read_manifest(RUN)
        out[workers] = (_decisions(store), _state(store).model_dump(mode="json"),
                        m.status, m.end_reason,
                        m.fleet.model_dump(mode="json", exclude={"loop_pid"}) if m.fleet else None)
        hits_by[workers] = len(hits)
    assert hits_by[1] > 20 and hits_by[1] == hits_by[loop_mod.R2_IO_WORKERS]
    assert out[1] == out[loop_mod.R2_IO_WORKERS]


def test_concurrent_poll_starts_no_read_after_one_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The poll's reads go ``io_workers`` at once, but none starts after one has failed (R2 is
    slow or failing: the scheduled tick reads every result again), and a failed poll starts
    no hand-off tick -- as one after another, where the first failure ended the poll."""
    world, store = _busy_fleet(tmp_path)
    rec = _latent_r2(world, 0.02, fail=lambda k: k == "poll get result.json")
    _mark_ticks(monkeypatch, rec)
    polls: list[tuple[int, bool]] = []
    real_poll = loop_mod.FleetLoop._poll_results

    def poll(self: loop_mod.FleetLoop, due: float) -> Any:
        before = rec["started"]["poll get result.json"]
        fresh, landed, failed, booted = real_poll(self, due)
        polls.append((rec["started"]["poll get result.json"] - before, failed))
        return fresh, landed, failed, booted

    handoffs: list[float] = []
    monkeypatch.setattr(loop_mod.FleetLoop, "_poll_results", poll)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick",
                        lambda self, *a, **kw: handoffs.append(world.t))
    _run(world, store, tmp_path, max_ticks=5, io_workers=2)
    busy = [(n, f) for n, f in polls if n]
    assert busy and all(f for _, f in busy)  # every poll that read anything saw it fail ...
    assert all(n == 2 for n, _ in busy), busy  # ... and started only the first two reads of 8+
    assert not handoffs


def test_concurrent_assignment_write_that_fails_is_written_next_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A scheduled tick's assignment writes go at once; one that fails is logged and leaves the
    others written, and the next tick writes it again (the worker's dead-man covers a gap)."""
    world, store = _busy_fleet(tmp_path, n=4)
    fs = FleetStore(world.r2, RUN)
    _run(world, store, tmp_path, max_ticks=4, io_workers=loop_mod.R2_IO_WORKERS)
    seqs = {k: Assignment.model_validate_json(world.s3.blobs[fs.assign_key(k)]).seq
            for k in ("m01", "m02", "m03", "m04")}
    fail = {"on": True}
    real_put = world.s3.put_object

    def put_object(Bucket: str, Key: str, Body: Any) -> None:
        if fail["on"] and Key == fs.assign_key("m03"):
            fail["on"] = False
            raise RuntimeError("503 SlowDown")
        real_put(Bucket=Bucket, Key=Key, Body=Body)

    world.s3.put_object = put_object  # type: ignore[method-assign]
    world.sleep(30.0)  # the next tick (a write's seq is its tick's time)
    _run(world, store, tmp_path, max_ticks=1, io_workers=loop_mod.R2_IO_WORKERS,
         result_poll_s=None)
    after = {k: Assignment.model_validate_json(world.s3.blobs[fs.assign_key(k)]).seq
             for k in seqs}
    assert after["m03"] == seqs["m03"]  # its write failed this tick ...
    assert all(after[k] > seqs[k] for k in ("m01", "m02", "m04"))  # ... the others went out
    assert "writing m03's assignment failed: " in capsys.readouterr().err
    world.sleep(30.0)
    _run(world, store, tmp_path, max_ticks=1, io_workers=loop_mod.R2_IO_WORKERS,
         result_poll_s=None)
    assert Assignment.model_validate_json(world.s3.blobs[fs.assign_key("m03")]).seq > seqs["m03"]


# ------------------------------------- hand-off ticks weigh the upgrade (Task 9 live finding)


def test_handoff_tick_weighs_the_upgrade_of_the_machine_it_frees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R30's upgrade releases the slowest machine for a faster offer only while it is idle. A
    hand-off tick catches nearly every result, so it is where the slowest machine goes idle:
    live (Task 9) one decided with no offers and handed the slow GTX 1080 Ti its next 23-minute
    task 15 s after its result, and the swap was never weighed. A hand-off tick now decides with
    the offers the last scheduled tick holds (never searching), releases the slow machine there,
    and the scheduled tick rents the faster offer once the slot frees."""
    world = _handoff_world(offers=[
        *[_offer(i, round(0.05 + i * 1e-5, 6), "RTX 3060") for i in range(1, 9)],
        *[_offer(100 + i, round(0.30 + i * 1e-5, 6), "RTX 4090") for i in range(1, 9)],
    ])
    world.task_s_by_gpu = {"RTX 3060": 400.0, "RTX 4090": 40.0}
    world.rates = True
    world.honor_search = True
    store, spec = _setup(tmp_path, world, n_tasks=60, budget=5.0, mode=FleetMode.optimize,
                         accelerators=None, machines=None, max_machines=2)
    offers_seen: list[bool] = []
    real_decide = loop_mod.decide

    def spy(sp: FleetSpec, st: FleetState, offers: Any, now: datetime, **kw: Any) -> Any:
        acts = real_decide(sp, st, offers, now, **kw)
        if loop_mod_handoff[0]:
            offers_seen.append(offers is not None)
        return acts

    loop_mod_handoff = [False]
    real_handoff = loop_mod.FleetLoop._handoff_tick

    def handoff(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> None:
        loop_mod_handoff[0] = True
        try:
            real_handoff(self, *a, **kw)
        finally:
            loop_mod_handoff[0] = False

    monkeypatch.setattr(loop_mod, "decide", spy)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", handoff)
    _run(world, store, tmp_path, max_ticks=120)
    ds = _decisions(store)
    ups = [d for d in ds if d["kind"] == "release" and "upgrade (cap-bound)" in d["reason"]]
    assert ups, [d["reason"][:90] for d in ds if d["kind"] in ("rent", "release")]
    up, st = ups[0], _state(store)
    slow = st.machines[up["target"]]
    assert slow.gpu_name == "RTX 3060"
    # released at its first idle moment once the 4090 was measured: after its first task, not
    # after however many hand-off ticks handed it more before a scheduled tick saw it idle
    assert slow.cycles_verified == spec.tasks[0].cycles, slow.cycles_verified
    assert up.get("tick") == "handoff"  # that moment was a hand-off tick's
    assert offers_seen and all(offers_seen)  # the cached offers, never a search of its own
    searches = len(world.calls_named("search_offers"))
    assert searches <= 120 * spec.tick_s / loop_mod.OFFER_REFRESH_S + 8  # scheduled ticks only
    # the swap's rent comes from a scheduled tick, after the released machine is gone
    later = [d for d in ds if d["kind"] == "rent" and d["at"] > up["at"]]
    assert later and "tick" not in later[0] and "RTX 4090" in later[0]["reason"]
    assert all(d.get("tick") != "handoff" for d in ds if d["kind"] in ("rent", "destroy"))


def _t_of(at: str) -> float:
    return datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() - T0


def test_handoff_tick_never_decides_on_offers_a_failed_listing_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scheduled tick whose listing fails decides with ``offers=None`` and skips the offer
    refresh, so the cache goes stale. A hand-off tick after it must decide with ``None`` too:
    an upgrade released on the stale cache frees a slot no tick can rent into while Vast is
    unreadable (review, fix round 1: a working RTX 3060 was released on a 105 s old cache, and
    the cache was reused until it was 855 s old). The listing fails from a little before the
    moment the same run, healthy, released its slow machine for an upgrade."""
    base = tmp_path / "base"
    world = _upgrade_world()
    store, spec = _setup(base, world, n_tasks=60, budget=5.0, mode=FleetMode.optimize,
                         accelerators=None, machines=None, max_machines=2)
    _run(world, store, base, max_ticks=120)
    ups = [d for d in _decisions(store)
           if d["kind"] == "release" and "upgrade (cap-bound)" in d["reason"]]
    assert ups and ups[0].get("tick") == "handoff"  # healthy: the swap is made on a hand-off
    outage_from = _t_of(ups[0]["at"]) - 45.0

    out = tmp_path / "outage"
    world = _upgrade_world()
    store, spec = _setup(out, world, n_tasks=60, budget=5.0, mode=FleetMode.optimize,
                         accelerators=None, machines=None, max_machines=2)
    real_list = VastFleet.instances_for_run

    def listing(self: VastFleet, *a: Any, **kw: Any) -> Any:
        if world.t >= outage_from:
            raise RuntimeError("vast 502 Bad Gateway")
        return real_list(self, *a, **kw)

    seen: list[tuple[float, str, bool]] = []  # (t, tick kind, offers given)
    kind = ["sched"]
    real_decide, real_handoff = loop_mod.decide, loop_mod.FleetLoop._handoff_tick

    def spy(sp: FleetSpec, st: FleetState, offers: Any, now: datetime, **kw: Any) -> Any:
        seen.append((world.t, kind[0], offers is not None))
        return real_decide(sp, st, offers, now, **kw)

    def handoff(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> None:
        kind[0] = "handoff"
        try:
            real_handoff(self, *a, **kw)
        finally:
            kind[0] = "sched"

    monkeypatch.setattr(VastFleet, "instances_for_run", listing)
    monkeypatch.setattr(loop_mod, "decide", spy)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", handoff)
    _run(world, store, out, max_ticks=int((outage_from + 900.0) / spec.tick_s))

    # the first scheduled tick that could not list: from it on, no tick decides on offers
    failed = next(t for t, k, _ in seen if k == "sched" and t >= outage_from)
    after = [(t, k, given) for t, k, given in seen if t >= failed]
    assert any(k == "handoff" for _, k, _ in after)  # hand-off ticks did run in the outage
    assert not [x for x in after if x[2]], after[:10]
    ups = [d for d in _decisions(store)
           if d["kind"] == "release" and "upgrade (cap-bound)" in d["reason"]
           and _t_of(d["at"]) >= failed]
    assert not ups, ups
    assert not any(m.end_reason and "upgrade" in m.end_reason
                   for m in _state(store).machines.values())


def test_handoff_offers_expire_after_a_refresh_interval_and_a_tick(tmp_path: Path) -> None:
    """A readable listing is not enough: the cache a hand-off tick may decide on is at most
    ``OFFER_REFRESH_S + tick_s`` old, the oldest a healthy loop lets it get between two
    scheduled ticks."""
    world = _upgrade_world()
    store, spec = _setup(tmp_path, world, n_tasks=4, budget=5.0, mode=FleetMode.optimize,
                         accelerators=None, machines=None, max_machines=2)
    lp = loop_mod.FleetLoop(
        RUN, home=store.home, repo=tmp_path / "repo",
        vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
        store=FleetStore(world.r2, RUN), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, memo=None, max_ticks=None,
    )
    lp.spec = lp._load_spec()
    lp.dspec = lp._decision_spec(lp.spec)
    assert lp._handoff_offers() is None  # no scheduled tick yet
    lp._offers, lp._offers_at = [], world.clock()
    lp._listing_readable = True
    assert lp._handoff_offers() == []
    world.t += loop_mod.OFFER_REFRESH_S + spec.tick_s
    assert lp._handoff_offers() == []  # at the limit: still the scheduled tick's own
    world.t += 1.0
    assert lp._handoff_offers() is None
    lp._offers_at = world.clock()
    lp._listing_readable = False
    assert lp._handoff_offers() is None


def test_failed_local_decisions_read_fails_no_tick_and_no_teardown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The decisions file is read back for its R2 copy inside the guarded write: a local read
    that fails is logged and retried next tick like a failed upload. Read outside it, it failed
    every tick (three in a row end the run) and, inside the teardown, aborted the rounds that
    confirm every rental is gone (review, fix round 1). Here every such read fails, the whole
    run and its teardown included."""
    world = World()
    store, _ = _setup(tmp_path, world)
    real_read = Path.read_text
    failed: list[Path] = []

    def read_text(self: Path, *a: Any, **kw: Any) -> str:
        if self.name == DECISIONS_FILE and failing[0]:
            failed.append(self)
            raise OSError(5, "Input/output error")
        return real_read(self, *a, **kw)

    failing = [True]
    monkeypatch.setattr(Path, "read_text", read_text)
    _run(world, store, tmp_path)
    failing[0] = False

    m = store.read_manifest(RUN)
    assert failed  # the read was made, and failed, on every mirror
    assert m.status is JobState.succeeded, m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    assert m.fleet is not None and m.fleet.tasks_verified == 4
    assert not [i for i in world.instances if i["id"] not in (FOREIGN_ID, SIBLING_ID)]
    _assert_foreign_untouched(world)
    err = capsys.readouterr().err
    assert "writing the decisions to R2 failed" in err and "Input/output error" in err
    assert "tick failed" not in err
    # the local file is whole: the next readable mirror sends all of it
    assert {d["kind"] for d in _decisions(store)} >= {"rent", "assign", "stop_all"}


def test_log_writes_each_line_whole_from_many_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tick's R2 pool threads log too: each line and its newline go out in one write, so
    two threads' lines cannot interleave (``print`` writes them separately)."""
    writes: list[str] = []

    class Sink:
        def write(self, s: str) -> int:
            writes.append(s)
            time.sleep(0)  # let another thread in, between two writes of one print
            return len(s)

        def flush(self) -> None:
            pass

    monkeypatch.setattr(sys, "stderr", Sink())
    threads = [threading.Thread(target=lambda n=n: [loop_mod._log(f"thread {n} line {i}")
                                                    for i in range(50)]) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(writes) == 8 * 50
    assert all(w.endswith("\n") and w.count("\n") == 1 and "lab-fleet-loop: thread " in w
               for w in writes)


# ----------------------------------------------------------------------------- Task 13: the tail


def _tail_world(slow_s: float = 400.0, fast_s: float = 30.0) -> World:
    """Two models: a cheap, slow 3060 and a 4090 ``slow_s / fast_s`` times faster. With three
    tasks and two machines, the last one runs on the 3060 long after the 4090 is free -- the
    shape of the tail (smoke-optimize.md "The end")."""
    offers = [_offer(i, 0.05 + i * 1e-4, "RTX 3060") for i in range(1, 4)]
    offers += [_offer(i, 0.30 + i * 1e-4, "RTX 4090") for i in range(4, 7)]
    world = World(offers)
    world.honor_search = True
    world.task_s_by_gpu = {"RTX 3060": slow_s, "RTX 4090": fast_s}
    world.rates = True
    return world


def _tail_run(tmp_path: Path, world: World, *, n_tasks: int = 3,
              max_machines: int = 2) -> tuple[JobStore, FleetState]:
    store, _ = _setup(tmp_path, world, n_tasks=n_tasks, budget=4.5, mode=FleetMode.optimize,
                      accelerators=None, machines=None, max_machines=max_machines)
    _run(world, store, tmp_path)
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    _assert_foreign_untouched(world)
    return store, _state(store)


def _superseded(st: FleetState) -> list[tuple[str, int, str]]:
    return sorted((tid, a.n, a.machine_key) for tid, t in st.tasks.items() for a in t.attempts
                  if a.outcome == "superseded")


def test_loop_superseded_machine_is_idle_and_gets_new_assignment(tmp_path: Path) -> None:
    """Five tasks: the last two run on slow 3060s while the 4090 is idle with nothing pending.
    It backs up the one ending last, then the other, and each backup verifies first. Each 3060
    attempt is superseded -- logged once (a ``skip`` decision), no strike, no failure -- and its
    machine is idle at once: the hand-off tick that saw the backup verify releases the first
    3060 (nothing is pending), whose worker drops the run it was told to drop and never
    delivers it. Each task's output is its backup's. The evaluation harness counts the backups
    and the superseded attempts."""
    world = _tail_world()
    store, st = _tail_run(tmp_path, world, n_tasks=5, max_machines=4)
    sup = _superseded(st)
    assert len(sup) == 2, st.tasks
    ds = _decisions(store)
    for tid, n, slow in sup:
        task = st.tasks[tid]
        assert task.state is TaskState.verified
        (ok,) = [a for a in task.attempts if a.outcome == "ok"]
        assert ok.backup and ok.machine_key != slow and ok.n == n + 1
        out = store.job_dir(RUN) / TASKS_DIR / tid
        assert (out / "machine.txt").read_text() == ok.machine_key
        assert (out / "out.txt").read_text() == f"{tid} attempt {ok.n}\n"
        skips = [d for d in ds if d["kind"] == "skip" and d["target"] == slow]
        assert len(skips) == 1 and f"{tid} attempt {n} on {slow} is superseded" in (
            skips[0]["reason"]), skips
        assert skips[0]["numbers"] == {"attempt": float(n), "superseded": 1.0}
        assert not [d for d in ds if d["kind"] in ("destroy", "release")
                    and d["target"] == slow and d["numbers"].get("strike")]
        assert st.machines[slow].consecutive_task_failures == 0
        w = next(w for w in world.workers.values() if w.key == slow)
        assert (tid, n) not in w.done  # dropped before it delivered
    backups = [d for d in ds if d["kind"] == "assign" and d["numbers"].get("backup") == 1.0]
    assert [b["reason"].split(":")[0] for b in backups] == [
        f"backup of {tid} attempt {n} on {slow}" for tid, n, slow in sup]
    # the first superseded machine: released by the hand-off tick that superseded it
    tid, n, slow = sup[0]
    (skip,) = [d for d in ds if d["kind"] == "skip" and d["target"] == slow]
    rel = [d for d in ds if d["kind"] == "release" and d["target"] == slow]
    assert rel and rel[0]["at"] == skip["at"] and rel[0].get("tick") == "handoff"
    assert "is idle and no task is pending" in rel[0]["reason"]
    w = next(w for w in world.workers.values() if w.key == slow)
    assert w.assign is not None and w.assign.action == "release" and w.end_reason == "released"
    s = fe.summarize_run(fe.load_run(store.job_dir(RUN)))
    assert s["tail"]["backups"] == 2 and s["tail"]["superseded"] == 2, s["tail"]


def test_loop_late_result_of_superseded_attempt_is_ignored(tmp_path: Path) -> None:
    """The 3060's in-task rate under-reports its speed (a third of it), so the loop predicts its
    task ends far later than it does and backs it up on the 4090; the backup verifies first and
    supersedes it. Its worker reads its assignment only every 15 min while busy, so it never
    sees that, finishes the superseded attempt and uploads the result a few seconds later,
    while the run is still live. The loop never reads that result: the task keeps the backup's
    output, the attempt stays superseded, nothing is struck or failed, and the supersede is
    logged once."""
    world = _tail_world(slow_s=170.0)
    world.rate_scale_by_key = {"m01": 1 / 3}
    world.busy_poll_s, world.idle_poll_s = 900.0, 2.0
    fs = FleetStore(world.r2, RUN)
    late_key = fs.result_json_key("t0", 1)
    landed: list[float] = []
    reads_after: list[str] = []
    orig_put, orig_get, orig_head = world.s3.put_url, world.s3.get_object, world.s3.head_object

    def put_url(url: str, data: bytes) -> None:
        orig_put(url, data)
        if late_key in url and not landed:
            landed.append(world.t)

    def get_object(Bucket: str, Key: str) -> Any:
        if landed and Key == late_key:
            reads_after.append(Key)
        return orig_get(Bucket=Bucket, Key=Key)

    def head_object(Bucket: str, Key: str) -> Any:
        if landed and Key == late_key:
            reads_after.append(Key)
        return orig_head(Bucket=Bucket, Key=Key)

    world.s3.put_url = put_url  # type: ignore[method-assign]
    world.s3.get_object = get_object  # type: ignore[method-assign]
    world.s3.head_object = head_object  # type: ignore[method-assign]
    store, st = _tail_run(tmp_path, world, n_tasks=4, max_machines=3)
    assert _superseded(st) == [("t0", 1, "m01")], st.tasks
    w = next(w for w in world.workers.values() if w.key == "m01")
    assert ("t0", 1) in w.done  # it did deliver, late
    assert late_key in world.s3.blobs
    ds = _decisions(store)
    (skip,) = [d for d in ds if d["kind"] == "skip" and "superseded" in d["reason"]]
    stop = next(d for d in ds if d["kind"] == "stop_all")
    # it landed after the supersede and before the run's stop: the loop was live and saw it
    sup_t = datetime.fromisoformat(skip["at"]).timestamp() - T0
    stop_t = datetime.fromisoformat(stop["at"]).timestamp() - T0
    assert landed and sup_t < landed[0] < stop_t, (landed, sup_t, stop_t)
    assert reads_after == []  # never read, never downloaded
    task = st.tasks["t0"]
    assert [a.outcome for a in task.attempts if a.n == 1] == ["superseded"]
    (ok,) = [a for a in task.attempts if a.outcome == "ok"]
    assert ok.backup
    assert (store.job_dir(RUN) / TASKS_DIR / "t0" / "machine.txt").read_text() == ok.machine_key
    assert not [d for d in ds if d["numbers"].get("strike")]
    assert st.machines["m01"].consecutive_task_failures == 0
    assert all(t.state is TaskState.verified for t in st.tasks.values())


# ------------------------------------------------------------- Task 15: cross-run rate priors


def _priors_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The rate memo on, at this test's own file (conftest keeps it off)."""
    path = tmp_path / "fleet-rates.jsonl"
    monkeypatch.setenv(fleet_priors.PRIORS_SWITCH_ENV, "1")
    monkeypatch.setenv(fleet_priors.PRIORS_FILE_ENV, str(path))
    return path


def _spy_decide_priors(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, bool]]:
    """Every decide call: the ``priors`` it was given, and whether a hand-off tick made it."""
    seen: list[tuple[Any, bool]] = []
    handing_off = [False]
    real_decide = loop_mod.decide
    real_handoff = loop_mod.FleetLoop._handoff_tick

    def spy_decide(sp: FleetSpec, st: FleetState, offers: Any, now: datetime, **kw: Any) -> Any:
        seen.append((kw.get("priors", "absent"), handing_off[0]))
        return real_decide(sp, st, offers, now, **kw)

    def spy_handoff(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> Any:
        handing_off[0] = True
        try:
            return real_handoff(self, *a, **kw)
        finally:
            handing_off[0] = False

    monkeypatch.setattr(loop_mod, "decide", spy_decide)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", spy_handoff)
    return seen


def test_loop_loads_priors_once_and_passes_them_to_both_tick_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Optimise mode: the priors are read once, after the spec loads and before the first tick,
    and every decide -- scheduled and hand-off ticks alike -- gets that same map. One log line
    names them (Gmodmult/s for a modmult metric)."""
    world = _opt_world()
    store, spec = _setup(tmp_path, world, n_tasks=16, budget=4.5, mode=FleetMode.optimize,
                         accelerators=None, machines=None, max_machines=8,
                         cycles_metric="modmults")
    loaded = {"rtx_3090": Prior(cps=0.712e9, runs=2, newest=datetime(2026, 12, 16,
                                                                     tzinfo=timezone.utc)),
              "rtx_4090": Prior(cps=1.5e9, runs=1, newest=datetime(2026, 12, 15,
                                                                   tzinfo=timezone.utc))}
    loads: list[tuple[FleetSpec, datetime]] = []

    def load(sp: FleetSpec, now: datetime, path: Path | None = None) -> dict[str, Prior]:
        loads.append((sp, now))
        return loaded

    monkeypatch.setattr(loop_mod, "load_priors", load)
    seen = _spy_decide_priors(monkeypatch)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert len(loads) == 1
    assert loads[0][0].run_id == RUN and loads[0][0].digest() == spec.digest()
    assert loads[0][1].timestamp() == pytest.approx(T0, abs=1.0)  # at the start
    assert seen and seen[0][0] == loaded
    assert all(p is seen[0][0] for p, _ in seen), {id(p) for p, _ in seen}  # read once
    assert any(h for _, h in seen) and any(not h for _, h in seen)  # both tick kinds
    err = capsys.readouterr().err
    (line,) = [ln for ln in err.splitlines() if "fleet priors" in ln and "Gmodmult/s" in ln]
    assert "rtx_4090 1.5 Gmodmult/s (1 run)" in line
    assert "rtx_3090 0.712 Gmodmult/s (2 runs)" in line
    assert line.index("rtx_4090") < line.index("rtx_3090")  # fastest first


def test_loop_fixed_mode_reads_no_priors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _handoff_world()
    store, _ = _setup(tmp_path, world, n_tasks=6, machines=2)

    def load(*a: Any, **kw: Any) -> Any:
        raise AssertionError("fixed mode must not read priors")

    monkeypatch.setattr(loop_mod, "load_priors", load)
    seen = _spy_decide_priors(monkeypatch)
    _run(world, store, tmp_path)
    assert store.read_manifest(RUN).status is JobState.succeeded
    assert seen and all(not p for p, _ in seen)
    assert any(h for _, h in seen)


@pytest.mark.parametrize("metric, priors, want", [
    ("modmults", {}, "no priors for this workload"),
    (None, {"rtx_3090": Prior(cps=12.5, runs=3,
                              newest=datetime(2026, 12, 16, tzinfo=timezone.utc))},
     "rtx_3090 12.5 cycles/s (3 runs)"),
])
def test_loop_logs_its_priors_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    metric: str | None, priors: dict[str, Prior], want: str,
) -> None:
    world = _opt_world()
    store, _ = _setup(tmp_path, world, n_tasks=4, budget=4.5, mode=FleetMode.optimize,
                      accelerators=None, machines=None, max_machines=4, cycles_metric=metric)
    monkeypatch.setattr(loop_mod, "load_priors", lambda sp, now, path=None: priors)
    _run(world, store, tmp_path, max_ticks=1)
    lines = [ln for ln in capsys.readouterr().err.splitlines() if "fleet priors" in ln]
    assert len(lines) == 1 and want in lines[0], lines


def test_loop_records_the_run_s_rates_at_its_end_in_both_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """At the run's end -- the state final and persisted, the manifest written -- the loop
    records the run's measured rates, once, fixed and optimise mode alike; the next optimise
    run of the workload reads them back."""
    memo = _priors_on(tmp_path, monkeypatch)
    calls: list[tuple[FleetSpec, FleetState, Any]] = []
    real = loop_mod.record_run

    def spy(sp: FleetSpec, st: FleetState, now: datetime, path: Path | None = None,
            **kw: Any) -> bool:
        on_disk = FleetState.model_validate_json((store.job_dir(RUN) / STATE_FILE).read_text())
        calls.append((sp, st, (on_disk == st, store.read_manifest(RUN).status)))
        return real(sp, st, now, path, **kw)

    monkeypatch.setattr(loop_mod, "record_run", spy)
    home = tmp_path / "fixed"
    home.mkdir()
    world = World()
    store, spec = _setup(home, world)
    _run(world, store, home)
    assert store.read_manifest(RUN).status is JobState.succeeded
    ((sp, st, (persisted, status)),) = calls
    assert sp.run_id == RUN and st.stopped_reason is not None
    assert persisted and status is JobState.succeeded  # after the state and the manifest
    (line,) = [json.loads(ln) for ln in memo.read_text().splitlines()]
    assert (line["run_id"], line["mode"], list(line["models"])) == (RUN, "fixed", ["rtx_4090"])
    assert line["models"]["rtx_4090"]["machines"] == 2
    err = capsys.readouterr().err
    assert any("fleet priors" in ln and "recorded" in ln for ln in err.splitlines()), err

    # optimise mode: recorded too (the same run id as above, so into a memo of its own: a run
    # is never recorded twice), and read back by the next run of the same workload
    memo = tmp_path / "fleet-rates-optimize.jsonl"
    monkeypatch.setenv(fleet_priors.PRIORS_FILE_ENV, str(memo))
    home = tmp_path / "optimize"
    home.mkdir()
    world = _opt_world()
    store, opt = _setup(home, world, n_tasks=16, budget=4.5, mode=FleetMode.optimize,
                        accelerators=None, machines=None, max_machines=8)
    _run(world, store, home)
    assert store.read_manifest(RUN).status is JobState.succeeded
    assert len(calls) == 2
    (line,) = [json.loads(ln) for ln in memo.read_text().splitlines()]
    assert line["mode"] == "optimize" and line["run_id"] == RUN
    assert line["key"] == fleet_priors.workload_key(opt) == fleet_priors.workload_key(spec)
    back = fleet_priors.load_priors(opt, datetime.fromisoformat(line["ended_at"]))
    assert set(back) == set(line["models"]) and len(back) >= 2
    assert all(p.runs >= 1 and p.cps > 0 for p in back.values())


@pytest.mark.parametrize("how", ["raises", "false"])
def test_a_failed_record_never_changes_how_the_run_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    how: str,
) -> None:
    """The memo is advisory: a record_run that raises or writes nothing leaves the run's status,
    end_reason, teardown status and end time exactly as a run that recorded."""
    def end_of(home: Path) -> tuple[Any, ...]:
        home.mkdir()
        world = World()
        store, _ = _setup(home, world)
        _run(world, store, home)
        m = store.read_manifest(RUN)
        return (m.status, m.end_reason, m.teardown_status, m.teardown_detail, m.ended_at,
                m.fleet.spent_usd if m.fleet else None)

    _priors_on(tmp_path, monkeypatch)
    recorded = end_of(tmp_path / "recorded")
    assert recorded[0] is JobState.succeeded

    def broken(*a: Any, **kw: Any) -> bool:
        if how == "raises":
            raise OSError("disk full")
        return False

    monkeypatch.setattr(loop_mod, "record_run", broken)
    capsys.readouterr()
    assert end_of(tmp_path / how) == recorded
    err = capsys.readouterr().err
    assert any("fleet priors" in ln and "not recorded" in ln for ln in err.splitlines()), err


# ------------------------------------------------------------------------------- live runs (Task 5)


def _r2_transcript(world: World) -> list[str]:
    """Every call the loop makes to the bucket through its client, in order: the operation, the
    key, a conditional read's ETag, a PUT's body digest (the lab version masked, so a release
    does not move the pin). The workers' pre-signed reads and writes are not the loop's and are
    left out."""
    import lab

    calls: list[str] = []
    s3 = world.s3

    def wrap(name: str) -> None:
        orig = getattr(s3, name)

        def call(*a: Any, **kw: Any) -> Any:
            key = kw.get("Key", a[2] if name in ("upload_file", "download_file") and len(a) > 2
                         else "")
            body = kw.get("Body")
            line = f"{name} {key}"
            if body is not None:
                data = body if isinstance(body, bytes) else str(body).encode()
                data = data.replace(lab.__version__.encode(), b"<lab-version>")
                line += f" {hashlib.sha256(data).hexdigest()}"
            if kw.get("IfNoneMatch") is not None:
                line += f" if-none-match {kw['IfNoneMatch']}"
            calls.append(line)
            return orig(*a, **kw)

        setattr(s3, name, call)

    for name in ("get_object", "put_object", "head_object", "list_objects_v2", "delete_object",
                 "upload_file", "download_file", "generate_presigned_url"):
        wrap(name)
    return calls


def _static_transcript(home: Path, kind: str) -> dict[str, Any]:
    """A static run end to end, as digests of its R2 calls and its decisions: ``fixed``, the
    fleet of :func:`test_loop_end_to_end_fixed_fleet_with_fakes`; ``optimize``, the market of
    :func:`test_loop_end_to_end_optimise_with_fakes` with workers on the real worker's poll
    cadence and a status that lags its result (so hand-off ticks retry); ``fixed_offgrid``,
    the fixed fleet with machines that boot in 47 s, off the 30 s tick grid, so each gets its
    first task from the poll's hand-off on boot (review M-3: the other two boot at exactly
    60 s, on a tick). Hand-off ticks on."""
    if kind == "fixed":
        world = World()
        store, _ = _setup(home, world)
    elif kind == "fixed_offgrid":
        world = World(boot_s=47.0)
        store, _ = _setup(home, world)
    else:
        world = _opt_world()
        world.idle_poll_s, world.busy_poll_s, world.status_lag_s = 5.0, 10.0, 6.0
        store, _ = _setup(home, world, n_tasks=16, budget=4.5, mode=FleetMode.optimize,
                          accelerators=None, machines=None, max_machines=8)
    calls = _r2_transcript(world)
    _run(world, store, home)
    decisions = (store.job_dir(RUN) / DECISIONS_FILE).read_text()
    return {
        "r2_calls": len(calls),
        "r2_digest": hashlib.sha256("\n".join(calls).encode()).hexdigest(),
        "decisions": len(decisions.splitlines()),
        "decisions_digest": hashlib.sha256(decisions.encode()).hexdigest(),
        "status": store.read_manifest(RUN).status.value,
    }


def test_static_run_is_byte_identical(tmp_path: Path) -> None:
    """Spec 3.8 (Review Focus 4): a run without a referee is untouched -- no R2 key under
    ``fleet/<run>/live/``, no ``live_`` field in any assignment, no ``live`` block in its
    manifest, and its R2 traffic and decisions exactly those pinned before the loop learned live
    runs (``fleet_pin.LOOP_STATIC_PIN_PATH``, taken at 46cca3e)."""
    from fleet_pin import load_loop_static_pin

    pin = load_loop_static_pin()
    for kind in ("fixed", "optimize", "fixed_offgrid"):
        home = tmp_path / kind
        home.mkdir()
        assert _static_transcript(home, kind) == pin[kind], kind
    firsts: dict[str, Any] = {}  # the off-grid world does exercise the hand-off on boot
    for line in JobStore(tmp_path / "fixed_offgrid" / "runs").job_dir(RUN).joinpath(
            DECISIONS_FILE).read_text().splitlines():
        d = json.loads(line)
        if d["kind"] == "assign":
            firsts.setdefault(d["target"], d)
    assert firsts and all(d.get("tick") == "handoff" for d in firsts.values()), firsts
    world = World()
    other = tmp_path / "b"
    other.mkdir()
    store, _ = _setup(other, world)
    calls = _r2_transcript(world)
    _run(world, store, other)
    assert not [c for c in calls if f"fleet/{RUN}/live/" in c]
    assert not [k for k in world.s3.blobs if "/live/" in k]
    fs = FleetStore(world.r2, RUN)
    for key, body in world.s3.blobs.items():
        if key.endswith("/assignment.json"):
            assert b"live_" not in body, key
    assert body is not None and fs.assign_key("m01") in world.s3.blobs
    m = store.read_manifest(RUN)
    assert m.fleet is not None and m.fleet.live is None
    assert "live" not in m.fleet.model_dump(mode="json")
    assert not (store.job_dir(RUN) / "live").exists()


#: The loop tests' referee: counts messages whose payload is ``{"bump": true}``; ``public`` is
#: the count, so each bump is a new version; done once it reaches the run's single-valued grid
#: key ``goal`` (R-P1: the run's ``params``). Its tally is a dataclass under postponed
#: annotations: the loader must register the module, or the class cannot be built at load.
#: ``FAIL_AT``: the call (the initial one is 1) that raises.
REFEREE_SRC = '''\
"""A counting referee (the loop tests')."""
from __future__ import annotations

from dataclasses import dataclass

FAIL_AT = {fail_at}


@dataclass
class Tally:
    n: int
    calls: int


def referee(state, messages, params):
    t = Tally(0, 0) if state is None else Tally(state["n"], state["calls"])
    t.calls += 1
    if t.calls == FAIL_AT:
        raise RuntimeError("referee bug on call %d" % t.calls)
    verdicts = []
    for m in messages:
        bump = m["payload"].get("bump") is True
        t.n += bump
        verdicts.append({{"accepted": bump}})
    done = t.n >= int(params["goal"])
    summary = {{"n": t.n, "calls": t.calls}}
    for i in range(int(params.get("pad", 0))):  # a summary too long for an end_reason
        summary["k%03d" % i] = "v" * 12
    return {{"state": {{"n": t.n, "calls": t.calls}}, "public": {{"n": t.n}},
            "verdicts": verdicts, "done": done, "reason": "n reached %d" % t.n if done else "",
            "summary": summary}}
'''
BUMP: dict[str, Any] = {"bump": True}


def _live_world(**kw: Any) -> World:
    world = World(**kw)
    world.step_s = 1.0  # the worker checks its LAB_LIVE_OUT at least every second
    return world


def _live_setup(tmp_path: Path, world: World, *, goal: int = 100, fail_at: int = 0,
                n_tasks: int = 3, extra: Sequence[str] = (),
                **kw: Any) -> tuple[JobStore, FleetSpec]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "referee.py").write_text(REFEREE_SRC.format(fail_at=fail_at))
    return _setup(tmp_path, world, n_tasks=n_tasks, referee="referee.py:referee",
                  live_poll_s=2.0, common=[f"goal={goal}", *extra], **kw)


def _r2_live_log(world: World) -> bytes:
    """The run's live log as mirrored to R2: its chunks, in order."""
    prefix = f"fleet/{RUN}/live/log/"
    return b"".join(world.s3.blobs[k] for k in sorted(world.s3.blobs) if k.startswith(prefix))


def _live_calls(store: JobStore) -> list[dict[str, Any]]:
    p = store.job_dir(RUN) / "live" / "log.jsonl"
    return [d for d in (json.loads(ln) for ln in p.read_text().splitlines())
            if d["kind"] == "call"]


def _delivered_ids(store: JobStore) -> list[tuple[str, int, int]]:
    return [tuple(i) for c in _live_calls(store) for i in c["ids"]]  # type: ignore[misc]


def _t_of_iso(at: str) -> float:
    return datetime.fromisoformat(at).timestamp() - T0


def test_live_run_publishes_v0_before_the_first_rent(tmp_path: Path) -> None:
    """Spec 3.4.1: version 0 is in R2 before the first machine is rented; a live run's ``run``
    assignments carry the state's pre-signed GET, the attempt's own outbox PUT and the poll
    interval (3.9), its idle ones none of them."""
    world = _live_world()
    store, _ = _live_setup(tmp_path, world)
    fs = FleetStore(world.r2, RUN)
    at_create: list[bytes | None] = []
    world.on_create.append(lambda kw: at_create.append(world.s3.blobs.get(fs.live_state_key())))
    assigns = _record_writes(world, fs.assign_key("m01"))
    _run(world, store, tmp_path)

    assert at_create and at_create[0] is not None
    v0 = json.loads(at_create[0])
    assert v0["version"] == 0 and v0["public"] == {"n": 0} and v0["published_at"]
    runs = [Assignment.model_validate_json(b) for _, b in assigns]
    run = [a for a in runs if a.action == "run"]
    assert run
    for a in run:
        assert a.task is not None and a.attempt is not None
        assert a.live_state_url and fs.live_state_key() in a.live_state_url
        assert "method=get_object" in a.live_state_url
        assert a.live_outbox_put_url and "method=put_object" in a.live_outbox_put_url
        assert fs.live_outbox_key(a.task.task_id, a.attempt) in a.live_outbox_put_url
        assert a.live_poll_s == 2.0
    for _, body in assigns:
        if json.loads(body)["action"] != "run":
            assert b"live_" not in body


def test_message_to_new_version_round_trip(tmp_path: Path) -> None:
    """Spec 3.3-3.4: a task writes a bump at t; the loop publishes version 1 within one live
    poll (the pass takes no simulated time), and the worker holding the attempt sees it within
    one more; the message reaches the referee once."""
    world = _live_world()
    world.live_script = {"t0": [(20.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world)
    fs = FleetStore(world.r2, RUN)
    states = _record_writes(world, fs.live_state_key())
    _run(world, store, tmp_path)

    (written,) = [(t, seq, at) for t, seq, at in world.live_written_log if t == "t0"]
    t_w = written[2]
    v1 = [c for c in _live_calls(store) if c["version"] == 1]
    assert v1 and v1[0]["ids"] == [["t0", 1, 1]]
    t_p = _t_of_iso(v1[0]["at"])
    assert 0 <= t_p - t_w <= 2.0 + 1e-6, (t_w, t_p)
    published = [json.loads(b) for _, b in states]
    assert [d["version"] for d in published] == [0, 1]
    assert _t_of_iso(published[1]["published_at"]) == t_p
    machine = next(a.machine_key for a in _state(store).tasks["t0"].attempts)
    seen = [at for key, v, at in world.live_seen_log if key == machine and v == 1]
    assert seen and 0 <= seen[0] - t_p <= 2.0 + 1e-6, (t_p, seen)
    assert _delivered_ids(store) == [("t0", 1, 1)]
    live = json.loads((store.job_dir(RUN) / "live" / "state.json").read_text())
    assert live["version"] == 1 and live["public"] == {"n": 1}


def _destroy_times(world: World) -> list[tuple[int, float]]:
    out: list[tuple[int, float]] = []
    orig = world.destroy_instance

    def destroy_instance(**kw: Any) -> dict[str, Any]:
        out.append((kw["id"], world.t))
        return orig(**kw)

    world.destroy_instance = destroy_instance  # type: ignore[method-assign]
    return out


def test_goal_ends_the_run_succeeded_and_destroys_at_once(tmp_path: Path) -> None:
    """Spec 3.6, R-P8: ``done`` stops the run the way a cancel does -- every machine destroyed
    on the tick that follows at once, without waiting for the tasks they run -- and it ends
    ``succeeded``, the unfinished tasks neither failed nor retried."""
    world = _live_world()
    world.live_script = {"t0": [(30.0, BUMP)], "t1": [(30.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, goal=2, n_tasks=4, machines=2)
    destroys = _destroy_times(world)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.end_reason is not None
    assert m.end_reason.startswith("goal reached: n reached 2; ")
    assert m.end_reason.endswith("0/4 tasks verified, the rest not needed")
    assert m.teardown_status == "succeeded", m.teardown_detail
    _assert_not_a_dead_loop(m)
    (done,) = [c for c in _live_calls(store) if c["done"]]
    t_done = _t_of_iso(done["at"])
    ours = [(i, t) for i, t in destroys if i not in (FOREIGN_ID, SIBLING_ID)]
    assert ours and min(t for _, t in ours) == t_done  # the stop is applied at once
    assert world.ours() == []
    st = _state(store)
    assert m.fleet is not None and m.fleet.tasks_failed == 0
    assert all(t.state is not TaskState.failed for t in st.tasks.values())
    assert all(len(t.attempts) <= 1 for t in st.tasks.values())  # nothing retried
    assert st.stopped_reason is not None and st.stopped_reason.startswith("goal reached: ")
    # both bumps reached the referee in one pass: one call, one new version
    assert m.fleet.live is not None and m.fleet.live.done and m.fleet.live.version == 1


def test_no_result_is_checked_once_the_goal_is_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 3.6: results that arrive after ``done`` are not verified. The bump is written as
    the task ends, so its result lands with it, before the pass that reaches the goal, and is
    read by the tick that applies the stop (the result poll is off: only scheduled ticks read
    results) -- which checks nothing."""
    world = _live_world(task_s=120.0)
    world.live_script = {"t0": [(120.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, goal=1, n_tasks=2, machines=1)
    started: list[float] = []
    real = loop_mod.FleetLoop._start_check

    def spy(self: loop_mod.FleetLoop, rkey: Any, r: Any) -> Any:
        started.append(world.t)
        return real(self, rkey, r)

    monkeypatch.setattr(loop_mod.FleetLoop, "_start_check", spy)
    _run(world, store, tmp_path, result_poll_s=None)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.end_reason == "goal reached: n reached 1; 0/2 tasks verified, the rest not needed"
    rec = FleetStore(world.r2, RUN).read_result("t0", 1)
    assert rec is not None  # the result did land
    assert started == []


def test_all_tasks_verified_without_goal_is_failed(tmp_path: Path) -> None:
    """Spec 3.6: the planned work ran out before the goal: ``failed``, naming the referee's
    summary."""
    world = _live_world()
    world.live_script = {f"t{i}": [(10.0, BUMP)] for i in range(3)}
    store, _ = _live_setup(tmp_path, world, goal=100, n_tasks=3)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert m.end_reason is not None
    assert m.end_reason.startswith("goal not reached: all 3 tasks verified; "), m.end_reason
    summary = json.loads(m.end_reason.split("; ", 1)[1])
    assert summary["n"] == 3
    assert m.teardown_status == "succeeded"
    _assert_not_a_dead_loop(m)
    assert sorted(_delivered_ids(store)) == [("t0", 1, 1), ("t1", 1, 1), ("t2", 1, 1)]


def test_goal_reached_by_the_last_archive_succeeds(tmp_path: Path) -> None:
    """The last task's message reaches the loop only in its result archive (every outbox PUT
    of it fails), after which every task is verified and the decision core stops the run: the
    loop still gives it to the referee before it records the end, and the goal it reaches
    counts."""
    world = _live_world()
    world.live_script = {f"t{i}": [(10.0, BUMP)] for i in range(3)}
    world.outbox_put_fails = {"t2"}
    store, _ = _live_setup(tmp_path, world, goal=3, n_tasks=3, machines=2)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.end_reason == "goal reached: n reached 3; 3/3 tasks verified, the rest not needed"
    assert sorted(_delivered_ids(store)) == [("t0", 1, 1), ("t1", 1, 1), ("t2", 1, 1)]


def test_referee_fault_stops_failed_without_strike(tmp_path: Path) -> None:
    """Spec 3.2 (Review Focus 3): a referee that raises stops the run ``failed`` with the fault
    named, strikes no machine, and leaves no machine running."""
    world = _live_world()
    world.live_script = {"t0": [(20.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, fail_at=2)
    destroys = _destroy_times(world)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert m.end_reason is not None
    assert m.end_reason.startswith(
        "referee fault: referee raised RuntimeError: referee bug on call 2"), m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    _assert_not_a_dead_loop(m)
    assert world.ours() == []
    memo = DeadHostMemo.for_home(store.home)
    assert all(memo.strikes(machine_key("vast", 1000 + i)) == 0 for i in range(1, 5))
    (written,) = [at for t, _, at in world.live_written_log if t == "t0"]
    ours = [t for i, t in destroys if i not in (FOREIGN_ID, SIBLING_ID)]
    assert ours and min(ours) <= written + 2.0 + 1e-6  # destroyed at once, mid-task
    assert _live_calls(store)[-1]["version"] == 0  # the faulted call committed nothing


@pytest.mark.parametrize("how", ["missing file", "initial call raises", "not a function",
                                 "corrupt live state"])
def test_referee_that_cannot_start_refuses_the_run(tmp_path: Path, how: str) -> None:
    """Anything that keeps the referee from starting -- its file, its first call, live files
    this lab did not write -- refuses the run before anything is rented (R27)."""
    world = _live_world()
    store, _ = _live_setup(tmp_path, world, fail_at=1 if how == "initial call raises" else 0)
    if how == "missing file":
        (tmp_path / "repo" / "referee.py").unlink()
    elif how == "not a function":
        (tmp_path / "repo" / "referee.py").write_text("referee = 3\n")
    elif how == "corrupt live state":
        (store.job_dir(RUN) / "live").mkdir()
        (store.job_dir(RUN) / "live" / "state.json").write_text("{not json")
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert m.end_reason is not None
    assert m.end_reason.startswith(f"{loop_mod.NEVER_STARTED_PREFIX}: referee referee.py:referee"
                                   ), m.end_reason
    assert world.calls_named("create_instance") == []
    assert m.teardown_status == "succeeded"
    assert FleetStore(world.r2, RUN).live_state_key() not in world.s3.blobs


def test_a_restart_after_the_referee_file_changed_is_refused(tmp_path: Path) -> None:
    """M-1: a loop restarted over an edited referee file would judge with new code under old
    state; it refuses and names the file."""
    world = _live_world()
    world.live_script = {"t0": [(10.0, BUMP)], "t1": [(10.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, n_tasks=3)
    _run(world, store, tmp_path, max_ticks=4)
    ref = tmp_path / "repo" / "referee.py"
    ref.write_text(ref.read_text() + "\n# edited mid-run\n")
    _run(world, store, tmp_path)
    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert m.end_reason is not None and "referee.py" in m.end_reason \
        and "changed" in m.end_reason, m.end_reason


def test_a_restart_with_the_live_files_gone_is_refused(tmp_path: Path) -> None:
    """M-3: machines were rented but live/state.json is gone: starting fresh would publish
    version 0 under workers holding a later one. Refuse."""
    import shutil

    world = _live_world()
    world.live_script = {"t0": [(10.0, BUMP)], "t1": [(10.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, n_tasks=3)
    _run(world, store, tmp_path, max_ticks=4)
    shutil.rmtree(store.job_dir(RUN) / "live")
    _run(world, store, tmp_path)
    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert m.end_reason is not None and "live/state.json" in m.end_reason, m.end_reason
    assert not (store.job_dir(RUN) / "live" / "state.json").exists()


def test_archive_messages_delivered_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Spec 3.3.4 (Review Focus 2): t0's outbox PUTs all fail, so its result's
    ``live_out.jsonl`` delivers its messages; t1's fail while it runs and its last one lands,
    so the loop reads the same messages twice -- the outbox first (results are read only on
    scheduled ticks here, after the tick's live pass), then the archive -- and gives each to
    the referee once."""
    world = _live_world()
    world.live_script = {"t0": [(10.0, BUMP), (20.0, BUMP)], "t1": [(10.0, BUMP), (20.0, BUMP)]}
    world.outbox_put_fails = {"t0"}
    world.outbox_put_fails_running = {"t1"}
    store, _ = _live_setup(tmp_path, world, n_tasks=3)
    offered: list[tuple[tuple[str, int, int], bool]] = []
    real = loop_mod.LiveRun.deliver

    def spy(self: Any, messages: Any, now: datetime) -> Any:
        offered.extend((m.ident, m.read_at is not None) for m in messages)
        return real(self, messages, now)

    monkeypatch.setattr(loop_mod.LiveRun, "deliver", spy)
    _run(world, store, tmp_path, result_poll_s=None)

    ids = _delivered_ids(store)
    assert sorted(ids) == [("t0", 1, 1), ("t0", 1, 2), ("t1", 1, 1), ("t1", 1, 2)]
    assert len(ids) == len(set(ids))
    assert {(i, o) for i, o in offered if i[0] == "t0"} == {(("t0", 1, 1), False),
                                                             (("t0", 1, 2), False)}
    for seq in (1, 2):  # t1: offered from its outbox and again from its archive
        assert (("t1", 1, seq), True) in offered and (("t1", 1, seq), False) in offered
    m = store.read_manifest(RUN)
    assert m.fleet is not None and m.fleet.live is not None
    assert m.fleet.live.messages == 4 and m.fleet.live.summary["n"] == 4


def test_a_rerun_attempts_reused_seq_reaches_the_referee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Endphase finding (2026-12-22): a worker that restarts before its result is delivered runs
    the attempt again from scratch, numbering its lines from 1 again, and its outbox replaces
    the first run's at the same URL. The re-run's seq 1 (another payload) reaches the referee
    once -- from its outbox, not again from its archive -- the first run's seq 1 is not given
    twice, and the loop logs and counts it (it used to be dropped without a trace)."""
    world = _live_world()
    world.live_script = {"t0": [(10.0, {"bump": True, "run": 1}),
                                (30.0, {"bump": True, "run": 2})]}
    store, _ = _live_setup(tmp_path, world, n_tasks=3)
    real = SimWorker._live_upload

    def restart_then_upload(self: SimWorker, a: Assignment, now: float, *, final: bool) -> None:
        if len(self.live_lines) == 2 and self.live_msgs[0]["payload"].get("run") == 1:
            # the restart: LAB_RUN_DIR wiped, the re-run's first line is seq 1 again
            self.live_lines = self.live_lines[1:]
            self.live_msgs = [{**self.live_msgs[1], "seq": 1}]
        real(self, a, now, final=final)

    monkeypatch.setattr(SimWorker, "_live_upload", restart_then_upload)
    _run(world, store, tmp_path)

    calls = [c for c in _live_calls(store) if c["ids"]]
    assert [i for c in calls for i in c["ids"]] == [["t0", 1, 1], ["t0", 1, 1]]
    shas = [d for c in calls for d in c["payload_sha256"]]
    assert len(set(shas)) == 2
    state = json.loads((store.job_dir(RUN) / "live" / "state.json").read_text())
    assert state["rerun_messages"] == 1 and state["referee_state"]["n"] == 2
    m = store.read_manifest(RUN)
    assert m.fleet is not None and m.fleet.live is not None and m.fleet.live.messages == 2
    err = capsys.readouterr().err
    assert ("live: 1 message(s) had the same (task, attempt, seq) as another delivered message "
            "but another payload (a re-run of the attempt, or a task that rewrote its "
            "LAB_LIVE_OUT): each given to the referee (1 in the run)") in err


def test_restarted_loop_keeps_versions_and_delivers_nothing_twice(tmp_path: Path) -> None:
    """Spec 3.7 (Review Focus 2): a loop restarted mid-run republishes the version it left
    (same document, never version 0 again), re-reads every outbox in flight and gives the
    referee nothing it already had; the R2 log mirror carries each line once."""
    world = _live_world()
    world.live_script = {"t0": [(10.0, BUMP), (100.0, BUMP)], "t1": [(10.0, BUMP), (100.0, BUMP)],
                         "t2": [(10.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, n_tasks=3)
    fs = FleetStore(world.r2, RUN)
    states = _record_writes(world, fs.live_state_key())
    _run(world, store, tmp_path, max_ticks=6)
    first = len(states)
    before = json.loads((store.job_dir(RUN) / "live" / "state.json").read_text())
    assert 1 <= before["version"] < 5, before["version"]
    _run(world, store, tmp_path)

    docs = [json.loads(b) for _, b in states]
    versions = [d["version"] for d in docs]
    assert versions == sorted(versions) and versions[0] == 0
    assert docs[first] == docs[first - 1]  # the restart republished the version it left
    ids = _delivered_ids(store)
    assert len(ids) == len(set(ids)) == 5
    initial = [c for c in _live_calls(store) if not c["ids"]]
    assert len(initial) == 1  # the referee's initial call, once
    m = store.read_manifest(RUN)
    assert m.end_reason is not None and m.end_reason.startswith("goal not reached: all 3 ")
    assert _r2_live_log(world) == (store.job_dir(RUN) / "live" / "log.jsonl").read_bytes()


HOSTILE = b"HOSTILE-MARKER"


def test_hostile_outbox_does_not_crash_the_loop(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review Focus 1: a 6 MB outbox that is not JSON, one over the 6 MiB read limit, and one
    of 10,000 non-object messages never crash the loop or reach a log raw; their tasks'
    archives still deliver the valid lines; what was dropped is counted. The outbox over the
    limit is downloaded once, not on every pass."""
    world = _live_world()
    world.live_script = {
        "t0": [(10.0, BUMP)],
        "t1": [(10.0, BUMP)],
        "t2": [(10.0, BUMP), (11.0, HOSTILE * 400), (12.0, b'["' + HOSTILE + b'"]')],
    }
    big = (HOSTILE + b"{") * (6_000_000 // (len(HOSTILE) + 1))
    world.outbox_raw = {
        "t0": big[:6_000_000],
        "t1": b"x" * (7 << 20),
        "t2": json.dumps({"task_id": "t2", "attempt": 1, "dropped": 5, "messages": [
            {"seq": i % 7, "payload": HOSTILE.decode() * 3} for i in range(10_000)]}).encode(),
    }
    store, _ = _live_setup(tmp_path, world, n_tasks=3)
    fs = FleetStore(world.r2, RUN)
    big_reads: list[float] = []
    orig_get = world.s3.get_object

    def get_object(Bucket: str, Key: str, **kw: Any) -> Any:
        if Key == fs.live_outbox_key("t1", 1) and len(world.s3.blobs.get(Key, b"")) > 1000:
            big_reads.append(world.t)
        return orig_get(Bucket=Bucket, Key=Key, **kw)

    world.s3.get_object = get_object  # type: ignore[method-assign]
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.end_reason is not None
    assert m.end_reason.startswith("goal not reached: all 3 tasks verified; "), m.end_reason
    assert sorted(_delivered_ids(store)) == [("t0", 1, 1), ("t1", 1, 1), ("t2", 1, 1)]
    assert m.fleet is not None and m.fleet.live is not None
    assert m.fleet.live.dropped >= 10_000
    assert len(big_reads) == 1, big_reads
    err = capsys.readouterr().err
    assert "tick failed" not in err and "live pass failed" not in err
    assert HOSTILE.decode() not in err
    for p in (store.job_dir(RUN) / DECISIONS_FILE, store.job_dir(RUN) / "live" / "log.jsonl"):
        assert HOSTILE not in p.read_bytes()


def test_lab_status_live_block(tmp_path: Path) -> None:
    """Spec 3.6: ``lab status``'s fleet block carries the live run's version, messages, the
    referee's summary and the latency figures; the run's live files are mirrored to R2."""
    from lab.core import _status_fields

    world = _live_world()
    world.live_script = {"t0": [(10.0, BUMP), (60.0, BUMP)], "t1": [(30.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, n_tasks=3)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    view = _status_fields(m, state=m.status.value, mirrored=False)["fleet"]["live"]
    assert view["version"] == 3 and view["messages"] == 3
    assert view["summary"]["n"] == 3
    assert view["done"] is False and view["dropped"] == 0
    for kind in ("up_s", "down_s", "pass_s"):
        assert view[kind]["n"] >= 1, (kind, view)
    assert 0 <= view["up_s"]["max_s"] <= 2.0 + 1e-6
    assert 0 <= view["down_s"]["max_s"] <= 2.0 + 1e-6
    fs = FleetStore(world.r2, RUN)
    local = store.job_dir(RUN) / "live"
    assert _r2_live_log(world) == (local / "log.jsonl").read_bytes()
    assert json.loads(world.s3.blobs[fs.live_referee_key()]) == json.loads(
        (local / "state.json").read_text())


@pytest.mark.parametrize("kind", ["verifier", "referee"])
def test_load_function_registers_the_module_for_dataclasses(tmp_path: Path, kind: str) -> None:
    """A verifier or referee file using ``@dataclass`` under ``from __future__ import
    annotations`` loads (the dataclass machinery looks its module up in ``sys.modules`` while
    the file executes); a file that fails to execute leaves nothing behind there."""
    (tmp_path / "f.py").write_text(
        "from __future__ import annotations\n\nfrom dataclasses import dataclass\n\n\n"
        "@dataclass\nclass Box:\n    v: int\n\n\ndef fn(*a):\n    return Box(1).v == 1\n")
    load = (loop_mod._load_verifier if kind == "verifier"
            else lambda repo, ref: loop_mod._load_function(repo, ref, "referee"))
    assert load(tmp_path, "f.py:fn")(tmp_path) is True
    (tmp_path / "bad.py").write_text("raise RuntimeError('at load')\n")
    before = set(sys.modules)
    with pytest.raises(RuntimeError, match="at load"):
        load(tmp_path, "bad.py:fn")
    assert set(sys.modules) == before
    with pytest.raises(ValueError, match=f"^{kind} 'nope' is not path/to/file.py:func"):
        loop_mod._load_function(tmp_path, "nope", kind)


def test_an_attempt_out_of_flight_has_its_outbox_read_once_more(tmp_path: Path) -> None:
    """Spec 3.3.4 (exactly once is at least once): a result that exits non-zero is never
    checked, so its archive is never read; its last outbox, PUT before the result, must still
    reach the referee. Here every read of that outbox fails until the loop has read the result
    (so the attempt is out of flight before any pass saw the outbox): the loop reads it once
    more after the attempt leaves flight."""
    world = _live_world()
    world.live_script = {"t0": [(10.0, BUMP)]}
    world.outbox_put_fails_running = {"t0"}  # only the last outbox lands, with the result
    world.fail_exit = {("t0", 1)}
    store, _ = _live_setup(tmp_path, world, n_tasks=2, machines=1)
    fs = FleetStore(world.r2, RUN)
    result_key, outbox_key = fs.result_json_key("t0", 1), fs.live_outbox_key("t0", 1)
    loop_read_result: list[float] = []
    orig_get = world.s3.get_object

    def get_object(Bucket: str, Key: str, **kw: Any) -> Any:
        if Key == result_key and Key in world.s3.blobs:
            loop_read_result.append(world.t)
        if Key == outbox_key and Key in world.s3.blobs and not loop_read_result:
            raise FakeVastError("R2 read timed out")
        return orig_get(Bucket=Bucket, Key=Key, **kw)

    world.s3.get_object = get_object  # type: ignore[method-assign]
    _run(world, store, tmp_path)

    st = _state(store)
    assert [a.outcome for a in st.tasks["t0"].attempts][:1] == ["failed"]
    assert ("t0", 1, 1) in _delivered_ids(store)


def test_down_latency_counts_no_version_older_than_the_attempt(tmp_path: Path) -> None:
    """R-P2: a down latency is a version's way from its publish to a worker running a task.
    A worker that reports the version it read before starting the task as a sighting -- version
    0, published a minute before the machine booted -- adds no latency: only versions published
    after the attempt was assigned are counted."""
    world = _live_world()
    world.prime_sighting = True
    world.live_script = {"t0": [(10.0, BUMP)], "t1": [(30.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, n_tasks=2)
    _run(world, store, tmp_path)

    assert any(v == 0 for _, v, _ in world.live_seen_log)  # reported, booted a minute late
    m = store.read_manifest(RUN)
    assert m.fleet is not None and m.fleet.live is not None
    down = m.fleet.live.down_s
    assert down.n >= 1 and down.max_s is not None and 0 <= down.max_s <= 2.0 + 1e-6, down


# -- fix round 1: the pass thread, a restart after the goal, the mirrors ------------------------


@pytest.mark.parametrize("slow", ["offer search", "state mirror"])
def test_a_slow_tick_does_not_delay_live_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slow: str
) -> None:
    """Spec 3.3.3 (review, fix round 1): the live passes run on their own thread, on their own
    fixed timer, so a scheduled tick that takes 20 s -- an offer search at its cap, or a state
    mirror on a slow bucket -- delays no message's way to the referee, nor its version's
    publish, past one live poll. (Before: passes ran between ticks, max 19 s.)"""
    import lab.fleet.vast as vast_mod

    world = _live_world(task_s=600.0)
    world.live_script = {f"t{i}": [(float(t), BUMP) for t in range(5, 590, 7)]
                         for i in range(2)}
    store, _ = _live_setup(tmp_path, world, goal=10_000, n_tasks=4, machines=2)
    fs = FleetStore(world.r2, RUN)
    slowed: list[float] = []
    if slow == "offer search":
        real = vast_mod.VastFleet.search

        def search(self: Any, *a: Any, **kw: Any) -> Any:
            slowed.append(world.t)
            world.sleep(20.0)
            return real(self, *a, **kw)

        monkeypatch.setattr(vast_mod.VastFleet, "search", search)
    else:
        orig_put = world.s3.put_object

        def put_object(Bucket: str, Key: str, Body: Any) -> None:
            if Key == fs.state_key():
                slowed.append(world.t)
                world.sleep(20.0)
            orig_put(Bucket=Bucket, Key=Key, Body=Body)

        world.s3.put_object = put_object  # type: ignore[method-assign]
    states = _record_writes(world, fs.live_state_key())
    _run(world, store, tmp_path, max_ticks=16)

    assert len(slowed) >= 3, slowed
    written = {(t, 1, seq): at for t, seq, at in world.live_written_log}
    delays: list[float] = []
    calls = _live_calls(store)
    for c in calls:
        for ident in c["ids"]:
            delays.append(_t_of_iso(c["at"]) - written[tuple(ident)])  # type: ignore[index]
    assert len(delays) >= 60, len(delays)
    assert max(delays) <= 2.0 + 1e-6, sorted(delays)[-5:]
    published = {json.loads(b)["version"]: t for t, b in states}
    for c in calls:
        if c["ids"]:
            assert published[c["version"]] == _t_of_iso(c["at"]), c["version"]


def test_live_passes_run_while_the_main_thread_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass thread on a real clock (the production timer): while the main thread is held
    -- here, waiting on a barrier only the delivery opens, as a tick blocked in a slow call
    would be -- a message in a running attempt's outbox reaches the referee, and its version
    is published, within about one live poll."""
    world = _live_world()
    store, _ = _live_setup(tmp_path, world, n_tasks=2, machines=1)
    _run(world, store, tmp_path, max_ticks=4)
    st = _state(store)
    tid, att, machine = next((t.task_id, a.n, a.machine_key) for t in st.tasks.values()
                             for a in t.attempts if a.outcome == "running")
    loop = loop_mod.FleetLoop(
        RUN, home=store.home, repo=tmp_path / "repo",
        vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
        store=FleetStore(world.r2, RUN), clock=time.monotonic, sleep=time.sleep,
        wall=time.time, memo=None, max_ticks=None)
    loop.spec = loop._load_spec()
    loop.dspec = loop._decision_spec(loop.spec)
    loop.state = loop._load_state()
    loop._start_live()
    fs = FleetStore(world.r2, RUN)
    world.s3.blobs[fs.live_outbox_key(tid, att)] = json.dumps({
        "task_id": tid, "attempt": att, "machine": machine, "clock_offset_s": 0.0,
        "messages": [{"seq": 9, "read_at": datetime.now(timezone.utc).isoformat(),
                      "payload": BUMP}],
        "seen": [], "dropped": 0, "final": False}).encode()
    delivered = threading.Event()
    real = loop_mod.LiveRun.deliver

    def deliver(self: Any, messages: Any, now: datetime) -> Any:
        out = real(self, messages, now)
        if messages:
            delivered.set()
        return out

    monkeypatch.setattr(loop_mod.LiveRun, "deliver", deliver)
    t0 = time.monotonic()
    loop._start_live_thread()
    try:
        assert delivered.wait(10.0), "no live pass ran while the main thread was blocked"
        took = time.monotonic() - t0
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and json.loads(
                world.s3.blobs[fs.live_state_key()])["version"] != 1:
            time.sleep(0.01)
    finally:
        loop._halt_live_thread()
    assert took <= 2.0 + 1.5, took
    assert json.loads(world.s3.blobs[fs.live_state_key()])["version"] == 1
    assert (tid, att, 9) in _delivered_ids(store)
    assert loop._live_thread is not None and not loop._live_thread.is_alive()


def test_a_loop_restarted_after_the_goal_stops_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review, fix round 1: a loop killed after the pass that committed ``done`` and before a
    tick took the stop (here: the stop is never taken, and the loop returns) must stop the run
    at once when restarted -- ``succeeded``, the goal named, nothing rented -- rather than run
    every remaining task and then sit ``running``."""
    world = _live_world()
    world.live_script = {"t0": [(20.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, goal=1, n_tasks=4, machines=2)
    monkeypatch.setattr(loop_mod.FleetLoop, "_live_goal", lambda self: None)
    _run(world, store, tmp_path, max_ticks=8)
    assert json.loads((store.job_dir(RUN) / "live" / "state.json").read_text())["done"] is True
    assert store.read_manifest(RUN).status is JobState.running
    monkeypatch.undo()
    creates = len(world.calls_named("create_instance"))
    restart = world.t
    destroys = _destroy_times(world)
    _run(world, store, tmp_path, max_ticks=12)

    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.end_reason is not None and m.end_reason.startswith("goal reached: n reached 1; ")
    assert len(world.calls_named("create_instance")) == creates
    ours = [t for i, t in destroys if i not in (FOREIGN_ID, SIBLING_ID)]
    assert ours and min(ours) == restart  # the restarted loop's first tick stops it
    assert world.ours() == []


def test_live_log_is_mirrored_in_append_only_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review, fix round 1: the live log goes to R2 as chunk objects of fixed line ranges
    (``live/log/<n>.jsonl``), only the open one rewritten -- not the whole log every tick --
    and they add up to the local file; ``referee.json`` is mirrored only when the version moved
    and a few minutes have passed since its last mirror, and at the end."""
    monkeypatch.setattr(loop_mod, "LIVE_LOG_CHUNK_LINES", 3, raising=False)
    world = _live_world()
    world.live_script = {f"t{i}": [(float(t), BUMP) for t in (10, 30, 50, 70, 90)]
                         for i in range(3)}
    store, _ = _live_setup(tmp_path, world, n_tasks=3)
    fs = FleetStore(world.r2, RUN)
    log_puts: list[str] = []
    ref_puts: list[float] = []
    orig = world.s3.put_object

    def put_object(Bucket: str, Key: str, Body: Any) -> None:
        if Key.startswith(f"fleet/{RUN}/live/log"):
            log_puts.append(Key)
        if Key == fs.live_referee_key():
            ref_puts.append(world.t)
        orig(Bucket=Bucket, Key=Key, Body=Body)

    world.s3.put_object = put_object  # type: ignore[method-assign]
    _run(world, store, tmp_path)

    local = (store.job_dir(RUN) / "live" / "log.jsonl").read_bytes()
    keys = sorted(k for k in world.s3.blobs if k.startswith(f"fleet/{RUN}/live/log/"))
    assert len(keys) >= 4, keys
    assert _r2_live_log(world) == local
    for k in keys[:-1]:
        assert world.s3.blobs[k].count(b"\n") == 3, k
    assert fs.live_log_key() not in world.s3.blobs
    assert log_puts == sorted(log_puts)  # a closed chunk is never written again
    assert len(log_puts) < 2 * len(keys), log_puts
    assert len(ref_puts) <= 3, ref_puts
    assert all(b - a >= 300.0 - 1e-6 for a, b in zip(ref_puts[:-1], ref_puts[1:-1])), ref_puts
    assert json.loads(world.s3.blobs[fs.live_referee_key()]) == json.loads(
        (store.job_dir(RUN) / "live" / "state.json").read_text())


def test_goal_not_reached_end_reason_keeps_the_summary_json_whole(tmp_path: Path) -> None:
    """Review minor 7: a summary too long for the 300-character ``end_reason`` is cut on a
    JSON boundary (the keys that fit, marked as cut), never mid-token; the whole summary is
    in the manifest's ``fleet.live.summary``."""
    world = _live_world()
    world.live_script = {f"t{i}": [(10.0, BUMP)] for i in range(2)}
    store, _ = _live_setup(tmp_path, world, goal=100, n_tasks=2, extra=["pad=40"])
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed and m.end_reason is not None
    assert len(m.end_reason) <= 300
    head, rest = m.end_reason.split("; ", 1)
    assert head == "goal not reached: all 2 tasks verified"
    body, cut = rest.split(" (summary cut", 1)
    assert cut.startswith(":"), m.end_reason
    part = json.loads(body)
    assert m.fleet is not None and m.fleet.live is not None
    whole = m.fleet.live.summary
    assert len(whole) == 42 and 0 < len(part) < 42
    assert part == {k: whole[k] for k in part}


def test_a_restarted_loop_reads_every_attempts_outbox_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review minor 8: messages the loop held only in memory -- read from a result archive,
    not yet given to the referee -- when it was killed are not lost: the restarted loop reads
    the outbox of every attempt in the state once (conditionally), not only those in flight.
    Here t0's outbox cannot be read until the kill, which comes just after the tick that
    folded t0's verified result in saved its state."""
    class _Killed(BaseException):
        pass

    world = _live_world()
    world.live_script = {"t0": [(10.0, BUMP)], "t1": [(10.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, n_tasks=3, machines=2)
    fs = FleetStore(world.r2, RUN)
    blocked = [True]
    orig_get = world.s3.get_object

    def get_object(Bucket: str, Key: str, **kw: Any) -> Any:
        if blocked[0] and Key == fs.live_outbox_key("t0", 1):
            raise FakeVastError("R2 read timed out")
        return orig_get(Bucket=Bucket, Key=Key, **kw)

    world.s3.get_object = get_object  # type: ignore[method-assign]
    real_persist = loop_mod.FleetLoop._persist

    def persist(self: loop_mod.FleetLoop, now: datetime, **kw: Any) -> None:
        real_persist(self, now, **kw)
        t0 = self.state.tasks.get("t0")
        if t0 is not None and t0.state is TaskState.verified:
            raise _Killed()

    monkeypatch.setattr(loop_mod.FleetLoop, "_persist", persist)
    with pytest.raises(_Killed):
        _run(world, store, tmp_path)
    assert ("t0", 1, 1) not in _delivered_ids(store)
    monkeypatch.undo()
    blocked[0] = False
    _run(world, store, tmp_path)

    ids = _delivered_ids(store)
    assert ("t0", 1, 1) in ids and len(ids) == len(set(ids))
    m = store.read_manifest(RUN)
    assert m.end_reason is not None and m.end_reason.startswith("goal not reached: all 3 ")


def test_a_failing_tick_waits_before_retrying_a_live_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review minor 5: a stop the pass thread reached wakes the main thread once; a tick that
    then fails is retried a tick later, not at once -- three failures in a row are a minute
    apart, not three in the same second."""
    world = _live_world()
    world.live_script = {"t0": [(20.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, goal=1)
    failed_at: list[float] = []
    real = loop_mod.FleetLoop._tick

    def tick(self: loop_mod.FleetLoop, stop: Any) -> None:
        if self._local_stop is not None:
            failed_at.append(world.t)
            raise RuntimeError("tick bug")
        real(self, stop)

    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", tick)
    _run(world, store, tmp_path)

    assert len(failed_at) == 3, failed_at
    assert all(b - a >= 30.0 - 1e-6 for a, b in zip(failed_at, failed_at[1:])), failed_at
    m = store.read_manifest(RUN)
    assert m.status is JobState.failed
    assert m.end_reason is not None and m.end_reason.startswith("fleet loop error: "), m.end_reason
    assert world.ours() == []


class _PassThreadBug(BaseException):
    pass


@pytest.mark.parametrize("how", ["thread crash", "passes keep failing"])
def test_a_broken_live_pass_thread_ends_the_run_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """A pass thread that dies, or whose passes keep failing (two minutes, three passes at
    least), is never silent: the run stops ``failed``, naming it, and every machine goes."""
    world = _live_world(task_s=900.0)
    store, _ = _live_setup(tmp_path, world, n_tasks=2)

    def broken(self: Any, *a: Any, **kw: Any) -> None:
        if how == "thread crash":
            raise _PassThreadBug("pass thread bug")
        raise RuntimeError("pass bug")

    monkeypatch.setattr(loop_mod.FleetLoop, "_live_pass", broken)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed, m.end_reason
    assert m.end_reason is not None
    want = ("live pass thread crashed: " if how == "thread crash"
            else "live passes failing for ")
    assert m.end_reason.startswith(want), m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    assert world.ours() == []
    assert world.t < 600.0  # long before any task could end


# -- fix round 2: a stop reached mid-tick; passes that fail on this side ------------------------


@pytest.mark.parametrize("when", ["listing, tick 1", "listing, tick 3", "offer search",
                                  "between rents", "hand-off tick"])
def test_a_live_stop_reached_mid_tick_is_applied_by_that_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """Spec 3.6 ("the way a cancel does"; re-review, fix round 2): a goal the pass thread
    reaches while a tick is under way -- during a scheduled tick's listing, during the offer
    search it makes before deciding, between two of its rents, or during a hand-off tick -- is
    applied by that tick: no machine rented and no task assigned after it, and the machines
    destroyed in that same instant."""
    world = _live_world(task_s=40.0)
    store, _ = _live_setup(tmp_path, world, goal=1000, n_tasks=12, machines=3)
    creates: list[float] = []
    orig_create = world.create_instance

    def create(**kw: Any) -> dict[str, Any]:
        creates.append(world.t)
        return orig_create(**kw)

    world.create_instance = create  # type: ignore[method-assign]
    destroys = _destroy_times(world)
    at: dict[str, Any] = {"set": None, "creates": 0, "assigns": 0, "lists": 0}
    applied: list[str] = []

    def fire(loop: loop_mod.FleetLoop) -> None:
        if at["set"] is None:
            loop._set_live_stop(loop_mod._Stop(JobState.succeeded, "goal reached: probe"))
            at.update(set=world.t, creates=len(creates), assigns=len(applied))

    real_list = loop_mod.FleetLoop._list

    def lst(self: loop_mod.FleetLoop) -> Any:
        out = real_list(self)
        if self.state.stopped_reason is None:  # a scheduled tick's (not the teardown's)
            at["lists"] += 1
            if when == f"listing, tick {at['lists']}":
                fire(self)
        return out

    monkeypatch.setattr(loop_mod.FleetLoop, "_list", lst)
    real_offers = loop_mod.FleetLoop._current_offers

    def offers(self: loop_mod.FleetLoop, now: datetime) -> Any:
        out = real_offers(self, now)
        if when == "offer search" and not any(
                m.ended_at is None for m in self.state.machines.values()):
            fire(self)  # the search a tick makes before it decides (no machine alive)
        return out

    monkeypatch.setattr(loop_mod.FleetLoop, "_current_offers", offers)
    real_rent = loop_mod.FleetLoop._rent

    def rent(self: loop_mod.FleetLoop, action: Any, now: datetime) -> None:
        real_rent(self, action, now)
        if when == "between rents":
            fire(self)

    monkeypatch.setattr(loop_mod.FleetLoop, "_rent", rent)
    real_status = loop_mod.FleetLoop._read_status

    def status(self: loop_mod.FleetLoop, key: str, **kw: Any) -> Any:
        out = real_status(self, key, **kw)
        if when == "hand-off tick" and self._handoff:
            fire(self)
        return out

    monkeypatch.setattr(loop_mod.FleetLoop, "_read_status", status)
    real_assign = loop_mod.FleetLoop._assign

    def assign(self: loop_mod.FleetLoop, action: Any, now: datetime) -> None:
        applied.append(f"{action.task_id}#{action.attempt}@{world.t}")
        real_assign(self, action, now)

    monkeypatch.setattr(loop_mod.FleetLoop, "_assign", assign)
    _run(world, store, tmp_path)

    assert at["set"] is not None, "the stop never fired"
    assert len(creates) == at["creates"], (at, creates)
    assert applied[at["assigns"]:] == [], (at, applied)
    ours = [t for i, t in destroys if i not in (FOREIGN_ID, SIBLING_ID)]
    if at["creates"]:
        assert ours and min(ours) == at["set"], (at, ours)
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert world.ours() == []


def test_a_live_pass_failing_on_this_side_stops_the_run_and_logs_little(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Re-review minor 1: giving the referee its messages can fail on this side (its files: a
    full disk) -- every pass then fails the same way. That counts as a failed pass: after two
    minutes of them the run stops ``failed``; and the failure is logged once, then at most once
    a minute, not on every pass."""
    world = _live_world(task_s=900.0)
    world.live_script = {"t0": [(10.0, BUMP)]}
    store, _ = _live_setup(tmp_path, world, n_tasks=2)
    real = loop_mod.LiveRun.deliver

    def deliver(self: Any, messages: Any, now: datetime) -> Any:
        if messages:
            raise OSError(28, "No space left on device")
        return real(self, messages, now)

    monkeypatch.setattr(loop_mod.LiveRun, "deliver", deliver)
    _run(world, store, tmp_path)

    m = store.read_manifest(RUN)
    assert m.status is JobState.failed, m.end_reason
    assert m.end_reason is not None
    assert m.end_reason.startswith("live passes failing for "), m.end_reason
    assert "No space left on device" in m.end_reason
    assert world.t < 600.0
    err = capsys.readouterr().err
    lines = [ln for ln in err.splitlines() if "live pass" in ln and "No space left" in ln]
    assert 1 <= len(lines) <= 5, lines


# ------------------------------------------------------------- interruptible Vast rentals


class _BidWorld(World):
    """``World`` whose machines can be rented as bids: a create with ``price`` bills that
    plus $0.01/h storage, and ``outbid(iid)`` stops it the way Vast does (processes killed,
    the instance listed as exited, still billing)."""

    def create_instance(self, **kw: Any) -> dict[str, Any]:
        out = super().create_instance(**kw)
        if kw.get("price") is not None and out.get("success"):
            row = next(i for i in self.instances if i["id"] == out["new_contract"])
            row["dph_total"] = round(kw["price"] + 0.01, 6)
        return out

    def outbid(self, iid: int) -> None:
        row = next(i for i in self.instances if i["id"] == iid)
        row["actual_status"], row["cur_state"] = "exited", "stopped"
        self.workers[iid].alive = False


def test_loop_interruptible_outbid_machine_is_destroyed_and_its_task_handed_out(
    tmp_path: Path,
) -> None:
    """``vast_interruptible``: the loop rents the bid where it saves enough (create with
    ``price``), and when Vast stops a machine (outbid) the next listing shows it halted: the
    loop destroys it by id -- no strike, no dead-host memo -- and its task goes to another
    machine without counting as an attempt. Money keeps every rule: the run ends inside its
    budget, the stopped machine charged at its billed price up to its destroy, plus the tail."""
    world = _BidWorld([_offer(1, 0.40), _offer(2, 0.40), _offer(3, 0.40), _offer(4, 0.40)])
    world.bid_offers = [
        _offer(i, round(0.15 + 0.01, 6), dph_base=0.15, min_bid=0.15) for i in (1, 2, 3, 4)]
    world.task_s = 600.0
    store, spec = _setup(tmp_path, world, n_tasks=3, machines=2, budget=3.0,
                         max_attempts=1, vast_interruptible=True)
    first: list[int] = []

    def sleep(s: float) -> None:
        World.sleep(world, s)
        busy = [i for i, w in world.workers.items() if w.alive and w.current is not None]
        if not first and busy and world.t > 300:
            first.append(busy[0])
            world.outbid(busy[0])

    world.sleep = sleep  # type: ignore[method-assign]
    run_loop(
        RUN, home=store.home, repo=tmp_path / "repo",
        vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None, interruptible=True),
        store=FleetStore(world.r2, RUN), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, max_ticks=400, live_timer=world.live_timer,
    )
    creates = world.calls_named("create_instance")
    assert creates and all(c["price"] == pytest.approx(0.165) for c in creates)
    assert first, "no machine was ever busy to be outbid"
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    state = _state(store)
    preempted = [mm for mm in state.machines.values() if mm.preempted_at is not None]
    assert [mm.instance_id for mm in preempted] == first
    assert all(mm.interruptible for mm in state.machines.values())
    outcomes = [a.outcome for t in state.tasks.values() for a in t.attempts]
    assert outcomes.count("preempted") == 1 and outcomes.count("ok") == 3
    destroys = [d for d in _decisions(store) if d["kind"] == "destroy"
                and d["target"] == preempted[0].key]
    assert destroys and "preempted" in destroys[0]["reason"]
    assert first[0] in {kw["id"] for kw in world.calls_named("destroy_instance")}
    assert world.ours() == []
    assert m.fleet is not None and 0 < m.fleet.spent_usd <= spec.budget_usd
    gone = preempted[0]
    assert gone.ended_at is not None and gone.billed_dph == pytest.approx(0.175)
    assert gone.spent_usd(gone.ended_at, billing_tail_s=spec.billing_tail_s) == pytest.approx(
        0.175 * ((gone.ended_at - gone.rented_at).total_seconds() + spec.billing_tail_s) / 3600)


# -- the cross-run host memo (lab.fleet.hostmemo) -------------------------------------------------


def _memo_run(tmp_path: Path, world: World, memo: DeadHostMemo | None, **kw: Any) -> JobStore:
    store, _spec = _setup(tmp_path, world, n_tasks=2, machines=1, budget=3.0, **kw)
    run_loop(
        RUN, home=store.home, repo=tmp_path / "repo", vast=VastFleet(world, min_interval_s=0.0,
                                                                    sleep=lambda s: None),
        store=FleetStore(world.r2, RUN), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, max_ticks=300, live_timer=world.live_timer, host_memo=memo,
    )
    return store


def test_loop_remembers_a_slow_boot_and_a_gone_offer_for_the_next_run(tmp_path: Path) -> None:
    """A boot of >= SLOW_BOOT_S marks its host, and a 410 marks its offer, in the user-global
    memo; the run itself decides as before (the host is not taken again in it anyway)."""
    from lab.fleet import hostmemo

    world = World([_offer(1, 0.30), _offer(2, 0.31)], boot_s=600.0)
    world.refuse_http[1] = [410]
    memo = hostmemo.memo_at(tmp_path / "host_memo.json")
    store = _memo_run(tmp_path, world, memo)
    assert store.read_manifest(RUN).status is JobState.succeeded
    assert hostmemo.gone_offers(memo) == {("vast", "1")}
    assert hostmemo.slow_hosts(memo) == {("vast", "1002")}  # offer 2's host, booted in 600 s


def test_loop_ranks_a_remembered_slow_host_last(tmp_path: Path) -> None:
    from lab.fleet import hostmemo

    memo = hostmemo.memo_at(tmp_path / "host_memo.json")
    hostmemo.record_slow_boot(memo, "vast", 1001)  # offer 1's host, the cheapest
    world = World([_offer(1, 0.30), _offer(2, 0.30)])
    store = _memo_run(tmp_path, world, memo)
    rents = [d for d in _decisions(store) if d["kind"] == "rent"]
    assert rents[0]["numbers"]["offer_id"] == 2.0
    assert hostmemo.slow_hosts(memo) == {("vast", "1001")}  # a 60 s boot marks nothing


def test_loop_with_an_empty_memo_decides_byte_identically(tmp_path: Path) -> None:
    from lab.fleet import hostmemo

    logs = []
    for i, memo in enumerate((None, hostmemo.memo_at(tmp_path / "empty.json"))):
        world = World([_offer(1, 0.30), _offer(2, 0.30), _offer(3, 0.25)])
        store = _memo_run(tmp_path / str(i), world, memo)
        logs.append((store.job_dir(RUN) / DECISIONS_FILE).read_bytes())
    assert logs[0] == logs[1]


def test_a_restarted_loop_never_marks_a_fast_booted_long_lived_machine(tmp_path: Path) -> None:
    """Review round 3, I-1: a restarted loop holds none of the first one's memory, and its
    first state is one where the machine has long been ready (its ``status_read_at`` is a
    ready read, minutes after the rental). Only a machine first seen ready in this tick is
    judged, so a 60 s boot stays unmarked however long the machine lives."""
    from lab.fleet import hostmemo

    world = World([_offer(1, 0.30)], boot_s=60.0, task_s=3000.0)
    store, _spec = _setup(tmp_path, world, n_tasks=1, machines=1, budget=3.0)
    memo = hostmemo.memo_at(tmp_path / "host_memo.json")
    for ticks in (40, 5):  # the first loop, then a restarted one
        run_loop(
            RUN, home=store.home, repo=tmp_path / "repo",
            vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
            store=FleetStore(world.r2, RUN), clock=world.clock, sleep=world.sleep,
            wall=world.loop_wall, max_ticks=ticks, live_timer=world.live_timer, host_memo=memo,
        )
        m = next(iter(_state(store).machines.values()))
        assert m.ready_at is not None and (m.ready_at - m.rented_at).total_seconds() < 120
    assert (m.status_read_at - m.rented_at).total_seconds() > 600  # long-lived, read ready
    assert hostmemo.slow_hosts(memo) == set()


def test_live_log_chunks_still_add_up_with_payload_carrying_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Call lines now carry ``payloads`` and are longer: with a tiny byte cap every line is a
    chunk of its own and the chunks still concatenate to the local log, payloads included."""
    monkeypatch.setattr(loop_mod, "LIVE_LOG_CHUNK_BYTES", 64)
    world = _live_world()
    world.live_script = {f"t{i}": [(float(t), BUMP) for t in (10, 30, 50)] for i in range(2)}
    store, _ = _live_setup(tmp_path, world, n_tasks=2)
    _run(world, store, tmp_path)
    local = (store.job_dir(RUN) / "live" / "log.jsonl").read_bytes()
    chunks = [k for k in world.s3.blobs if k.startswith(f"fleet/{RUN}/live/log/")]
    assert len(chunks) >= 2, chunks  # a line is longer than the cap: one chunk each
    assert _r2_live_log(world) == local
    calls = [json.loads(ln) for ln in local.decode().splitlines()
             if json.loads(ln)["kind"] == "call"]
    assert any(c["payloads"] for c in calls)
    assert all(len(c["payloads"]) == len(c["ids"]) for c in calls)
