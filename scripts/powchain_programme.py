#!/usr/bin/env python3
"""Launch the powchain D=64 measurement programme's fleet runs inside a money cap and a deadline.

    python scripts/powchain_programme.py PLAN.json --block N|all --run-dir DIR
        [--dry-run] [--cap-usd 500] [--deadline ISO] [--max-salad 45] [--max-vast 120]
        [--k-override 2^24] [--env-file PATH]

Each plan entry becomes one ``lab sweep --embarrassingly-parallel`` fixed-fleet run, launched from
``--run-dir`` (a checkout) as ``uv run --all-extras lab sweep ...``. Every lab call goes through
an injected ``Runner`` (tests never start a subprocess).

The money rule, checked before EVERY launch (the ledger):

    spent      the accounted ``fleet.spent_usd`` of the programme's finished runs' manifests
               (an unreadable manifest counts at the run's full budget)
    committed  the FULL ``budget_usd`` of every run still active
    launch only if  spent + committed + the new run's budget <= cap

Runs are launched strictly in plan order. Provider ceilings (``--max-salad``/``--max-vast``,
machines in flight) queue a run; Vast-using launches are 60 s apart. A run that has rented no
machine 10 min after its launch is cancelled. At ``--deadline`` nothing more launches and every
active run is cancelled. Runs are watched with ``lab wait --done-file`` (one process each), never
a status loop. Every action is appended to ``<run-dir>/programme.jsonl``.

``--env-file`` is a file of ``export NAME=value`` lines (key-file paths, org/project names, PATH)
loaded into the launches' environment. Its values are never printed or logged.

Exit codes: 0 all runs finished; 2 bad plan/args; 3 a teardown could not be confirmed (or a
launch's outcome could not be read): a machine may still bill, run ``lab reconcile``; 4 the
deadline cancelled something; 5 a run was refused by the cap, can never fit a ceiling, or its launch created nothing.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

PROVIDERS = ("salad", "vast", "runpod")
TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "preempted"}
VAST_STAGGER_S = 60.0
NO_RENT_S = 600.0
WAIT_SLACK_S = 45 * 60.0
POLL_S = 30.0
LAUNCH_CALL_S = 1800.0
UNKNOWN_SETTLE_S = 120.0
UNKNOWN_GIVEUP_S = 3600.0
HEADROOM = 1.25
CANCEL_GRACE_S = 900.0
REQUIRED = ("name", "providers", "accelerator", "machines", "difficulty", "groups", "group_size",
            "work", "key_seed", "measure_target_matches", "measure_max_s", "budget_usd",
            "timeout", "vast_interruptible")


class PlanError(ValueError):
    pass


@dataclass
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class Handle(Protocol):
    def poll(self) -> int | None: ...


class Runner(Protocol):
    def run(self, argv: list[str], env: dict[str, str], cwd: str,
            timeout: float | None = None) -> Result: ...
    def spawn(self, argv: list[str], env: dict[str, str], cwd: str) -> Handle: ...


class SubprocessRunner:
    """The real runner: the only place a process is started."""

    def run(self, argv: list[str], env: dict[str, str], cwd: str,
            timeout: float | None = None) -> Result:
        limit = timeout or LAUNCH_CALL_S
        try:
            p = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True,
                               timeout=limit, check=False)
        except subprocess.TimeoutExpired:
            return Result(124, "", f"timed out after {limit:.0f} s")
        return Result(p.returncode, p.stdout, p.stderr)

    def spawn(self, argv: list[str], env: dict[str, str], cwd: str) -> Handle:
        return subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Clock:
    def now(self) -> float:
        return time.time()

    def sleep(self, s: float) -> None:
        time.sleep(s)


# ---- plan --------------------------------------------------------------------------------


def parse_k(text: str) -> int:
    m = re.fullmatch(r"\s*2\^(\d+)\s*", text)
    k = 1 << int(m.group(1)) if m else int(text)
    if k < 1:
        raise PlanError(f"--k-override {text!r} must be positive")
    return k


@dataclass
class Entry:
    block: str
    raw: dict[str, Any]

    @property
    def name(self) -> str:
        return str(self.raw["name"])

    @property
    def budget(self) -> float:
        return float(self.raw["budget_usd"])

    @property
    def providers(self) -> list[str]:
        return list(self.raw["providers"])

    def need(self) -> dict[str, int]:
        """Machines this run holds at once, per provider (``machines_by`` or all of ``machines``
        on each of its providers: the larger reading, so a ceiling is never exceeded)."""
        by = self.raw.get("machines_by")
        if by:
            return {p: int(n) for p, n in by.items()}
        return {p: int(self.raw["machines"]) for p in self.providers}


def load_plan(path: Path, block: str, k_override: int | None = None) -> tuple[dict[str, Any],
                                                                              list[Entry]]:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PlanError(f"cannot read plan {path}: {e}") from None
    blocks = plan.get("blocks")
    if not isinstance(blocks, dict) or not blocks:
        raise PlanError("plan has no 'blocks'")
    keys = sorted(blocks, key=int) if block == "all" else [block]
    entries: list[Entry] = []
    for k in keys:
        if k not in blocks:
            raise PlanError(f"plan has no block {k!r} (has {', '.join(sorted(blocks))})")
        for raw in blocks[k]:
            entries.append(Entry(k, dict(raw)))
    names: set[str] = set()
    seeds: dict[int, str] = {}
    for b in blocks.values():  # uniqueness over the whole plan, not just the selection
        for raw in b:
            seeds_owner = seeds.setdefault(int(raw.get("key_seed", -1)), str(raw.get("name")))
            if seeds_owner != raw.get("name"):
                raise PlanError(f"key_seed {raw['key_seed']} is used by both {seeds_owner} "
                                f"and {raw.get('name')}")
    for e in entries:
        r = e.raw
        missing = [k for k in REQUIRED if k not in r]
        if missing:
            raise PlanError(f"{r.get('name', '?')}: missing {', '.join(missing)}")
        if e.name in names:
            raise PlanError(f"duplicate run name {e.name!r}")
        names.add(e.name)
        if not r["providers"] or any(p not in PROVIDERS for p in r["providers"]):
            raise PlanError(f"{e.name}: providers must be a non-empty subset of {PROVIDERS}")
        if int(r["machines"]) < 1 or float(r["budget_usd"]) <= 0:
            raise PlanError(f"{e.name}: machines and budget_usd must be positive")
        by = r.get("machines_by")
        if by and (set(by) - set(r["providers"]) or sum(int(n) for n in by.values())
                   != int(r["machines"])):
            raise PlanError(f"{e.name}: machines_by must name its providers and sum to machines")
        if r["vast_interruptible"] and "vast" not in r["providers"]:
            raise PlanError(f"{e.name}: vast_interruptible needs vast in providers")
        if r.get("k_from_override") and k_override is not None:
            n = int(r["groups"])
            if k_override % n:
                raise PlanError(f"{e.name}: --k-override {k_override} not divisible by "
                                f"groups {n}")
            m = k_override // n
            r["group_size"] = f"{m}-{m}"
    return plan, entries


# ---- tasks -------------------------------------------------------------------------------


def per_machine_tasks(plan: dict[str, Any], e: Entry) -> int:
    """Tasks one machine can work through before the run's max_s: ceil(max_s / (work /
    slowest rate of the entry's accelerator))."""
    rates = plan.get("rates_log2") or {}
    acc = e.raw["accelerator"]
    if acc not in rates:
        raise PlanError(f"{e.name}: no slowest rate for accelerator {acc!r} in the plan")
    task_s = float(e.raw["work"]) / 2 ** float(rates[acc])
    return max(1, math.ceil(float(e.raw["measure_max_s"]) / task_s))


def required_tasks(plan: dict[str, Any], e: Entry) -> int:
    """machines x per-machine tasks x 1.25 headroom, rounded up. Tasks a run never reaches
    cost nothing: the referee's stop rule ends the run."""
    headroom = float(plan.get("headroom", HEADROOM))
    return math.ceil(round(int(e.raw["machines"]) * per_machine_tasks(plan, e) * headroom, 9))


def task_count(plan: dict[str, Any], e: Entry) -> int:
    pinned = e.raw.get("tasks")
    return int(pinned) if pinned is not None else required_tasks(plan, e)


def tasks_short(plan: dict[str, Any], e: Entry) -> str | None:
    pinned = e.raw.get("tasks")
    need = required_tasks(plan, e)
    if pinned is not None and int(pinned) < need:
        return f"pins {pinned} tasks, needs {need}"
    return None


# ---- command -----------------------------------------------------------------------------


def seconds_of(text: str) -> float:
    from lab._util import parse_duration
    s = parse_duration(text)
    if s is None:
        raise PlanError(f"bad duration {text!r}")
    return s


def build_command(plan: dict[str, Any], e: Entry) -> list[str]:
    """``lab sweep`` for one entry: the d5-launch template with fixed fleets (``--machines N
    --accelerators MODEL:1``) and the measure-mode grid keys."""
    L = plan["launch"]
    r = e.raw
    argv = ["uv", "run", "--all-extras", "lab", "sweep", "-c", L["command"],
            "--embarrassingly-parallel", "--machines", str(r["machines"]),
            "--image", L["image"], "--accelerators", f"{r['accelerator']}:1",
            "--uv-project", L["uv_project"], "--work-key", "work", "--cycles-metric", "tries",
            "--verifier", L["verifier"], "--referee", L["referee"], "--yes"]
    grid: list[tuple[str, Any]] = [
        ("groups", r["groups"]), ("group_size", r["group_size"]),
        ("prime_seed", L["prime_seed"]), ("key_seed", r["key_seed"]),
        ("backend", L["backend"]), ("chains", L["chains"]), ("difficulty", r["difficulty"]),
        ("work", r["work"]), ("v_mode", L["v_mode"]), ("rotate_s", L["rotate_s"]),
        ("mode", "measure"), ("measure_target_matches", r["measure_target_matches"]),
        ("measure_max_s", r["measure_max_s"]), ("measure_max_tries", L["measure_max_tries"])]
    for k, v in grid:
        argv += ["--grid", f"{k}={v}"]
    argv += ["--seeds", f"0-{task_count(plan, e) - 1}", "--providers", ",".join(e.providers)]
    if "salad" in e.providers:
        argv += ["--salad-priority", L["salad_priority"]]
    if r["vast_interruptible"]:
        argv += ["--vast-interruptible"]
    argv += ["--budget", f"{e.budget:g}", "--timeout", str(r["timeout"])]
    return argv


def load_env_file(path: Path) -> dict[str, str]:
    """``export NAME=value`` lines. Values are never printed or logged by this script."""
    env: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        name, sep, value = line.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name.strip()):
            raise PlanError(f"env file: cannot read a line (line text withheld): "
                            f"{name.strip()[:20]!r}")
        v = value.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        env[name.strip()] = v
    return env


# ---- the programme -----------------------------------------------------------------------


@dataclass
class Active:
    entry: Entry
    run_id: str
    launched_at: float
    handle: Handle | None = None
    wait_tries: int = 0
    cancelled_at: float | None = None
    rented: bool = False
    done_file: str = ""


@dataclass
class Unknown:
    """A launch whose outcome is unreadable: booked at its full budget until the runs dir or
    ``lab list`` shows whether a run was created."""
    entry: Entry
    at: float
    before: set[str] | None  # run ids that existed at launch (None: judge by key_seed alone)
    key: str


@dataclass
class Programme:
    plan: dict[str, Any]
    entries: list[Entry]
    run_dir: Path
    runner: Runner
    clock: Clock
    env: dict[str, str]
    cap_usd: float = 500.0
    deadline: float | None = None
    max_salad: int = 45
    max_vast: int = 120
    poll_s: float = POLL_S
    secrets: list[str] = field(default_factory=list)
    exit_code: int = 0
    launched: dict[str, dict[str, Any]] = field(default_factory=dict)  # name -> {run_id,budget}
    finished: dict[str, bool] = field(default_factory=dict)  # run_id -> True
    active: dict[str, Active] = field(default_factory=dict)  # run_id -> Active
    unknown: dict[str, Unknown] = field(default_factory=dict)  # entry name -> Unknown
    budgets: dict[str, float] = field(default_factory=dict)  # run_id -> budget
    last_vast_launch: float | None = None
    halted: bool = False
    deadline_hit: bool = False
    _severity: set[int] = field(default_factory=set)

    # -- log
    @property
    def log_path(self) -> Path:
        return self.run_dir / "programme.jsonl"

    def scrub(self, text: str) -> str:
        for s in self.secrets:
            if len(s) >= 4:
                text = text.replace(s, "***")
        return text

    def log(self, action: str, **fields: Any) -> None:
        rec = {"at": datetime.fromtimestamp(self.clock.now(), UTC).isoformat(timespec="seconds"),
               "action": action, **fields}
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(self.scrub(json.dumps(rec, sort_keys=True)) + "\n")

    def replay(self) -> None:
        """Resume from programme.jsonl: runs already launched are not launched again, and a
        launched run without a ``done`` record is active (committed at budget) until adopted."""
        if not self.log_path.exists():
            return
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("action") == "launch" and rec.get("run_id"):
                self.launched[rec["name"]] = rec
                self.unknown.pop(rec["name"], None)
                self.budgets[rec["run_id"]] = float(rec["budget_usd"])
            elif rec.get("action") == "done" and rec.get("run_id"):
                self.finished[rec["run_id"]] = True
            elif rec.get("action") == "launch_unknown":
                e = next((x for x in self.entries if x.name == rec["name"]), None)
                if e is not None:
                    self.unknown[e.name] = Unknown(e, self.clock.now(), None,
                                                   str(e.raw["key_seed"]))
            elif rec.get("action") == "launch_released":
                self.unknown.pop(rec.get("name", ""), None)

    # -- ledger
    def manifest_spent(self, run_id: str) -> float | None:
        try:
            m = json.loads((self.run_dir / "runs" / run_id / "manifest.json").read_text())
            v = m["fleet"]["spent_usd"]
            return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def ledger(self, new_budget: float = 0.0) -> dict[str, float]:
        spent = committed = 0.0
        for run_id, budget in self.budgets.items():
            if run_id in self.active or run_id not in self.finished:
                committed += budget
            else:
                s = self.manifest_spent(run_id)
                spent += budget if s is None else s
        committed += sum(u.entry.budget for u in self.unknown.values())
        return {"spent": round(spent, 4), "committed": round(committed, 4),
                "new": new_budget, "total": round(spent + committed + new_budget, 4),
                "cap": self.cap_usd}

    # -- helpers
    def lab(self, *args: str) -> list[str]:
        return ["uv", "run", "--all-extras", "lab", *args]

    def call(self, argv: list[str], timeout: float | None = None) -> Result:
        if timeout is None:
            return self.runner.run(argv, self.env, str(self.run_dir))
        return self.runner.run(argv, self.env, str(self.run_dir), timeout=timeout)

    def run_ids_on_disk(self) -> set[str]:
        d = self.run_dir / "runs"
        return {p.name for p in d.iterdir() if p.is_dir()} if d.is_dir() else set()

    def in_flight(self, provider: str) -> int:
        return sum(a.entry.need().get(provider, 0) for a in self.active.values())

    def ceiling(self, provider: str) -> int | None:
        return {"salad": self.max_salad, "vast": self.max_vast}.get(provider)

    def exceeds_ceiling(self, e: Entry) -> str | None:
        for p, n in e.need().items():
            c = self.ceiling(p)
            if c is not None and n > c:
                return f"{p}: needs {n} machines, ceiling {c} (raise --max-{p})"
        return None

    def fits_ceilings(self, e: Entry) -> bool:
        return all(self.ceiling(p) is None or self.in_flight(p) + n <= (self.ceiling(p) or 0)
                   for p, n in e.need().items())

    # -- actions
    def launch(self, e: Entry) -> None:
        argv = build_command(self.plan, e)
        before = self.ledger(e.budget)  # what the cap check saw, new run included
        seen = self.run_ids_on_disk() | set(self.budgets)
        timeout = LAUNCH_CALL_S
        if self.deadline is not None:  # a launch must not run past the deadline
            timeout = min(timeout, max(60.0, self.deadline - self.clock.now()))
        res = self.call(argv, timeout)
        run_id = None
        try:
            out = json.loads(res.stdout.strip().splitlines()[-1] if res.stdout.strip() else "")
            ids = out.get("job_ids") or []
            run_id = str(ids[0]) if ids else str(out.get("sweep_id") or "") or None
        except (ValueError, AttributeError, IndexError):
            run_id = None
        if "vast" in e.providers:
            self.last_vast_launch = self.clock.now()
        if run_id is None or res.returncode != 0:
            if run_id is not None:
                self.log("launch_nonzero", name=e.name, run_id=run_id,
                         returncode=res.returncode)
            self.unknown[e.name] = Unknown(e, self.clock.now(), seen,
                                           str(e.raw["key_seed"]))
            self.log("launch_unknown", name=e.name, returncode=res.returncode,
                     booked_usd=e.budget, stderr_tail=self.scrub(res.stderr[-300:]),
                     ledger=self.ledger())
            if run_id is not None:
                self.adopt_unknown(self.unknown[e.name], run_id, "named by the launch")
            self.deadline_pass()
            return
        self.budgets[run_id] = e.budget
        self.launched[e.name] = {"run_id": run_id}
        done_file = str(self.run_dir / "programme" / f"{run_id}.done.json")
        (self.run_dir / "programme").mkdir(exist_ok=True)
        a = Active(e, run_id, self.clock.now(), done_file=done_file)
        self.active[run_id] = a
        self.log("launch", name=e.name, block=e.block, run_id=run_id, budget_usd=e.budget,
                 returncode=res.returncode, ledger=before, argv=argv)
        self.start_wait(a)
        self.deadline_pass()  # the launch call may have taken us past it

    def adopt_unknown(self, u: Unknown, run_id: str, how: str) -> None:
        e = u.entry
        self.unknown.pop(e.name, None)
        self.budgets[run_id] = e.budget
        self.launched[e.name] = {"run_id": run_id}
        (self.run_dir / "programme").mkdir(exist_ok=True)
        a = Active(e, run_id, self.clock.now(), done_file=str(
            self.run_dir / "programme" / f"{run_id}.done.json"))
        self.active[run_id] = a
        self.log("launch", name=e.name, block=e.block, run_id=run_id, budget_usd=e.budget,
                 adopted=how)
        self.start_wait(a)

    def key_matches(self, run_id: str, key: str) -> bool:
        try:
            m = json.loads((self.run_dir / "runs" / run_id / "manifest.json").read_text())
            v = m["run"]["resolved_config"]["grid"]["key_seed"]
        except (OSError, ValueError, KeyError, TypeError):
            return False
        return key in [str(x) for x in (v if isinstance(v, list) else [v])]

    def listed_ids(self) -> set[str] | None:
        """Job ids from ``lab list --limit 0``; None when it cannot be read."""
        res = self.call(self.lab("list", "--limit", "0"))
        try:
            d = json.loads(res.stdout)
            jobs = d.get("jobs") if isinstance(d, dict) else d
            return {str(j["job_id"]) for j in jobs}
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    def reconcile_unknowns(self) -> None:
        for u in list(self.unknown.values()):
            ids = self.run_ids_on_disk()
            listed: set[str] | None = None
            cand = self._candidates(u, ids)
            if not cand:
                listed = self.listed_ids()
                if listed is not None:
                    cand = self._candidates(u, ids | listed)
            if len(cand) == 1:
                self.adopt_unknown(u, cand[0], "found after an unreadable launch")
            elif len(cand) > 1:
                self.log("launch_ambiguous", name=u.entry.name, candidates=sorted(cand))
            elif listed is not None and self.clock.now() - u.at >= UNKNOWN_SETTLE_S:
                self.unknown.pop(u.entry.name)
                self._severity.add(5)
                self.log("launch_released", name=u.entry.name,
                         why="no run was created: budget released", ledger=self.ledger())

    def _candidates(self, u: Unknown, ids: set[str]) -> list[str]:
        new = [i for i in sorted(ids) if i not in self.budgets
               and (u.before is None or i not in u.before)]
        keyed = [i for i in new if self.key_matches(i, u.key)]
        if u.before is None:
            return keyed
        return keyed or new

    def start_wait(self, a: Active, timeout_s: float | None = None) -> None:
        t = timeout_s if timeout_s is not None else seconds_of(
            a.entry.raw["timeout"]) + WAIT_SLACK_S
        argv = self.lab("wait", a.run_id, "--done-file", a.done_file, "--timeout",
                        f"{int(t)}s", "--interval", "30")
        a.handle = self.runner.spawn(argv, self.env, str(self.run_dir))
        a.wait_tries += 1
        self.log("wait", run_id=a.run_id, timeout_s=int(t))

    def status(self, run_id: str) -> dict[str, Any] | None:
        res = self.call(self.lab("status", run_id))
        try:
            d = json.loads(res.stdout)
            return d if isinstance(d, dict) else None
        except ValueError:
            return None

    def cancel(self, a: Active, why: str) -> None:
        res = self.call(self.lab("cancel", a.run_id))
        a.cancelled_at = self.clock.now()
        self.log("cancel", run_id=a.run_id, name=a.entry.name, why=why,
                 returncode=res.returncode, stderr_tail=self.scrub(res.stderr[-200:]))

    def finish(self, a: Active, how: str, **extra: Any) -> None:
        self.active.pop(a.run_id, None)
        self.finished[a.run_id] = True
        self.log("done", run_id=a.run_id, name=a.entry.name, how=how, **extra)

    def poll_active(self) -> None:
        for a in list(self.active.values()):
            rc = a.handle.poll() if a.handle is not None else 0
            if rc is None:
                continue
            if rc in (3, 6):
                self.halted = True
                self._severity.add(3)
                self.finish(a, "teardown_unconfirmed", wait_rc=rc)
                self.log("halt", reason=f"{a.run_id}: lab wait exit {rc}: teardown not "
                         "confirmed; verify with `lab reconcile`")
                continue
            if rc == 0:
                self.finish(a, "terminal", wait_rc=rc)
                continue
            st = self.status(a.run_id)  # wait gave up / failed: ask once
            if st is not None and st.get("status") in TERMINAL:
                self.finish(a, "terminal", wait_rc=rc, status=st.get("status"))
            elif a.wait_tries >= 3:
                self.halted = True
                self._severity.add(3)
                self.log("stuck", run_id=a.run_id, wait_rc=rc)
                a.handle = None
                self.active.pop(a.run_id)  # keep it committed (never marked finished)
                self.log("halt", reason=f"{a.run_id} did not finish and cannot be waited on")
            else:
                if a.cancelled_at is None:
                    self.cancel(a, f"lab wait gave up (exit {rc}) with the run not terminal")
                self.start_wait(a, 600.0)

    def check_no_rent(self) -> None:
        for a in self.active.values():
            if a.rented or a.cancelled_at is not None:
                continue
            age = self.clock.now() - a.launched_at
            if age < NO_RENT_S:
                continue
            st = self.status(a.run_id)
            fleet = (st or {}).get("fleet") or {}
            if int(fleet.get("machines_total") or 0) > 0:
                a.rented = True
                continue
            if age >= NO_RENT_S and st is not None:
                self.cancel(a, "rented nothing after 10 min")

    def deadline_pass(self) -> None:
        if self.deadline is None or self.clock.now() < self.deadline or self.deadline_hit:
            return
        self.deadline_hit = True
        self._severity.add(4)
        self.log("deadline", cancelling=sorted(self.active))
        for a in self.active.values():
            if a.cancelled_at is None:
                self.cancel(a, "deadline")

    def run(self) -> int:
        self.replay()
        pending = deque(e for e in self.entries
                        if e.name not in self.launched and e.name not in self.unknown)
        for run_id in self.budgets:  # adopt what an earlier invocation left running
            if run_id not in self.finished:
                name = next(n for n, r in self.launched.items() if r["run_id"] == run_id)
                e = next((x for x in self.entries if x.name == name), None)
                if e is None:
                    continue
                st = self.status(run_id)
                if st is not None and st.get("status") in TERMINAL:
                    self.finished[run_id] = True
                    self.log("done", run_id=run_id, name=name, how="terminal_on_resume")
                    continue
                a = Active(e, run_id, self.clock.now(), done_file=str(
                    self.run_dir / "programme" / f"{run_id}.done.json"))
                self.active[run_id] = a
                self.start_wait(a)
                self.log("adopt", run_id=run_id, name=name)
        while pending or self.active or self.unknown:
            self.poll_active()
            self.reconcile_unknowns()
            if self.unknown and all(self.clock.now() - u.at >= UNKNOWN_GIVEUP_S
                                    for u in self.unknown.values()) and not self.active:
                self._severity.add(3)
                self.log("unknown_unresolved", names=sorted(self.unknown),
                         why="a launch's outcome could not be read: run `lab reconcile`")
                break
            self.deadline_pass()
            self.check_no_rent()
            if self.deadline_hit or self.halted:
                if pending:
                    self.log("skipped", names=[e.name for e in pending],
                             why="deadline" if self.deadline_hit else "halted")
                    pending.clear()
            wake = self.poll_s
            if pending:
                wake = self.try_launch(pending, wake)
            if not (pending or self.active or self.unknown):
                break
            if self.deadline_hit and self.active and any(
                    self.clock.now() - (a.cancelled_at or 0) > CANCEL_GRACE_S
                    for a in self.active.values()):
                self.log("unconfirmed_after_cancel", run_ids=sorted(self.active))
                self._severity.add(3)
                break
            self.clock.sleep(max(1.0, wake))
        return self.final_code()

    def try_launch(self, pending: deque[Entry], wake: float) -> float:
        e = pending[0]
        too_big = self.exceeds_ceiling(e)
        if too_big:
            pending.popleft()
            self._severity.add(5)
            self.log("refused", name=e.name, why=f"can never fit a ceiling: {too_big}")
            return 0.0
        if not self.fits_ceilings(e):
            return wake
        if "vast" in e.providers and self.last_vast_launch is not None:
            wait = self.last_vast_launch + VAST_STAGGER_S - self.clock.now()
            if wait > 0:
                return min(wake, wait)
        led = self.ledger(e.budget)
        if led["total"] > self.cap_usd + 1e-9:
            if self.active:
                return wake  # a finishing run converts its budget into (smaller) spend
            pending.popleft()
            self._severity.add(5)
            self.log("refused", name=e.name, why="over cap", ledger=led)
            return 0.0
        pending.popleft()
        self.launch(e)
        return 0.0 if not self.halted else wake

    def final_code(self) -> int:
        for c in (3, 5, 4):
            if c in self._severity:
                return c
        return 0


# ---- dry run -----------------------------------------------------------------------------


def dry_run(plan: dict[str, Any], entries: list[Entry], args: argparse.Namespace,
            prog: Programme, out: Any, env_names: int = 0) -> int:
    """Print the commands and the ledger arithmetic; start nothing, write nothing."""
    prog.replay()
    base = prog.ledger()
    cum = base["spent"] + base["committed"]
    rows = []
    bad = 0
    print(f"# dry run: cap ${args.cap_usd:g}, io_workers={plan.get('io_workers', 8)}, "
          f"env-file names loaded: {env_names}", file=out)
    for e in entries:
        argv = build_command(plan, e)
        print(f"\n[{e.name}] (block {e.block})\n  " + shlex.join(argv), file=out)
        cum += e.budget
        issues = []
        if cum > args.cap_usd + 1e-9:
            issues.append("OVER CAP")
        short = tasks_short(plan, e)
        if short:
            issues.append(f"TASKS SHORT: {short}")
        c = prog.exceeds_ceiling(e)
        if c:
            issues.append(f"CEILING {c}")
        bad += bool(issues)
        rows.append((e, cum, issues))
    print("\n# ledger (worst case: every earlier run in this selection at its full budget)",
          file=out)
    print("| block | run | providers | machines | tasks | budget $ | cumulative $ | note |",
          file=out)
    print("|---|---|---|---|---|---|---|---|", file=out)
    for e, c, issues in rows:
        need = "+".join(f"{p}:{n}" for p, n in e.need().items())
        print(f"| {e.block} | {e.name} | {','.join(e.providers)} | {need} | "
              f"{task_count(plan, e)} | {e.budget:g} | {c:g} | {'; '.join(issues) or 'ok'} |", file=out)
    for blk in sorted({e.block for e in entries}, key=int):
        es = [e for e in entries if e.block == blk]
        print(f"# block {blk}: {len(es)} runs, ${sum(x.budget for x in es):g}", file=out)
    print(f"# TOTAL worst case ${cum:g} of cap ${args.cap_usd:g}"
          f" ({'OK' if cum <= args.cap_usd + 1e-9 else 'OVER'})", file=out)
    return 5 if bad else 0


def main(argv: list[str] | None = None, runner: Runner | None = None,
         clock: Clock | None = None, out: Any = None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("plan", type=Path)
    ap.add_argument("--block", required=True, help="a block number or 'all'")
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--cap-usd", type=float, default=500.0)
    ap.add_argument("--deadline", help="ISO time (naive = UTC): nothing launches after it and "
                    "running runs are cancelled")
    ap.add_argument("--max-salad", type=int, default=45)
    ap.add_argument("--max-vast", type=int, default=120)
    ap.add_argument("--k-override", help="K for entries marked k_from_override, e.g. 2^24")
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--poll-s", type=float, default=POLL_S)
    a = ap.parse_args(argv)
    try:
        k = parse_k(a.k_override) if a.k_override else None
        plan, entries = load_plan(a.plan, a.block, k)
        for e in entries:
            required_tasks(plan, e)  # names an accelerator with no known rate
            if tasks_short(plan, e) and not a.dry_run:
                raise PlanError(f"{e.name}: {tasks_short(plan, e)}")
        deadline = None
        if a.deadline:
            d = datetime.fromisoformat(a.deadline)
            deadline = (d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp()
        file_env = load_env_file(a.env_file) if a.env_file else {}
        if not a.dry_run and not a.run_dir.is_dir():
            raise PlanError(f"--run-dir {a.run_dir} is not a directory")
    except (PlanError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    env = {**os.environ, **file_env, "LAB_FLEET_IO_WORKERS": str(plan.get("io_workers", 8))}
    prog = Programme(plan, entries, a.run_dir, runner or SubprocessRunner(), clock or Clock(),
                     env, a.cap_usd, deadline, a.max_salad, a.max_vast, a.poll_s,
                     secrets=[v for v in file_env.values() if len(v) >= 4])
    if a.dry_run:
        return dry_run(plan, entries, a, prog, out, len(file_env))
    prog.log("start", block=a.block, cap_usd=a.cap_usd, runs=[e.name for e in entries],
             env_names=sorted(file_env))
    code = prog.run()
    prog.log("end", exit_code=code, ledger=prog.ledger())
    return code


if __name__ == "__main__":
    sys.exit(main())
