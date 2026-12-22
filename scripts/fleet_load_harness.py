#!/usr/bin/env python3
"""Load harness for the fleet loop (D=64 measurement programme, Task 4). Not a pytest test.

    uv run python scripts/fleet_load_harness.py --machines 256 --minutes 5 --io-workers 16
    uv run python scripts/fleet_load_harness.py --machines 256 --loops 4 --minutes 5 ...

It runs the **real** :class:`lab.fleet.loop.FleetLoop` -- a live run with a referee -- against
**real R2**, with nothing rented:

* **Vast is ``tests/fakes/fake_vast.py``** (:class:`HarnessVast`): every create succeeds at once
  and its machine boots at once; a destroy removes it. No Vast, Salad, RunPod or DigitalOcean
  call is made, and no provider key is read.
* **Workers are simulated** (:class:`SimMachine`), in their own processes, one thread per machine
  (plus the worker's own two :class:`lab.fleet.worker.LiveChannel` threads while a task runs):
  they talk to R2 only through the pre-signed URLs the loop baked into each machine's onstart,
  exactly as rented boxes do -- the assignment GET (every 10 s busy, 2 s idle), a status PUT
  every 15 s and on each phase change, the live state GET every ``live_poll_s``, the outbox PUT
  whenever it changed (a measure-mode-sized stat line every ``--msg-every-s``), and at a task's
  end the result tar and JSON PUTs. Tasks last ``--task-s`` +-20 %.
* **Everything it writes is under ``fleet/_harness/<id>/``**, and the R2 client is wrapped so that
  any other key raises. The prefix is deleted in a ``finally``, after the simulated workers are
  stopped, and listed again to prove it is empty.

It measures, per loop: the scheduled tick's duration (and inside it the status/result reads and
the rewrite of every assignment), the hand-off tick's, the live pass's, and the up and down
latencies as :class:`lab.fleet.live.LiveRun` records them; p50/p95/max of each, as JSON on stdout.
Progress goes to stderr; the loops' own logs (redacted, as always) to ``--work-dir``.

``--loops L`` splits the machines over L loop processes side by side, the shape of the
programme's blocks 2-4 (several runs on one laptop); each has its own run, prefix and workers.

What it cannot show: real boxes' network paths to R2 (the workers here share the laptop's), a
real referee's CPU time, Vast's own latency, and boot spread (every machine boots at once, which
is the worst case for the first assignments -- each written one at a time).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import multiprocessing as mp
import os
import queue
import random
import secrets
import shlex
import statistics
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))  # tests/fakes/fake_vast.py, the provider stand-in

from fakes.fake_vast import FakeVast  # noqa: E402

from lab.fleet import loop as loop_mod  # noqa: E402
from lab.fleet import worker as wk  # noqa: E402
from lab.fleet.coord import FleetStore  # noqa: E402
from lab.fleet.model import (  # noqa: E402
    FleetMode,
    FleetRuntime,
    FleetSpec,
    FleetTask,
    MachineStatus,
    ResultRecord,
)
from lab.fleet.vast import PaceFile, VastFleet, fleet_label  # noqa: E402
from lab.models import (  # noqa: E402
    BackendInfo,
    CodeRef,
    EnvInfo,
    JobManifest,
    JobState,
    ResourceRequest,
    RunSpec,
)
from lab.store import JobStore  # noqa: E402

HARNESS_ROOT = "fleet/_harness"
GPU = "RTX 4090"
SMI_NAME = "NVIDIA GeForce RTX 4090"
# the real worker's cadences (lab.fleet.worker's defaults, as the onstart passes them)
POLL_S, IDLE_POLL_S, HEARTBEAT_S = 10.0, 2.0, 15.0
REFEREE = '''\
def referee(state, messages, params):
    """Counts messages; ``public`` is the running total, so (as in powchain's measure mode)
    every pass that delivers anything publishes a new version and every worker sees it."""
    n = (state or {}).get("n", 0) + len(messages)
    return {"state": {"n": n}, "public": {"messages": n},
            "verdicts": [{"verdict": "ok"} for _ in messages],
            "done": False, "reason": "", "summary": {"messages": n}}
'''


def say(msg: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
    print(f"{stamp} harness: {msg}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------------------ R2, guarded


class PrefixGuard:
    """The boto3 client, refusing any call that names a key outside ``prefix``: this script may
    touch nothing else in the bucket. A call whose keys it cannot see is refused too."""

    def __init__(self, client: Any, prefix: str) -> None:
        if not prefix.startswith(HARNESS_ROOT + "/") or not prefix.endswith("/"):
            raise ValueError(f"not a harness prefix: {prefix!r}")
        self._client, self._prefix = client, prefix

    def _check(self, name: str, kwargs: dict[str, Any]) -> None:
        keys = [kwargs[k] for k in ("Key", "Prefix") if k in kwargs]
        params = kwargs.get("Params")
        if isinstance(params, dict) and "Key" in params:
            keys.append(params["Key"])
        delete = kwargs.get("Delete")
        if isinstance(delete, dict):
            keys += [o.get("Key") for o in delete.get("Objects", [])]
        if not keys:
            raise PermissionError(f"harness guard: {name} names no key it can check")
        for k in keys:
            if not (isinstance(k, str) and k.startswith(self._prefix)):
                raise PermissionError(f"harness guard: {name} outside {self._prefix}")

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)
        if not callable(attr) or name in ("meta", "exceptions"):
            return attr

        def guarded(*args: Any, **kwargs: Any) -> Any:
            if name == "generate_presigned_url" and args:
                self._check(name, {"Params": kwargs.get("Params")})
            else:
                if args:
                    raise PermissionError(f"harness guard: {name} with positional arguments")
                self._check(name, kwargs)
            return attr(*args, **kwargs)

        return guarded


def guarded_store(prefix: str, io_workers: int, *, poll: bool) -> Any:
    """The loop's own bounded R2 client (its limits, a pool for ``io_workers``), guarded."""
    limits = ((loop_mod.POLL_R2_CONNECT_TIMEOUT_S, loop_mod.POLL_R2_READ_TIMEOUT_S,
               loop_mod.POLL_R2_ATTEMPTS) if poll else
              (loop_mod.R2_CONNECT_TIMEOUT_S, loop_mod.R2_READ_TIMEOUT_S, loop_mod.R2_ATTEMPTS))
    r2 = loop_mod._bounded_r2_store(*limits, io_workers)
    if r2 is None:
        raise SystemExit("R2 is not configured (LAB_R2_ENDPOINT and credentials)")
    r2._s3 = PrefixGuard(r2._s3, prefix)
    return r2


class HarnessStore(FleetStore):
    """A run's store under the harness prefix instead of ``fleet/<run_id>``."""

    def __init__(self, r2: Any, run_id: str, prefix: str) -> None:
        super().__init__(r2, run_id)
        self.prefix = prefix.rstrip("/")


def delete_prefix(r2: Any, prefix: str) -> int:
    keys = r2.list_keys(prefix)
    for i in range(0, len(keys), 1000):
        r2._s3.delete_objects(Bucket=r2.bucket, Delete={
            "Objects": [{"Key": k} for k in keys[i:i + 1000]], "Quiet": True})
    return len(keys)


# ------------------------------------------------------------------------- the fake Vast


def _offer(i: int) -> dict[str, Any]:
    return {
        "id": i, "machine_id": 50_000 + i, "gpu_name": GPU, "num_gpus": 1, "dph_total": 0.30,
        "reliability": 0.99, "cpu_cores_effective": 16.0, "compute_cap": 890,
        "cuda_max_good": 12.9, "disk_space": 200.0, "inet_down_cost": 0.005,
        "inet_up_cost": 0.005, "geolocation": "US", "dlperf": 50.0,
    }


def onstart_args(onstart: str) -> tuple[str, dict[str, str]]:
    """The worker URL and arguments baked into a Vast onstart (``lab.fleet.onstart``)."""
    line = next(ln for ln in onstart.splitlines() if ln.startswith("nohup sh "))
    tok = shlex.split(line)
    args: dict[str, str] = {}
    i = 6
    while i + 1 < len(tok) and tok[i].startswith("--"):
        args[tok[i]] = tok[i + 1]
        i += 2
    return tok[4], args


class HarnessVast(FakeVast):
    """``FakeVast`` whose rentals boot at once: a create hands the onstart's worker arguments to
    a simulated machine; a destroy (or the machine ending itself) removes the rental."""

    def __init__(self, n_offers: int, start: Callable[[int, dict[str, str]], None],
                 stop: Callable[[int], None], foreign: int = 0) -> None:
        # ``foreign``: rentals of other runs on the same account (the other loops' machines),
        # which every listing pages through, as Vast's does (25 rows a page)
        others = [{"id": 1_000_000 + i, "label": fleet_label("20990101-000000-0ther0", i + 1,
                                                             project="laboratory"),
                   "machine_id": 900_000 + i, "dph_total": 0.30, "gpu_name": GPU,
                   "actual_status": "running", "cur_state": "running"}
                  for i in range(foreign)]
        super().__init__(offers=[_offer(i) for i in range(1, n_offers + 1)], instances=others,
                         page_size=25)
        self._lock = threading.Lock()
        self._start, self._stop = start, stop
        self.stamps: list[float] = []  # when each call reached "Vast" (wall clock)

    def search_offers(self, **kw: Any) -> list[Any]:
        self.stamps.append(time.time())
        with self._lock:
            return super().search_offers(**kw)

    def create_instance(self, **kw: Any) -> dict[str, Any]:
        self.stamps.append(time.time())
        with self._lock:
            self.calls.append(("create_instance", {"id": kw.get("id")}))
            offer = next((o for o in self.offers if o["id"] == kw["id"]), None)
            if offer is None:
                return {"success": False, "error": "invalid_args", "msg": "no_such_ask"}
            self.offers = [o for o in self.offers if o["id"] != kw["id"]]
            self.next_id += 1
            iid = self.next_id
            self.instances.append({
                "id": iid, "label": kw["label"], "machine_id": offer["machine_id"],
                "dph_total": offer["dph_total"], "gpu_name": GPU, "actual_status": "running",
                "cur_state": "running", "start_date": time.time(),
            })
        _url, args = onstart_args(kw["onstart_cmd"])
        self._start(iid, args)
        return {"success": True, "new_contract": iid, "instance_api_key": "k" * 64}

    def destroy_instance(self, **kw: Any) -> dict[str, Any]:
        self.stamps.append(time.time())
        self.gone(int(kw["id"]))
        self.calls.append(("destroy_instance", {"id": kw["id"]}))
        return {"success": True}

    def gone(self, iid: int) -> None:
        with self._lock:
            known = any(i["id"] == iid for i in self.instances)
            self.instances = [i for i in self.instances if i["id"] != iid]
        if known:
            self._stop(iid)

    def show_instances_v1(self, params: dict[str, Any]) -> dict[str, Any]:
        self.stamps.append(time.time())
        with self._lock:
            return super().show_instances_v1(params)


# -------------------------------------------------------------------- simulated machines


def _stat_line(epoch: int, rng: random.Random) -> bytes:
    """A measure-mode stat line's shape and size (D=64 plan, Global Constraints)."""
    n = rng.randint(0, 40)
    doc = {"type": "stat", "mode": "measure", "epoch": epoch, "tries": rng.randint(1, 2**40),
           "rows": rng.randint(0, 10**6), "owners": n,
           "matches": [[rng.randint(0, 2**20), rng.randint(0, 1023), rng.randint(0, 5119)]
                       for _ in range(n)],
           "matches_n": n, "gpu": {"sm_mhz": 2520, "mem_mhz": 10501, "temp_c": 61,
                                   "power_w": 301.2, "throttle": None},
           "t": time.time()}
    return json.dumps(doc, separators=(",", ":")).encode() + b"\n"


class SimMachine:
    """One rented box's worker, as R2 sees it (see the module docstring). It offers what
    :class:`lab.fleet.worker.LiveChannel` asks of a worker: ``current()``, ``ending``, ``lock``,
    ``error``, ``key`` and ``_wait_while_mine``."""

    def __init__(self, iid: int, args: dict[str, str], cfg: dict[str, Any], work: Path,
                 ended: Callable[[int, str], None], counts: dict[str, int],
                 hard_stop: float) -> None:
        self.iid, self.cfg, self.work = iid, cfg, work
        self.key = args["--machine-key"]
        self.assign_url, self.status_url = args["--assign-url"], args["--status-url"]
        self.deadline = float(args["--deadline-epoch"])
        self.deadman_s = float(args["--deadman-s"])
        self.lock = threading.Lock()
        self.error: str | None = None
        self.ending = False
        self.assign: wk.Assign | None = None
        self.hb_value: float | None = None
        self.hb_seen = time.monotonic()
        self.phase = "booting"
        self.run: tuple[str, int] | None = None
        self.done: set[str] = set()
        self._ended, self._counts, self._hard_stop = ended, counts, hard_stop
        self.stop_event = threading.Event()
        self.rng = random.Random(iid)

    # what LiveChannel calls
    def current(self) -> wk.Assign | None:
        with self.lock:
            return self.assign

    def _wait_while_mine(self, a: wk.Assign, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            cur = self.current()
            if self.ending or (cur is not None and cur.run_key != a.run_key):
                return False
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))
        return not self.ending

    # R2, through the pre-signed URLs
    def _count(self, what: str) -> None:
        self._counts[what] = self._counts.get(what, 0) + 1

    def _http(self, method: str, url: str, data: bytes | None = None,
              ctype: str = "application/json") -> tuple[int, bytes] | None:
        try:
            status, body = wk.http_call(method, url, data=data, timeout=wk.STATUS_TIMEOUT_S,
                                        headers={"Content-Type": ctype} if data else None)
        except OSError:
            self._count(f"{method} failed")
            return None
        self._count(f"{method} {status // 100}xx")
        return status, body

    def poll(self) -> None:
        got = self._http("GET", self.assign_url)
        if got is None or got[0] != 200:
            return
        try:
            a = wk.Assign(json.loads(got[1].decode()))
        except Exception:  # noqa: BLE001 — a bad assignment is no news, as on a box
            self._count("assignment unreadable")
            return
        with self.lock:
            if self.assign is None or a.seq >= self.assign.seq:
                self.assign = a
                self.deadline = a.deadline_at
                if self.hb_value is None or a.loop_heartbeat_at > self.hb_value:
                    self.hb_value, self.hb_seen = a.loop_heartbeat_at, time.monotonic()

    def publish(self) -> None:
        st = MachineStatus(
            machine_key=self.key, seq_seen=self.assign.seq if self.assign else -1,
            phase=self.phase,  # type: ignore[arg-type]
            task_id=self.run[0] if self.run else None, attempt=self.run[1] if self.run else None,
            heartbeat_at=datetime.now(timezone.utc), gpu_name=SMI_NAME, error=self.error,
        )
        self._http("PUT", self.status_url, st.model_dump_json().encode())

    def expired(self) -> str | None:
        now = time.time()
        if now >= self._hard_stop:
            return "the harness ended"
        if now >= self.deadline:
            return "deadline"
        with self.lock:
            age = max(time.monotonic() - self.hb_seen,
                      now - self.hb_value if self.hb_value is not None else 0.0)
        return "dead-man" if age > self.deadman_s else None

    def deliver(self, a: wk.Assign, run_dir: Path, started: float) -> bool:
        files = {"out.txt": f"{a.task_id} attempt {a.attempt}\n".encode()}
        live_out = run_dir / wk.LIVE_OUT_NAME
        if live_out.exists():
            files[wk.LIVE_OUT_NAME] = live_out.read_bytes()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        rec = ResultRecord(
            task_id=a.task_id or "", attempt=a.attempt or 0, machine_key=self.key, exit_code=0,
            cycles=1.0, started_at=datetime.fromtimestamp(started, timezone.utc),
            ended_at=datetime.now(timezone.utc),
            files={n: {"bytes": len(d), "sha256": hashlib.sha256(d).hexdigest()}
                   for n, d in files.items()},  # type: ignore[misc]
            self_check="none",  # type: ignore[arg-type]
        )
        for delay in (0.0, 1.0, 2.0, 4.0, 8.0):
            time.sleep(delay)
            cur = self.current()
            if self.ending or cur is None or cur.run_key != a.run_key:
                return False
            tar = self._http("PUT", cur.tar_url or "", buf.getvalue(), "application/gzip")
            if tar is None or tar[0] >= 300:
                continue
            js = self._http("PUT", cur.json_url or "", rec.model_dump_json().encode())
            if js is not None and js[0] < 300:
                return True
        return False

    def main(self) -> None:
        reason = "stopped"
        try:
            reason = self._main()
        except Exception as e:  # noqa: BLE001
            reason = f"crashed: {type(e).__name__}"
            self._count("machine crashed")
        finally:
            self.ending = True
            self._ended(self.iid, reason)

    def _main(self) -> str:
        cfg = self.cfg
        self.publish()
        next_poll = 0.0
        next_hb = time.monotonic() + HEARTBEAT_S
        chan: wk.LiveChannel | None = None
        task: tuple[wk.Assign, Path, float, float] | None = None  # assign, dir, start, end
        next_msg = 0.0
        epoch = 0
        while not self.stop_event.is_set():
            now = time.monotonic()
            if now >= next_poll:
                self.poll()
                next_poll = now + (POLL_S if task is not None else IDLE_POLL_S)
            why = self.expired()
            if why:
                if chan is not None:
                    chan.stop(final=False)
                return why
            a = self.current()
            if a is not None and a.action == "release":
                if chan is not None:
                    chan.stop(final=False)
                return "released"
            if task is not None and (a is None or a.run_key != task[0].run_key):
                if chan is not None:
                    chan.stop(final=False)  # reassigned: the task is killed, as on a box
                chan, task, self.run = None, None, None
                self.phase = "idle"
                self.publish()
            if task is not None:
                ta, run_dir, started, ends = task
                if now >= next_msg:
                    epoch += 1
                    with (run_dir / wk.LIVE_OUT_NAME).open("ab") as f:
                        f.write(_stat_line(epoch, self.rng))
                    next_msg = now + cfg["msg_every_s"]
                if now >= ends:
                    self.phase = "uploading"
                    self.publish()
                    if chan is not None:
                        chan.stop(final=True)
                    ok = self.deliver(ta, run_dir, started)
                    if ok:
                        self.done.add(ta.run_key or "")
                        self._count("results delivered")
                    chan, task, self.run = None, None, None
                    self.phase = "idle"
                    self.publish()
                    next_poll = 0.0  # going idle wakes the poll, as the real worker's does
                    continue
            elif a is not None and a.action == "run" and a.run_key not in self.done:
                run_dir = self.work / f"{a.task_id}-{a.attempt}"
                run_dir.mkdir(parents=True, exist_ok=True)
                if a.live:
                    chan = wk.LiveChannel(self, a, run_dir)  # type: ignore[arg-type]
                    if not chan.prime():
                        chan = None
                        continue
                    chan.start()
                started = time.time()
                length = cfg["task_s"] * self.rng.uniform(0.8, 1.2)
                task = (a, run_dir, started, time.monotonic() + length)
                next_msg = time.monotonic() + self.rng.uniform(0, cfg["msg_every_s"])
                self.run = (a.task_id or "", a.attempt or 0)
                self.phase = "running"
                self.publish()
                self._count("tasks started")
            elif self.phase == "booting" and a is not None:
                self.phase = "idle"
                self.publish()
            if time.monotonic() >= next_hb:
                self.publish()
                next_hb = time.monotonic() + HEARTBEAT_S
            self.stop_event.wait(0.2)
        if chan is not None:
            chan.stop(final=False)
        return "destroyed"


def worker_host(inbox: Any, outbox: Any, cfg: dict[str, Any], work: str,
                hard_stop: float) -> None:
    """A process of simulated machines: ``("start", iid, args)``, ``("stop", iid)``,
    ``("quit",)``; it reports ``("ended", iid, reason)`` and, on quit, its request counts."""
    wk.log = lambda msg: None  # a box's log lines stay on the box (and carry no URLs here)
    counts: dict[str, int] = {}
    machines: dict[int, SimMachine] = {}
    threads: list[threading.Thread] = []

    def ended(iid: int, reason: str) -> None:
        outbox.put(("ended", iid, reason))

    while time.time() < hard_stop:
        try:
            msg = inbox.get(timeout=1.0)
        except queue.Empty:
            continue
        if msg[0] == "start":
            _, iid, args = msg
            m = SimMachine(iid, args, cfg, Path(work) / f"m{iid}", ended, counts, hard_stop)
            machines[iid] = m
            t = threading.Thread(target=m.main, name=f"m{iid}", daemon=True)
            t.start()
            threads.append(t)
        elif msg[0] == "stop":
            m = machines.get(msg[1])
            if m is not None:
                m.stop_event.set()
        elif msg[0] == "quit":
            break
    for m in machines.values():
        m.stop_event.set()
    for t in threads:
        t.join(timeout=15)
    outbox.put(("counts", dict(counts)))


# ------------------------------------------------------------------------- the timed loop


#: (start, seconds) of each timed step, start in seconds since the loop began
TIMES: dict[str, list[tuple[float, float]]] = {
    "tick": [], "handoff": [], "pass": [], "tick_reads": [], "tick_writes": [], "assign": []}
#: when every machine first had a task in flight (seconds since the loop began): the ramp's end
RAMP: dict[str, float | None] = {"t0": None, "end": None}


class TimedLoop(loop_mod.FleetLoop):
    """The real loop, timing its scheduled ticks, hand-off ticks and live passes (and, inside a
    scheduled tick, its observation reads and its rewrite of every assignment)."""

    _in_tick = False

    def _timed(self, what: str, fn: Callable[[], Any]) -> Any:
        t0 = RAMP["t0"] or 0.0
        t = time.monotonic()
        try:
            return fn()
        finally:
            TIMES[what].append((t - t0, time.monotonic() - t))

    def _note_ramp(self) -> None:
        if RAMP["end"] is None and RAMP["t0"] is not None:
            busy = sum(1 for k, m in self.state.machines.items()
                       if m.ended_at is None and self._in_flight(k) is not None)
            if busy >= (self.spec.machines or 0):
                RAMP["end"] = time.monotonic() - RAMP["t0"]

    def _tick(self, stop: Any) -> None:
        self._in_tick = True
        try:
            self._timed("tick", lambda: super(TimedLoop, self)._tick(stop))
        finally:
            self._in_tick = False
            self._note_ramp()

    def _observe(self, *a: Any, **kw: Any) -> Any:
        if not self._in_tick:
            return super()._observe(*a, **kw)
        return self._timed("tick_reads", lambda: super(TimedLoop, self)._observe(*a, **kw))

    def _write_assignments(self, *a: Any, **kw: Any) -> None:
        if not self._in_tick:
            return super()._write_assignments(*a, **kw)
        self._timed("tick_writes",
                    lambda: super(TimedLoop, self)._write_assignments(*a, **kw))

    def _assign(self, *a: Any, **kw: Any) -> None:  # an Assign's own write, one at a time
        self._timed("assign", lambda: super(TimedLoop, self)._assign(*a, **kw))

    def _handoff_tick(self, *a: Any, **kw: Any) -> None:
        try:
            self._timed("handoff", lambda: super(TimedLoop, self)._handoff_tick(*a, **kw))
        finally:
            self._note_ramp()

    def _live_pass(self) -> None:
        self._timed("pass", lambda: super(TimedLoop, self)._live_pass())


def stats(xs: list[float]) -> dict[str, Any]:
    if not xs:
        return {"n": 0, "p50": None, "p95": None, "max": None}
    s = sorted(xs)
    p95 = s[min(len(s) - 1, math.ceil(0.95 * len(s)) - 1)]
    return {"n": len(s), "p50": round(statistics.median(s), 2), "p95": round(p95, 2),
            "max": round(s[-1], 2)}


def run_one_loop(index: int, machines: int, hid: str, cfg: dict[str, Any],
                 out: Any, foreign: int = 0) -> None:
    """One loop process: its own run, prefix, fake Vast and worker processes."""
    work = Path(cfg["work_dir"]) / f"loop{index}"
    work.mkdir(parents=True, exist_ok=True)
    sys.stderr = open(work / "fleet_loop.log", "a", buffering=1)  # noqa: SIM115 — the loop's log
    result: dict[str, Any] = {"loop": index, "machines": machines}
    hosts: list[tuple[Any, Any]] = []
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        run_id = f"{stamp}-{secrets.token_hex(3)}"
        prefix = f"{HARNESS_ROOT}/{hid}/{run_id}/"
        result["run_id"] = run_id
        hard_stop = time.time() + cfg["minutes"] * 60 + 600
        # the simulated machines' processes: forked before any thread or client exists here
        n_hosts = max(1, math.ceil(machines / cfg["machines_per_host"]))
        back = mp.get_context("fork").Queue()
        for h in range(n_hosts):
            inbox = mp.get_context("fork").Queue()
            p = mp.get_context("fork").Process(
                target=worker_host, args=(inbox, back, cfg, str(work / f"host{h}"), hard_stop),
                daemon=True)
            p.start()
            hosts.append((p, inbox))

        def host_of(iid: int) -> Any:
            return hosts[iid % len(hosts)][1]

        vast = HarnessVast(machines + 16,
                           start=lambda iid, args: host_of(iid).put(("start", iid, args)),
                           stop=lambda iid: host_of(iid).put(("stop", iid)), foreign=foreign)
        ended: dict[str, int] = {}
        counts: dict[str, int] = {}
        counts_in = [0]

        def listen() -> None:  # a machine that ends itself deletes its own rental, as on Vast
            while True:
                msg = back.get()
                if msg[0] == "ended":
                    ended[msg[2]] = ended.get(msg[2], 0) + 1
                    vast.gone(msg[1])
                elif msg[0] == "counts":
                    for k, v in msg[1].items():
                        counts[k] = counts.get(k, 0) + v
                    counts_in[0] += 1
                elif msg[0] == "bye":
                    return

        listener = threading.Thread(target=listen, daemon=True)
        listener.start()

        home, repo = work / "runs", work / "repo"
        repo.mkdir(parents=True, exist_ok=True)
        (repo / "referee.py").write_text(REFEREE)
        n_tasks = machines * (math.ceil(cfg["minutes"] * 60 / cfg["task_s"]) + 3)
        spec = FleetSpec(
            run_id=run_id, project="laboratory", command="python harness_task.py",
            tasks=[FleetTask(task_id=f"t{i:05d}", overrides=["harness=1"], seed=i, cycles=1.0)
                   for i in range(n_tasks)],
            budget_usd=1e6, mode=FleetMode.fixed, accelerators=["RTX_4090"],
            machines=machines, max_machines=machines,
            image="vastai/base-image:cuda-12.8.1-auto", referee="referee.py:referee",
            live_poll_s=cfg["live_poll_s"], tick_s=cfg["tick_s"],
        )
        store = JobStore(home)
        store.create(JobManifest(
            job_id=run_id, created_at=datetime.now(timezone.utc), submitted_by="agent",
            code=CodeRef(git_commit="0" * 40, git_dirty=False),
            env=EnvInfo(uv_lock_sha256="harness", python_version="3.12"),
            run=RunSpec(entrypoint_command=spec.command, seed=0),
            resources=ResourceRequest(accelerators="RTX_4090", cloud="vast"),
            backend=BackendInfo(provisioner="fleet"), status=JobState.running,
            fleet=FleetRuntime(tasks_total=n_tasks),
        ))
        (store.job_dir(run_id) / loop_mod.SPEC_FILE).write_text(spec.model_dump_json())

        w = cfg["io_workers"]
        main_r2 = guarded_store(prefix, w, poll=False)
        fs = HarnessStore(main_r2, run_id, prefix)
        main_r2.put_text(fs.spec_key(), spec.model_dump_json())
        main_r2.put_bytes(fs.bundle_key(), b"harness bundle")
        main_r2.put_bytes(fs.worker_key(), b"harness worker")
        spacing = cfg["vast_spacing_s"]
        if spacing > 0:  # the loop's real Vast spacing, shared by every loop here (PaceFile)
            vf = VastFleet(vast, min_interval_s=spacing,
                           pace=PaceFile(Path(cfg["work_dir"]) / "vast_pace.lock",
                                         log=loop_mod._log))
        else:  # the brief's shape: every machine rented and booted at once
            vf = VastFleet(vast, min_interval_s=0.0, sleep=lambda s: None)
        loop = TimedLoop(
            run_id, home=home, repo=repo, providers={"vast": vf},
            store=fs,
            poll_store=HarnessStore(guarded_store(prefix, w, poll=True), run_id, prefix),
            live_store=HarnessStore(guarded_store(prefix, w, poll=True), run_id, prefix),
            clock=loop_mod.elapsed_clock, sleep=time.sleep, wall=time.time, memo=None,
            max_ticks=max(1, round(cfg["minutes"] * 60 / cfg["tick_s"])), io_workers=w,
        )
        t0 = RAMP["t0"] = time.monotonic()
        # the wall-clock cap: past it the loop returns after the tick it is in (max_ticks is
        # read after every tick), so a run whose ticks overrun still ends in bounded time
        cap = threading.Timer(cfg["max_wall_min"] * 60, lambda: setattr(loop, "max_ticks", 0))
        cap.daemon = True
        cap.start()
        loop.run()
        cap.cancel()
        result["wall_s"] = round(time.monotonic() - t0, 1)
        result["ramp_end_s"] = None if RAMP["end"] is None else round(RAMP["end"], 1)
        live = loop.live
        result["times"] = {k: list(v) for k, v in TIMES.items()}
        starts = [t for t, _d in TIMES["tick"]]
        result["times"]["tick_gap"] = [(b, b - a) for a, b in zip(starts, starts[1:])]
        if live is not None:  # (no start times: latencies are not split by the ramp)
            result["times"]["up"] = [(-1.0, x) for x in live._up]
            result["times"]["down"] = [(-1.0, x) for x in live._down]
            result["live_version"] = live.version
            result["live_messages"] = live._n_delivered
        st = loop.state
        result["machines_rented"] = len(st.machines)
        result["machines_live_at_end"] = sum(m.ended_at is None for m in st.machines.values())
        result["tasks_verified"] = sum(t.state.value == "verified" for t in st.tasks.values())
        result["vast_calls"] = len(vast.calls)
        result["vast_listing_pages"] = sum(n == "show_instances_v1" for n, _ in vast.calls)
        result["vast_stamps"] = list(vast.stamps)
        log_text = (work / "fleet_loop.log").read_text(errors="replace")
        result["loop_log_failures"] = sum("failed" in ln for ln in log_text.splitlines())
        for _p, inbox in hosts:
            inbox.put(("quit",))
        deadline = time.monotonic() + 60
        while counts_in[0] < len(hosts) and time.monotonic() < deadline:
            time.sleep(0.2)
        result["worker_requests"] = counts
        result["machine_ends"] = ended
    except BaseException as e:  # noqa: BLE001 — reported, never raised past the parent
        result["error"] = f"{type(e).__name__}: {e}"[:500]
        result["traceback"] = traceback.format_exc()[-2000:]
    finally:
        for p, inbox in hosts:
            try:
                inbox.put(("quit",))
            except Exception:  # noqa: BLE001
                pass
        for p, _inbox in hosts:
            p.join(timeout=30)
            if p.is_alive():
                p.terminate()  # this process's own child, by handle
        out.put(result)


# ------------------------------------------------------------------------------ the main


def _min_gap(stamps: list[float]) -> float | None:
    """The smallest gap between two consecutive Vast calls of every loop together: with
    ``--vast-spacing-s`` it must not be under the spacing (the pace file holds across them)."""
    s = sorted(stamps)
    return round(min(b - a for a, b in zip(s, s[1:])), 3) if len(s) > 1 else None


def summarise(results: list[dict[str, Any]]) -> dict[str, Any]:
    """p50/p95/max of every timed step over the whole run, and over the steady state (steps
    that started after the loop's ramp ended -- every machine with a task in flight)."""
    whole: dict[str, list[float]] = {}
    steady: dict[str, list[float]] = {}
    for r in results:
        ramp = r.get("ramp_end_s")
        for k, v in (r.get("times") or {}).items():
            whole.setdefault(k, []).extend(d for _t, d in v)
            if ramp is not None and k not in ("up", "down"):
                steady.setdefault(k, []).extend(d for t, d in v if t >= ramp)
    return {"whole_run": {k: stats(v) for k, v in whole.items()},
            "after_ramp": {k: stats(v) for k, v in steady.items()}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--machines", type=int, required=True)
    ap.add_argument("--minutes", type=float, required=True)
    ap.add_argument("--io-workers", type=int, required=True)
    ap.add_argument("--loops", type=int, default=1, help="loop processes side by side")
    ap.add_argument("--task-s", type=float, default=300.0, help="task length (+-20 %%)")
    ap.add_argument("--msg-every-s", type=float, default=30.0, help="one stat line per this")
    ap.add_argument("--live-poll-s", type=float, default=2.0)
    ap.add_argument("--tick-s", type=int, default=30)
    ap.add_argument("--max-wall-min", type=float, default=None,
                    help="stop after the tick under way at this many minutes, even short of "
                         "--minutes worth of ticks (default: --minutes + 5)")
    ap.add_argument("--vast-spacing-s", type=float, default=0.0,
                    help="space the fake Vast's calls as the real loop does (2.0), through one "
                         "pace file shared by every loop here; 0: all rented at once")
    ap.add_argument("--machines-per-host", type=int, default=32,
                    help="simulated machines per worker process")
    ap.add_argument("--env-repo", type=Path, default=None,
                    help="the checkout whose .env holds the R2 settings (default: the main one)")
    ap.add_argument("--work-dir", type=Path, default=None, help="loop logs and job stores")
    ap.add_argument("--json-out", type=Path, default=None)
    a = ap.parse_args(argv)
    if not (1 <= a.machines <= 1024 and 1 <= a.loops <= a.machines and a.minutes > 0):
        ap.error("--machines 1..1024, --loops 1..machines, --minutes > 0")
    if not 1 <= a.io_workers <= loop_mod.IO_WORKERS_MAX:
        ap.error(f"--io-workers 1..{loop_mod.IO_WORKERS_MAX}")

    work = a.work_dir or Path(tempfile.mkdtemp(prefix="fleet-harness-"))
    work.mkdir(parents=True, exist_ok=True)
    # nothing of this may reach the user-global memos, job index, ledger or pace file
    for name, value in (("LAB_FLEET_HOST_MEMO", "0"), ("LAB_FLEET_PRIORS", "0"),
                        ("LAB_EVENTS", "0"), ("LAB_JOBS_INDEX_DIR", str(work / "jobs-index")),
                        ("LAB_FLEET_VAST_PACE_FILE", str(work / "vast_pace.lock"))):
        os.environ[name] = value
    env_repo = a.env_repo
    if env_repo is None:
        common = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--git-common-dir"],
                                capture_output=True, text=True, check=True).stdout.strip()
        env_repo = (REPO / common).resolve().parent
    from lab import storage
    from lab.env import load_lab_env

    load_lab_env(env_repo)  # names only; nothing is printed
    if not storage.r2_enabled():
        say("R2 is not configured: nothing to measure against")
        return 2
    hid = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    root = f"{HARNESS_ROOT}/{hid}/"
    cfg = {"minutes": a.minutes, "io_workers": a.io_workers, "task_s": a.task_s,
           "msg_every_s": a.msg_every_s, "live_poll_s": a.live_poll_s, "tick_s": a.tick_s,
           "machines_per_host": a.machines_per_host, "work_dir": str(work),
           "vast_spacing_s": a.vast_spacing_s,
           "max_wall_min": a.max_wall_min if a.max_wall_min is not None else a.minutes + 5}
    split = [a.machines // a.loops + (1 if i < a.machines % a.loops else 0)
             for i in range(a.loops)]
    say(f"id {hid}: {a.machines} machines in {a.loops} loop(s) {split}, io_workers "
        f"{a.io_workers}, {a.minutes:g} min; logs in {work}")
    ctx = mp.get_context("fork")
    out = ctx.Queue()
    procs = [ctx.Process(target=run_one_loop, args=(i, n, hid, cfg, out, a.machines - n))
             for i, n in enumerate(split)]
    results: list[dict[str, Any]] = []
    deleted = remaining = -1
    try:
        for p in procs:
            p.start()
        deadline = time.monotonic() + a.minutes * 60 + 900
        while len(results) < len(procs) and time.monotonic() < deadline:
            try:
                results.append(out.get(timeout=5))
            except queue.Empty:
                if not any(p.is_alive() for p in procs) and out.empty():
                    break
    finally:
        for p in procs:
            p.join(timeout=60)
            if p.is_alive():
                p.terminate()  # our own child, by handle
                p.join(timeout=10)
        cleaner = storage.R2Store.from_env()
        if cleaner is not None:
            cleaner._s3 = PrefixGuard(cleaner._s3, root)
            deleted = delete_prefix(cleaner, root)
            time.sleep(5)  # a request already in flight from a worker lands, then goes too
            deleted += delete_prefix(cleaner, root)
            remaining = len(cleaner.list_keys(root))
        say(f"deleted {deleted} objects under {root}; {remaining} remain")
    report = {
        "id": hid, "machines": a.machines, "loops": a.loops, "split": split,
        "io_workers": a.io_workers, "minutes": a.minutes, "task_s": a.task_s,
        "msg_every_s": a.msg_every_s, "live_poll_s": a.live_poll_s, "tick_s": a.tick_s,
        "vast_spacing_s": a.vast_spacing_s, "summary": summarise(results),
        "vast_min_gap_s": _min_gap([t for r in results for t in r.get("vast_stamps", [])]),
        "per_loop": [{k: v for k, v in r.items()
                      if k not in ("times", "traceback", "vast_stamps")}
                     | {"summary": summarise([r]),
                        # (start s, seconds) of every step but the latency samples
                        "timeline": {k: [[round(t, 2), round(d, 3)] for t, d in v]
                                     for k, v in (r.get("times") or {}).items()
                                     if k not in ("up", "down", "pass")}}
                     for r in results],
        "errors": [r.get("traceback") or r["error"] for r in results if "error" in r],
        "r2_deleted": deleted, "r2_remaining": remaining,
    }
    text = json.dumps(report, indent=2)
    print(text)
    if a.json_out is not None:
        a.json_out.write_text(text + "\n")
    return 0 if not report["errors"] and remaining == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
