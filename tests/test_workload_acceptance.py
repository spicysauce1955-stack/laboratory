"""The requesting team's workload acceptance test, run in-process (Plan 3 Task 3).

The world (:mod:`fakes.workload_world`) is the real controller, HTTP server and workload
service in this process; its worker Jobs are real processes running
``experiments/example_workload.py`` with the real worker SDK. The scenario drives it the way a
researcher's laptop does: through :class:`lab.workloads.Workloads` over the real
``ControllerClient`` (P3-R1).

The team's test, step by step:

1. ``max_workers=4``; one append (``load-1``) of N groups x ``p1 = {"k": 1}``; each item
   sleeps 2 ms (``LAB_FIXTURE_ITEM_SLEEP_S``).
2. While items run: the two planned faults (``add-faults``: ``die_mid`` on g0300,
   ``die_after_commit`` on g0301); ``p2 = {"k": 2}`` for g0000..g0199 (``add-p2``), sent twice
   -- the second must be a replay; 100 new groups (``add-groups``) written to a raw socket that
   closes without reading the reply (a lost acknowledgement), then -- once the controller has
   applied it -- resent through the library: a replay, the item count unchanged.
3. Kill one worker while it holds a running item (chosen from ``items(states=["running"])``,
   frozen with SIGSTOP while that is confirmed, so the kill cannot land between items); let
   the two faults fire; drop the client and build a fresh one from the workload ID alone (a
   new laptop home: no pointer file). It must read the same status, moving fields aside, and
   it carries the run to its end.
4. Wait for ``caught_up``; append ``final`` (10 new groups); seal; wait for ``finished``. One
   time budget covers the run; on expiry it fails naming the unresolved items, and a world
   whose tick or HTTP thread has died fails at once instead.
5. The independent oracle (``scripts/acceptance/oracle.py``): every expected key with its
   re-derived value against the manifest and the value on the volume; the ledger audit for
   duplicate accepts, leases out at once (from the claim until the result is handed in:
   P2-R13) and same-group overlaps. Then the planned losses
   against the ledger: exactly the kill and the two faults lost a lease, nothing else (a
   spurious expiry is a finding), each crashed worker's group stayed fenced until that worker
   was gone, and every other worker exited 0 on its own.

Every check is recorded before any is asserted, so a failing run still writes
``<tmp>/acceptance.json`` and ``report.md`` (rendered by ``scripts/acceptance/report.py`` and
printed); ``LAB_ACCEPTANCE_OUT=<dir>`` also copies both there.

**Timing is scaled.** The world's lease is LEASE_TTL_S (production: 120 s), and its record grace,
heartbeat and claim long-poll scale with it, so recovery times here are the world's; the live
runner measures a real cluster's. The full size runs in the default suite (about 20 s on the
developer machine, against the 10 minutes that would have made it opt-in); ``-m acceptance``
selects it alone.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import shutil
import socket
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from core_fixtures import make_repo
from fakes.workload_world import FIXTURE, SAMPLE_S, TOKEN, WorkloadWorld

from lab.backends.openshift import OpenShiftBackend
from lab.openshift.workload.model import AppendRequest
from lab.openshift.workload.results import attempt_dir
from lab.workloads import WaitTimeout, Workloads, create_resources

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, rel: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


oracle = _load("acc_oracle_acceptance", "scripts/acceptance/oracle.py")
report = _load("acc_report_acceptance", "scripts/acceptance/report.py")

MAX_WORKERS = 4
ITEM_SLEEP_S = "0.002"
#: The world's lease (production: 120 s). Large enough that a stall of the shared CPU -- 4
#: workers and a tick that walks every item, on a machine running other suites -- never expires
#: a healthy worker's lease (the longest tick is recorded), small enough to keep recovery short.
LEASE_TTL_S = 10.0
PRODUCTION_LEASE_TTL_S = 120.0
TICK_S = 0.5
NEW_GROUPS, P2_GROUPS, FINAL_GROUPS = 100, 200, 10
FAULTS = {"p3m": ("g0300", {"k": 3, "fault": "die_mid"}),
          "p3c": ("g0301", {"k": 3, "fault": "die_after_commit"})}
FAULT_KEYS = frozenset(f"{g}/{pid}" for pid, (g, _) in FAULTS.items())
#: How often the scenario polls (the library's own waits floor at 30 s; its sleep is shortened).
POLL_S = 0.25
#: A frozen kill candidate's requests already on the wire settle within this.
KILL_SETTLE_S = 0.3
#: Status fields that move while items run; everything else must read the same from a fresh
#: client (``items`` keeps its ``accepted`` total, which only an append moves).
MOVING = ("last_event_seq", "workers", "progress", "waiting_reason")
#: The ledger kinds that end an attempt's lease (the oracle's).
LEASE_ENDS = ("accepted", "released", "attempt_failed", "superseded", "lease_expired")


class ScenarioFailed(Exception):
    """A step that cannot go on (a timeout, a world that stopped running)."""


def gname(i: int) -> str:
    return f"g{i:04d}"


def requests(n: int) -> dict[str, dict[str, Any]]:
    """The appends, by request id (the live runner's, ``workload_acceptance.requests``). The
    expected items follow from these alone."""
    first = [gname(i) for i in range(n)]
    new = [gname(i) for i in range(n, n + NEW_GROUPS)]
    last = [gname(i) for i in range(n + NEW_GROUPS, n + NEW_GROUPS + FINAL_GROUPS)]

    def p1(groups: list[str], rid: str) -> dict[str, Any]:
        return {"request_id": rid, "params": [{"id": "p1", "values": {"k": 1}}],
                "items": [{"group": g, "params": ["p1"]} for g in groups]}

    return {
        "load-1": p1(first, "load-1"),
        "add-faults": {"request_id": "add-faults",
                       "params": [{"id": pid, "values": v} for pid, (_, v) in FAULTS.items()],
                       "items": [{"group": g, "params": [pid]}
                                 for pid, (g, _) in FAULTS.items()]},
        "add-p2": {"request_id": "add-p2", "params": [{"id": "p2", "values": {"k": 2}}],
                   "items": [{"group": gname(i), "params": ["p2"]} for i in range(P2_GROUPS)]},
        "add-groups": p1(new, "add-groups"),
        "final": p1(last, "final"),
    }


def expected_values(n: int) -> dict[str, int]:
    """Every key the appends ask for, with the oracle's own value for it."""
    out: dict[str, int] = {}
    for req in requests(n).values():
        ks = {p["id"]: int(p["values"]["k"]) for p in req["params"]}
        for it in req["items"]:
            for pid in it["params"]:
                out[f"{it['group']}/{pid}"] = oracle.expected_value(it["group"], ks[pid])
    return out


def send_and_drop(port: int, wid: str, request: dict[str, Any]) -> None:
    """The library's append, written whole to a raw socket that is closed without reading a
    byte of the reply: the controller applies it, and its acknowledgement goes nowhere."""
    req = AppendRequest.model_validate(request)
    body = json.dumps({"request": req.model_dump(mode="json"), "digest": req.digest()}).encode()
    head = (f"POST /v1/workloads/{quote(wid, safe='')}/append HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\nX-Lab-Token: {TOKEN}\r\n"
            "Content-Type: application/json\r\nAccept: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode()
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(head + body)
    # closed here: the reply is never read


def stable(status: dict[str, Any]) -> dict[str, Any]:
    """The status without the fields that move while items run."""
    out = {k: v for k, v in status.items() if k not in MOVING}
    out["items"] = {"accepted": (status.get("items") or {}).get("accepted")}
    return out


def pct(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(q * len(ordered)) - 1)], 3)


def at(ev: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(str(ev["at"]).replace("Z", "+00:00"))


def read_ledger(path: Path) -> list[dict[str, Any]]:
    lines = [ln for ln in path.read_text().splitlines() if ln.strip()]
    out = []
    for n, ln in enumerate(lines):
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            if n != len(lines) - 1:  # only a torn last line is tolerated, as the oracle does
                raise
    return out


def lease_counts(events: list[dict[str, Any]], workers: dict[str, Any]) -> dict[str, Any]:
    """Leases out at each claim, three ways. *Out* is the worker limit as the claim route and
    the oracle count it (ruling P2-R13): from ``claimed`` until the worker handed its result in
    (``completion_claimed``) or the lease ended -- recomputed here so the two derivations can
    be checked against each other. *Held by live workers* counts only those whose worker
    process was alive at that moment. *Open* adds the leases handed in and still being
    verified -- informational only: a worker whose complete came back ``pending`` claims its
    next item, so more than the cap open is the design, not a violation."""
    holder: dict[str, str] = {}  # open lease -> worker
    handed_in: set[str] = set()
    most = most_live = most_open = over = open_over = 0
    for ev in events:
        kind, d = ev["kind"], ev.get("data") or {}
        if kind == "claimed":
            holder[str(d["lease_id"])] = str(d["worker_id"])
            t = at(ev)
            out = [w for lease, w in holder.items() if lease not in handed_in]
            live = 0
            for w in out:
                proc = workers.get(w)
                if proc is not None and proc.started_at <= t and (
                        proc.ended_at is None or t < proc.ended_at):
                    live += 1
            most, most_live = max(most, len(out)), max(most_live, live)
            most_open = max(most_open, len(holder))
            over += len(out) > MAX_WORKERS
            open_over += len(holder) > MAX_WORKERS
        elif kind == "completion_claimed":
            handed_in.add(str(d["lease_id"]))
        elif kind in LEASE_ENDS:
            holder.pop(str(d["lease_id"]), None)
            handed_in.discard(str(d["lease_id"]))
    return {"cap": MAX_WORKERS, "max_leases_out": most, "claims_over_cap": over,
            "max_leases_held_by_live_workers": most_live,
            "max_leases_open_incl_being_verified": most_open,
            "claims_with_more_than_cap_open": open_over}


class Scenario:
    """One run of the team's test against ``world``; :meth:`run` does the five steps and
    records every check in :attr:`criteria`, :meth:`write` leaves the evidence."""

    def __init__(self, world: WorkloadWorld, tmp: Path, *, groups: int,
                 budget_s: float) -> None:
        assert groups >= P2_GROUPS
        self.world, self.tmp, self.n, self.budget_s = world, tmp, groups, budget_s
        self.reqs = requests(groups)
        self.criteria: list[dict[str, Any]] = []
        self.timeline: list[dict[str, Any]] = []
        self.notes: list[str] = []
        self.result: dict[str, Any] = {}
        self.aborted: str | None = None
        self.wid: str | None = None
        self.began = time.monotonic()
        self.deadline = self.began + budget_s
        self.t_load: float | None = None
        rss = world.controller_rss_kib()
        self.rss_at_start = rss["current"]
        self.rss_max = rss["current"] or 0
        self.live_max = 0
        self.repo = make_repo(tmp, {"experiments/example_workload.py": FIXTURE.read_text()})
        self.wl = self._workloads(tmp / "laptop")

    # ------------------------------------------------------------------ plumbing

    def _workloads(self, home: Path) -> Workloads:
        """The laptop library on its own home, over the world's real client."""
        backend = OpenShiftBackend(home, self.repo, client_factory=self.world.client)
        return Workloads(backend, sleep=self._sleep)

    def _sleep(self, seconds: float) -> None:
        """The library's poll sleep, shortened (its floor is 30 s, for a real tunnel) and
        checking that the world still runs."""
        self.pulse()
        time.sleep(min(seconds, POLL_S))

    def pulse(self) -> None:
        """Sample memory and live workers; fail at once if the world stopped running."""
        why = self.world.stalled()
        if why is not None:
            raise ScenarioFailed(
                f"the world stopped running: {why}\n{self.world.diagnose(self.wid)}")
        cur = self.world.controller_rss_kib()["current"]
        if cur is not None:
            self.rss_max = max(self.rss_max, cur)
        self.live_max = max(self.live_max, len(self.world.kube.live_workers()))

    def left(self) -> float:
        return max(1.0, self.deadline - time.monotonic())

    def t(self) -> float:
        return round(time.monotonic() - (self.t_load or self.began), 2)

    def check(self, cid: str, ok: bool, measured: Any, threshold: Any) -> bool:
        self.criteria.append({"id": cid, "pass": bool(ok), "measured": measured,
                              "threshold": threshold})
        return bool(ok)

    def mark(self, step: str, status: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.wid is not None
        st = status if status is not None else self.wl.status(self.wid)
        self.timeline.append({"step": step, "t_s": self.t(), "items": dict(st["items"])})
        return st

    def count(self) -> int:
        assert self.wid is not None
        return int(self.wl.status(self.wid)["items"]["accepted"])

    def unresolved(self) -> list[str]:
        assert self.wid is not None
        out: list[str] = []
        for state in ("running", "queued", "failed", "cancelled"):
            try:
                page = self.wl.items(self.wid, states=[state], limit=20)
            except Exception as e:  # noqa: BLE001 -- a diagnosis never raises
                out.append(f"({state} items unreadable: {type(e).__name__}: {e})")
                continue
            out += [f"{i['key']} ({state}, attempt {i['attempts']}: {i['last_reason']})"
                    for i in page["items"]]
            if page.get("total", 0) > len(page["items"]):
                out.append(f"... and {page['total'] - len(page['items'])} more {state}")
        return out

    def until(self, what: str, check: Callable[[], bool], *, within_s: float | None = None
              ) -> None:
        deadline = self.deadline if within_s is None else min(
            self.deadline, time.monotonic() + within_s)
        while not check():
            self.pulse()
            if time.monotonic() > deadline:
                raise ScenarioFailed(
                    f"{what}: not reached in time ({self.budget_s:g}s budget); unresolved "
                    f"items: {self.unresolved()}\n{self.world.diagnose(self.wid)}")
            time.sleep(POLL_S)

    def wait(self, until: str) -> dict[str, Any]:
        assert self.wid is not None
        try:
            st = self.wl.wait(self.wid, until=until,  # type: ignore[arg-type]
                              timeout_s=self.left(), poll_s=POLL_S)
        except WaitTimeout as e:
            raise ScenarioFailed(
                f"{until}: not reached within the {self.budget_s:g}s budget (progress "
                f"{e.status.get('progress')}); unresolved items: {self.unresolved()}\n"
                f"{self.world.diagnose(self.wid)}") from None
        if st.get("progress") == "cancelled":
            raise ScenarioFailed(f"the workload was cancelled while waiting for {until}")
        return st

    # ------------------------------------------------------------------ the five steps

    def run(self) -> None:
        created = self.wl.create(
            command="python experiments/example_workload.py",
            resources=create_resources(accelerators=None, cpus=None, memory=None, mount=None,
                                       secret_env=None),
            max_workers=MAX_WORKERS, name="workload-acceptance")
        wid = self.wid = str(created["workload_id"])

        # 1. the first batch
        self.t_load = time.monotonic()
        r1 = self.wl.append(wid, self.reqs["load-1"])
        self.mark(f"1. added {self.n:,} groups x p1 (load-1)")
        self.until("a worker is running an item",
                   lambda: self.wl.status(wid)["items"]["running"] >= 1, within_s=120)

        # 2. appends while items run
        at_step2 = self.mark("2. workers are running items: the extra batches start")
        faults = self.wl.append(wid, self.reqs["add-faults"])
        first = self.wl.append(wid, self.reqs["add-p2"])
        before = self.count()
        again = self.wl.append(wid, self.reqs["add-p2"])
        after = self.count()
        self.check("duplicate_append_replayed",
                   first.get("replayed") is False and first.get("items_added") == P2_GROUPS
                   and again.get("replayed") is True and after == before,
                   {"first_replayed": first.get("replayed"),
                    "first_items_added": first.get("items_added"),
                    "again_replayed": again.get("replayed"), "items_before": before,
                    "items_after": after},
                   "the second send is a replay and the item count does not move")
        self.lost_ack(wid)
        self.check("appends_mid_run",
                   at_step2["items"]["queued"] > 0 and at_step2["items"]["running"] >= 1,
                   {"queued": at_step2["items"]["queued"],
                    "running": at_step2["items"]["running"],
                    "succeeded": at_step2["items"]["succeeded"]},
                   "items still queued and running when the extra batches began")
        self.mark("2. extra batches added (add-faults, add-p2 x2, add-groups lost-ack + resend)")

        # 3. a killed worker, the two faults, a client restart
        victim = self.kill_one(wid)
        self.result["victim"] = victim
        self.mark(f"3. killed worker {victim['worker']} while it held {victim['key']}")
        self.until("both planned faults fired (two workers exited 9)",
                   lambda: sum(1 for w in self.world.kube.workers() if w.returncode == 9) >= 2)
        self.mark("3. both planned faults have fired")
        self.restart_client(wid)

        # 4. catch up, the final batch, seal, finish
        caught = self.wait("caught_up")
        self.mark("4. caught up", caught)
        final = self.wl.append(wid, self.reqs["final"])
        sealed = self.wl.seal(wid)
        self.mark(f"4. added the final {FINAL_GROUPS} groups, then sealed")
        done = self.wait("finished")
        t_finished = time.monotonic()
        self.mark("4. finished", done)
        self.result["run_s"] = round(t_finished - self.t_load, 2)
        self.check("receipts", r1.get("items_added") == self.n
                   and faults.get("items_added") == len(FAULTS)
                   and final.get("items_added") == FINAL_GROUPS
                   and sealed.get("workload_id") == wid,
                   {"load-1": r1.get("items_added"), "add-faults": faults.get("items_added"),
                    "final": final.get("items_added"), "sealed": sealed.get("phase")},
                   "each first send added what it asked for")
        # With the workload finished, every worker is told to stop at its next claim.
        try:
            self.until("every worker exited on its own",
                       lambda: not self.world.kube.live_workers(), within_s=60)
        except ScenarioFailed as e:
            self.notes.append(str(e).splitlines()[0])
        manifest = self.wl.manifest(wid)
        self.pulse()
        self.world.stop()  # every worker reaped (killed, if one was still there), server shut
        self.check("no_leftover_processes",
                   not self.world.kube.live_workers() and not self.world.kube.orphans(),
                   {"live": [w.pid for w in self.world.kube.live_workers()],
                    "orphans": self.world.kube.orphans()}, "none")

        # 5. the oracle
        self.judge(wid, manifest, victim)

    def lost_ack(self, wid: str) -> None:
        """``add-groups`` with its acknowledgement lost, then resent through the library."""
        before = self.count()
        send_and_drop(self.world.port, wid, self.reqs["add-groups"])
        t0 = time.monotonic()
        try:
            self.until("the dropped append was applied",
                       lambda: self.count() >= before + NEW_GROUPS, within_s=30)
            landed = True
        except ScenarioFailed:
            landed = False
        landed_s = round(time.monotonic() - t0, 3)
        mid = self.count()
        resend = self.wl.append(wid, self.reqs["add-groups"])
        after = self.count()
        self.check("lost_ack_append",
                   landed and resend.get("replayed") is True
                   and mid == after == before + NEW_GROUPS,
                   {"applied_without_reply_read": landed, "applied_within_s": landed_s,
                    "resend_replayed": resend.get("replayed"), "items_before": before,
                    "items_after_drop": mid, "items_after_resend": after},
                   f"applied once (+{NEW_GROUPS}); the resend is a replay, count unchanged")
        if not landed:
            raise ScenarioFailed(f"the append whose reply was dropped never landed: item count "
                                 f"{mid}, expected {before + NEW_GROUPS}")

    def kill_one(self, wid: str) -> dict[str, Any]:
        """Kill the first worker seen holding a running item. It is frozen (SIGSTOP) while a
        fresh read confirms it still holds an open lease -- after KILL_SETTLE_S, so a request it
        had already sent is settled -- and only then SIGKILLed, so the kill lands mid-item and
        never on a worker between items (or before its first claim: the 'blocked' rule)."""
        tried: list[str] = []
        deadline = time.monotonic() + min(120.0, self.left())
        while time.monotonic() < deadline:
            self.pulse()
            for it in self.wl.items(wid, states=["running"])["items"]:
                att = (it.get("history") or [{}])[-1]
                w = att.get("worker_id")
                if not w or att.get("outcome") is not None or it["key"] in FAULT_KEYS:
                    continue  # a fault's worker is the fault's to end
                tried.append(w)
                if not self.world.kube.freeze_worker(w):
                    continue
                time.sleep(KILL_SETTLE_S)
                held = [i for i in self.wl.items(wid, states=["running"])["items"]
                        if (i.get("history") or [{}])[-1].get("worker_id") == w
                        and i["history"][-1].get("outcome") is None]
                if held:
                    h = held[0]["history"][-1]
                    self.world.kube.kill_worker(w)
                    killed = next(x for x in self.world.kube.workers() if x.job_id == w)
                    return {"worker": w, "key": held[0]["key"], "attempt": h["n"],
                            "lease_id": h["lease_id"], "returncode": killed.returncode,
                            "candidates_tried": len(tried)}
                self.world.kube.thaw_worker(w)  # it was between items: not this one
            time.sleep(0.05)
        raise ScenarioFailed(f"no worker could be caught holding a running item (tried "
                             f"{tried})\n{self.world.diagnose(wid)}")

    def restart_client(self, wid: str) -> None:
        """Drop the client; a fresh one, on a laptop home that has never seen this workload
        (no pointer file), from the workload ID alone."""
        old = self.wl.status(wid)
        home = self.tmp / "laptop-after-restart"
        t0 = time.monotonic()
        fresh = self._workloads(home)
        new = fresh.status(wid)
        restart_s = round(time.monotonic() - t0, 3)
        pointer = (home / "workloads" / f"{wid}.json").exists()
        same = stable(old) == stable(new)
        diff = sorted(k for k in set(stable(old)) | set(stable(new))
                      if stable(old).get(k) != stable(new).get(k))
        self.check("client_restart", same and not pointer,
                   {"same_status": same, "pointer_file_used": pointer,
                    "fields_compared": sorted(stable(old)), "fields_differing": diff,
                    "read_in_s": restart_s},
                   "the same status (moving fields aside), from the workload ID alone")
        self.result["client_restart_s"] = restart_s
        self.wl = fresh  # the old client is dropped: the rest of the run is the fresh one's
        self.mark("3. client restarted: a fresh client from the workload ID alone", new)

    # ------------------------------------------------------------------ step 5

    def judge(self, wid: str, manifest: dict[str, Any], victim: dict[str, Any]) -> None:
        wdir = self.world.root / "workloads" / wid
        ledger_path = wdir / "ledger.jsonl"
        expected = expected_values(self.n)

        def read_value(key: str, view: dict[str, Any]) -> int | None:
            n = view.get("accepted_attempt")
            if not isinstance(n, int):
                return None
            try:
                got = json.loads((attempt_dir(wdir, key, n) / "committed" / "value.json")
                                 .read_text())["value"]
            except (OSError, ValueError, KeyError):
                return None
            return got if isinstance(got, int) else None

        cmp_ = oracle.compare(manifest, expected, read_value)
        audit = oracle.audit_ledger(ledger_path)
        events = read_ledger(ledger_path)
        items = {str(v["key"]): v for v in manifest.get("items", [])}

        counts = {
            "missing": len(cmp_["missing"]) + len(cmp_["not_succeeded"]),
            "duplicate_accepts": audit.duplicate_accepts,
            "wrong_values": len(cmp_["wrong_values"]),
            "limit_violations": max(0, audit.max_leases_out - MAX_WORKERS),
            "same_group_overlaps": audit.same_group_overlaps,
            "unexpected": len(cmp_["unexpected"]),
        }
        for k, v in counts.items():
            self.check(k, v == 0, v, 0)
        self.check("every_item_succeeded",
                   cmp_["counts"]["succeeded"] == len(expected) == cmp_["counts"]["manifest"],
                   cmp_["counts"], "every expected item succeeded, nothing else")
        self.check("concurrency_exercised", audit.max_leases_out >= 2,
                   {"max_leases_out": audit.max_leases_out, "cap": MAX_WORKERS},
                   "at least 2 items worked on at once (else the cap was never tested)")

        # Each batch is in the record once: a replay or a lost reply never re-applied one.
        applied: dict[str, int] = {}
        for ev in events:
            if ev["kind"] == "appended":
                rid = str(ev["data"]["receipt"]["request_id"])
                applied[rid] = applied.get(rid, 0) + 1
        self.check("requests_applied_once", applied == dict.fromkeys(self.reqs, 1), applied,
                   "each request id applied exactly once")

        # The planned losses, and only those.
        workers = {w.job_id: w for w in self.world.kube.workers()}
        p3m, p3c = items.get("g0300/p3m") or {}, items.get("g0301/p3c") or {}
        w_mid = ((p3m.get("history") or [{}])[0]).get("worker_id")
        w_commit = ((p3c.get("history") or [{}])[0]).get("worker_id")
        losses = []
        for ev in events:
            d = ev.get("data") or {}
            if ev["kind"] == "lease_expired":
                losses.append(("lease_expired", str(d["key"]), str(d["worker_id"])))
            elif ev["kind"] == "accepted" and d.get("fence_worker") is not None:
                losses.append(("accepted_at_expiry", str(d["key"]), str(d["fence_worker"])))
            elif ev["kind"] == "fence_set":
                losses.append(("fence_set", str(d["key"]), str(d["worker_id"])))
        planned = {(victim["key"], victim["worker"]), ("g0300/p3m", w_mid),
                   ("g0301/p3c", w_commit)}
        lost = [(key, w) for _, key, w in losses]
        kinds = {(key, w): kind for kind, key, w in losses}
        self.check("lease_losses_as_planned",
                   Counter(lost) == Counter(planned)
                   and kinds.get(("g0300/p3m", w_mid)) == "lease_expired"
                   and kinds.get(("g0301/p3c", w_commit)) == "accepted_at_expiry",
                   {"lease_expired": sum(1 for k, *_ in losses if k == "lease_expired"),
                    "accepted_at_expiry": sum(1 for k, *_ in losses
                                              if k == "accepted_at_expiry"),
                    "unplanned": sorted(f"{k}@{w}"
                                        for k, w in (Counter(lost) - Counter(planned)).elements()),
                    "planned_not_seen": sorted(f"{k}@{w}" for k, w in planned - set(lost))},
                   "exactly the kill, die_mid (expired) and die_after_commit (accepted at "
                   "expiry)")

        # The killed worker.
        vw = workers.get(victim["worker"])
        vitem = items.get(victim["key"]) or {}
        self.check("worker_killed_mid_item",
                   vw is not None and vw.returncode == -9 and vw.killed
                   and vitem.get("state") == "succeeded"
                   and (victim["key"], victim["worker"]) in set(lost),
                   {"worker": victim["worker"], "key": victim["key"],
                    "returncode": None if vw is None else vw.returncode,
                    "lost_as": kinds.get((victim["key"], victim["worker"])),
                    "accepted_attempt": vitem.get("accepted_attempt"),
                    "candidates_tried": victim["candidates_tried"]},
                   "SIGKILLed holding an open lease; the item still succeeded")

        # The two faults, through the SDK.
        self.check("faults_fired",
                   w_mid in workers and w_commit in workers
                   and workers[w_mid].returncode == 9 and workers[w_commit].returncode == 9,
                   {"die_mid": None if w_mid not in workers else workers[w_mid].returncode,
                    "die_after_commit": None if w_commit not in workers
                    else workers[w_commit].returncode},
                   "both fault workers exited 9")
        self.check("die_mid_recovered",
                   p3m.get("state") == "succeeded" and p3m.get("accepted_attempt") == 2
                   and audit.accepted.get("g0300/p3m") == 2
                   and read_value("g0300/p3m", p3m) == expected["g0300/p3m"],
                   {"state": p3m.get("state"), "accepted_attempt": p3m.get("accepted_attempt"),
                    "attempts": p3m.get("attempts"),
                    "value_right": read_value("g0300/p3m", p3m) == expected["g0300/p3m"]},
                   "succeeded at attempt 2 with the right value")
        accepts = sum(1 for ev in events if ev["kind"] == "accepted"
                      and ev["data"]["key"] == "g0301/p3c")
        claims = sum(1 for ev in events if ev["kind"] == "claimed"
                     and ev["data"]["key"] == "g0301/p3c")
        self.check("die_after_commit_kept",
                   p3c.get("state") == "succeeded" and p3c.get("accepted_attempt") == 1
                   and p3c.get("attempts") == 1 and accepts == 1 and claims == 1
                   and read_value("g0301/p3c", p3c) == expected["g0301/p3c"],
                   {"state": p3c.get("state"), "accepted_attempt": p3c.get("accepted_attempt"),
                    "attempts": p3c.get("attempts"), "accept_events": accepts,
                    "claims": claims,
                    "value_right": read_value("g0301/p3c", p3c) == expected["g0301/p3c"]},
                   "one attempt, accepted once from its committed result, right value")
        self.check_fences(events, sorted(planned, key=str), workers)

        # Every other worker ended on its own with 0.
        planned_rc = {victim["worker"]: -9, w_mid: 9, w_commit: 9}
        odd = {j: w.returncode for j, w in workers.items()
               if w.returncode != planned_rc.get(j, 0)}
        self.check("workers_exited_cleanly", not odd,
                   {"workers_started": len(workers), "unexpected_exits": odd,
                    "max_live_worker_processes": self.live_max},
                   "0 for all but the killed worker (-9) and the two faults (9)")
        errors = self.world.tick_errors
        self.check("controller_clean",
                   not self.world.tick_failures and self.world.tick_error_count == 0,
                   {"tick_errors": self.world.tick_error_count,
                    "first_errors": errors[:5], "ticks_raised": len(self.world.tick_failures),
                    "ticks": self.world.ticks, "longest_tick_s": round(self.world.tick_max_s, 3)},
                   "no tick error, no tick raised")

        # Measurements.
        lat = audit.queue_latency_s
        recoveries = []
        for what, key, w in (("worker killed mid-item", victim["key"], victim["worker"]),
                             ("crash mid-computation (die_mid)", "g0300/p3m", w_mid),
                             ("crash after saving the result (die_after_commit)", "g0301/p3c",
                              w_commit)):
            proc = workers.get(str(w))
            died = None if proc is None else proc.ended_at
            retry = None if died is None else next(
                (ev for ev in events if ev["kind"] == "claimed" and ev["data"]["key"] == key
                 and at(ev) > died), None)
            accept = next((ev for ev in events if ev["kind"] == "accepted"
                           and ev["data"]["key"] == key), None)
            how = {"lease_expired": "its lease expired and the item was run again",
                   "accepted_at_expiry": "its saved result was accepted when its lease expired"
                   }.get(kinds.get((key, str(w)), ""), "not seen")
            recoveries.append({
                "what": what, "key": key, "worker": w, "how": how,
                "retried_after_s": None if died is None or retry is None
                else round((at(retry) - died).total_seconds(), 2),
                "recovered_after_s": None if died is None or accept is None
                else round((at(accept) - died).total_seconds(), 2)})
        concurrency = lease_counts(events, workers)
        concurrency["max_live_worker_processes_sampled"] = self.live_max
        self.result["concurrency"] = concurrency
        assert concurrency["max_leases_out"] == audit.max_leases_out, (
            f"two derivations of leases out disagree: oracle {audit.max_leases_out}, "
            f"lease_counts {concurrency}")
        if concurrency["claims_with_more_than_cap_open"]:
            self.notes.append(
                f"Worker cap: at {concurrency['claims_with_more_than_cap_open']} moments more "
                f"than {MAX_WORKERS} items were open at once (at most "
                f"{concurrency['max_leases_open_incl_being_verified']}): some of them had "
                "already been handed in and were only waiting for their result to be checked. "
                "By design such an item no longer counts against the cap, so the next item "
                "could start; items still being computed never numbered more than "
                f"{concurrency['max_leases_out']} at once.")
        # The spec's second measure of the cap: worker processes running at once (sampled), and
        # leases held by workers that were alive.
        self.check("workers_within_cap",
                   self.live_max <= MAX_WORKERS
                   and concurrency["max_leases_held_by_live_workers"] <= MAX_WORKERS,
                   {"max_live_worker_processes_sampled": self.live_max,
                    "max_leases_held_by_live_workers":
                    concurrency["max_leases_held_by_live_workers"], "cap": MAX_WORKERS},
                   f"at most {MAX_WORKERS} worker processes, and leases held by live workers")
        peaks = self.world.kube.worker_peaks_kib()
        rss = self.world.controller_rss_kib()
        total_s = round(time.monotonic() - self.began, 1)
        self.result.update({
            "counts": counts,
            "items": cmp_["counts"],
            "max_leases_out": audit.max_leases_out,
            "queue_latency_s": {"p50": pct(lat, 0.5), "p95": pct(lat, 0.95),
                                "max": round(max(lat), 3) if lat else None},
            "items_per_s": round(len(expected) / self.result["run_s"], 2)
            if self.result.get("run_s") else None,
            "recovery_s": [round(x, 2) for x in audit.recovery_s],
            "recoveries": recoveries,
            "concurrency": concurrency,
            "peak_rss_kib": {
                "controller_process": self.rss_max,
                "workers": max(peaks) if peaks else None,
                "controller_process_at_start": self.rss_at_start,
                "controller_process_growth": None if self.rss_at_start is None
                else self.rss_max - self.rss_at_start,
                "test_process_peak_ever": rss["peak"],
                "workers_median": sorted(peaks)[len(peaks) // 2] if peaks else None,
                "workers_measured": len(peaks),
                "what": {
                    "controller_process": (
                        "The controller runs inside the test process here, so this is that "
                        "process's largest resident memory seen during the run (sampled every "
                        f"{POLL_S:g} s): controller, HTTP server, test code and pytest together "
                        "-- an upper bound for the controller alone."),
                    "workers": ("The largest peak memory of any one worker process: each "
                                "process's own high-water mark (VmHWM), read from the system "
                                f"every {SAMPLE_S:g} s while it ran."),
                    "test_process_peak_ever": (
                        "The test process's peak since it started (getrusage RUSAGE_SELF); it "
                        "includes every earlier test in the same session."),
                }},
            "tick": {"ticks": self.world.ticks, "longest_s": round(self.world.tick_max_s, 3),
                     "mean_s": round(self.world.tick_total_s / max(1, self.world.ticks), 4),
                     "errors": self.world.tick_error_count},
            "workers_started": len(workers),
            "max_live_worker_processes": self.live_max,
            "wall_s": total_s,
            "details": {"missing": cmp_["missing"][:50],
                        "not_succeeded": [
                            {"key": k, "state": items[k].get("state"),
                             "last_reason": items[k].get("last_reason")}
                            for k in cmp_["not_succeeded"][:50]],
                        "unexpected": cmp_["unexpected"][:50],
                        "wrong_values": cmp_["wrong_values"][:50]},
        })

    def check_fences(self, events: list[dict[str, Any]], planned: list[tuple[str, Any]],
                     workers: dict[str, Any]) -> None:
        """For each crashed worker: its group stays fenced until the worker is gone (its
        ``fence_cleared`` comes after its process ended), and nothing in that group is claimed
        from the lost attempt's claim until that ``fence_cleared``."""
        seen: list[dict[str, Any]] = []
        ok = True
        for key, w in planned:
            group = key.split("/", 1)[0]
            claim = next((ev for ev in events if ev["kind"] == "claimed"
                          and ev["data"]["key"] == key and ev["data"]["worker_id"] == w), None)
            cleared = next((ev for ev in events if ev["kind"] == "fence_cleared"
                            and ev["data"]["key"] == key and ev["data"]["worker_id"] == w), None)
            proc = workers.get(str(w))
            gone_at = None if proc is None else proc.ended_at
            between = [] if claim is None or cleared is None else [
                ev["data"]["key"] for ev in events
                if ev["kind"] == "claimed" and claim["seq"] < ev["seq"] < cleared["seq"]
                and str(ev["data"]["key"]).split("/", 1)[0] == group]
            nxt = None if cleared is None else next(
                (ev for ev in events if ev["kind"] == "claimed" and ev["seq"] > cleared["seq"]
                 and str(ev["data"]["key"]).split("/", 1)[0] == group), None)
            this_ok = (claim is not None and cleared is not None and gone_at is not None
                       and at(cleared) >= gone_at and not between)
            ok = ok and this_ok
            seen.append({
                "key": key, "worker": w, "fenced_until_gone": this_ok,
                "worker_gone_s_before_fence_cleared": None if cleared is None or gone_at is None
                else round((at(cleared) - gone_at).total_seconds(), 3),
                "claims_in_group_while_fenced": between,
                "next_claim_in_group": None if nxt is None else nxt["data"]["key"]})
        self.check("fence_held", ok, seen,
                   "each crashed worker's group: no claim until its fence cleared, and the "
                   "fence cleared only after the worker process was gone")

    # ------------------------------------------------------------------ evidence

    def write(self) -> dict[str, Any]:
        """acceptance.json and report.md under ``tmp`` (and LAB_ACCEPTANCE_OUT); the result."""
        out = {
            "scenario": (f"In-process run, {self.n:,} groups: tests/test_workload_acceptance.py "
                         "(real controller, worker library and worker processes; simulated "
                         "cluster)"),
            "passed": self.aborted is None and bool(self.criteria)
            and all(c["pass"] for c in self.criteria),
            "aborted": self.aborted,
            "workload_id": self.wid,
            "settings": {"groups": self.n, "records_per_group": oracle.RECORDS_PER_GROUP,
                         "max_workers": MAX_WORKERS, "item_sleep_s": float(ITEM_SLEEP_S),
                         "lease_ttl_s": LEASE_TTL_S,
                         "production_lease_ttl_s": PRODUCTION_LEASE_TTL_S, "tick_s": TICK_S,
                         "budget_s": self.budget_s},
            **self.result,
            "timeline": self.timeline,
            "criteria": self.criteria,
            "notes": self.notes,
        }
        out.setdefault("wall_s", round(time.monotonic() - self.began, 1))
        text = json.dumps(out, indent=1, sort_keys=True, default=str) + "\n"
        md = report.render(json.loads(text))
        (self.tmp / "acceptance.json").write_text(text)
        (self.tmp / "report.md").write_text(md)
        dest = os.environ.get("LAB_ACCEPTANCE_OUT", "").strip()
        if dest:
            d = Path(dest) / f"groups-{self.n}"
            d.mkdir(parents=True, exist_ok=True)
            shutil.copy(self.tmp / "acceptance.json", d / "acceptance.json")
            shutil.copy(self.tmp / "report.md", d / "report.md")
        print(md)
        return out


@pytest.fixture
def world(tmp_path: Path) -> Iterator[WorkloadWorld]:
    """A started world, stopped -- every worker killed and reaped, the constants restored --
    however the test ends."""
    w = WorkloadWorld(tmp_path / "lab-data", lease_ttl_s=LEASE_TTL_S, tick_s=TICK_S,
                      worker_env={"LAB_FIXTURE_ITEM_SLEEP_S": ITEM_SLEEP_S})
    try:
        w.start()
        yield w
    finally:
        w.stop()


def run_acceptance(world: WorkloadWorld, tmp: Path, *, groups: int,
                   budget_s: float) -> dict[str, Any]:
    sc = Scenario(world, tmp, groups=groups, budget_s=budget_s)
    try:
        sc.run()
    except BaseException as e:
        sc.aborted = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
        raise
    finally:
        result = sc.write()
    failed = [c for c in sc.criteria if not c["pass"]]
    conc = result.get("concurrency") or {}
    assert not failed, ("acceptance criteria not met:\n" + "\n".join(
        f"  {c['id']}: measured {c['measured']}, needed {c['threshold']}" for c in failed)
        + f"\nconcurrency: {conc}\n{world.diagnose(sc.wid)}")
    return result


@pytest.mark.acceptance
def test_the_teams_acceptance_test_at_full_size(world: WorkloadWorld, tmp_path: Path) -> None:
    """2,000 groups x 1,000 records, at most 4 workers: the team's test as written."""
    run_acceptance(world, tmp_path, groups=2000, budget_s=15 * 60)
