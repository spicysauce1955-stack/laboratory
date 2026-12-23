#!/usr/bin/env python3
"""Launch the powchain D=64 measurement programme's fleet runs inside a money cap and a deadline.

    python scripts/powchain_programme.py PLAN.json (--block N|all | --only NAME) --run-dir DIR
        --deadline ISO [--dry-run] [--cap-usd 500] [--max-salad 45] [--max-vast 120]
        [--k-override 2^24] [--env-file PATH]

Each plan entry becomes one ``lab sweep --embarrassingly-parallel`` fixed-fleet run, launched from
``--run-dir`` (a checkout) as ``uv run --all-extras lab sweep ...``. Every lab call goes through
an injected ``Runner`` (tests never start a subprocess). ``--only NAME`` runs that one entry
through the same launch, wait and status path and books it in the same ledger (a smoke run that
counts against the same cap); a name the plan does not have is refused.

The money rule, checked before EVERY launch (the ledger):

    spent      the accounted ``fleet.spent_usd`` of the programme's finished runs' manifests
               (an unreadable manifest counts at the run's full budget)
    committed  the FULL ``budget_usd`` of every run still active, and of every launch whose
               outcome is not known yet
    launch only if  spent + committed + the new run's budget <= cap

An entry is launched at most once (I4): a ``launch_intent`` record is written before every launch
call (a resume treats an intent with no outcome as an unknown launch); before each launch and on
every poll a run on disk, created since the programme started, whose manifest carries a selected
entry's ``key_seed`` is booked and watched instead of launching again (a second run of an entry
already launched is booked and cancelled); and an exclusive ``flock`` on
``<run-dir>/programme.lock`` for the process's life refuses a second orchestrator on the same
directory.

Runs are launched strictly in plan order. Provider ceilings (``--max-salad``/``--max-vast``,
machines in flight, unknown launches included) queue a run; Vast-using launches are 60 s apart.

The deadline (``--deadline``, required unless ``--dry-run``) is held lab-side: a fleet's
``--timeout`` is per task, so each launch's ``measure_max_s`` is clamped to end the run
``END_MARGIN_S`` (teardown confirm + billing tail) before the deadline, counting
``BOOT_ALLOWANCE_S`` before its first counted line; an entry whose clamped value falls under its
floor (``measure_min_s``, default ``MIN_MEASURE_S``) is skipped. At the deadline nothing more
launches and every active run is cancelled, including one adopted after that. The per-task
``timeout`` of each entry is about 2x a task's expected length at the plan's rates (checked).

Data health (I5): a run that has rented no machine 10 min after its launch is cancelled, and so is
one whose referee summary still shows 0 counted lines ``NO_LINES_S`` after it was first seen
renting, re-read once, its first rent at least ``HEALTH_MIN_RENT_AGE_S`` old, and no machine live
(or the first rent ``HEALTH_MAX_WAIT_S`` old). A status that cannot be read (an error answer, a
non-zero exit, no ``job_id``/``state``/``fleet``) is never a verdict: it is read again. An entry with ``requires_lines_from_block`` launches only once a run of that block
recorded counted lines. ``--k-override`` is at most 2^26, and an entry expecting
``MAX_MATCHES_PER_TASK`` or more matches per task (work x K / 2^D) is refused. Before a block
that uses Salad starts, the fleet watcher's heartbeat is read through ``lab doctor --cloud fleet
--providers salad --json``; one that does not cover Salad (stale) refuses the block.

Runs are watched with ``lab wait --done-file`` (one process each), never a status loop. Every
action is appended to ``<run-dir>/programme.jsonl``.

``--env-file`` is a file of ``export NAME=value`` lines (key-file paths, org/project names, PATH)
loaded into the launches' environment. Its values are never printed or logged.

Exit codes: 0 all runs finished; 2 bad plan/args, or the run dir is locked by another
orchestrator; 3 a teardown could not be confirmed (or a launch's outcome could not be read): a
machine may still bill, run ``lab reconcile``; 4 the deadline cancelled or skipped something; 5 a
run was refused (cap, ceiling, stale watcher, block gate), its launch created nothing, it rented
nothing, it produced no counted lines, or a second run of an entry turned up.
"""

from __future__ import annotations

import argparse
import fcntl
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
from typing import IO, Any, Protocol

PROVIDERS = ("salad", "vast", "runpod")
TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "preempted"}
VAST_STAGGER_S = 60.0
NO_RENT_S = 600.0
#: A run whose referee summary still shows 0 counted lines this long after it was first seen
#: renting is checked for a cancel: a crash loop, an OOM, or every line judged invalid.
NO_LINES_S = 1200.0
#: No "0 counted lines" cancel while the run's first machine was rented less than this long ago
#: (its fleet_state.json's earliest ``rented_at``; else the first read that saw a machine).
HEALTH_MIN_RENT_AGE_S = 1800.0
#: Live machines (``fleet.machines_live`` > 0) defer that cancel, at most until the first rent is
#: this old: a dud first wave is replaced after the loop's 1,200 s boot allowance and the
#: replacement then boots, but a crash loop keeps its machines live too.
HEALTH_MAX_WAIT_S = 3600.0
#: A deferred health verdict is read again this much later (never a status loop).
HEALTH_RECHECK_S = 300.0
WAIT_SLACK_S = 45 * 60.0
POLL_S = 30.0
LAUNCH_CALL_S = 1800.0
UNKNOWN_SETTLE_S = 120.0
UNKNOWN_GIVEUP_S = 3600.0
HEADROOM = 1.25
CANCEL_GRACE_S = 900.0
#: Launch to the run's first counted line (rent, boot, uv sync, table build, the first 30 s
#: epoch). ``measure_max_s`` counts from that line, so a clamp leaves this much before it.
BOOT_ALLOWANCE_S = 900.0
#: The referee's stop to a confirmed teardown: the loop's next tick, then its stop and up to 5
#: confirm rounds 30 s apart.
TEARDOWN_CONFIRM_S = 300.0
#: Billing after the delete: Salad's assumed tail (900 s + 960 s), the longer of the two (Vast's
#: is 600 s).
BILLING_TAIL_S = 1860.0
#: A clamped run is torn down, and its billing tail over, this long before ``--deadline``.
END_MARGIN_S = TEARDOWN_CONFIRM_S + BILLING_TAIL_S
#: The default floor of a clamped ``measure_max_s`` (an entry may set ``measure_min_s``).
MIN_MEASURE_S = 600.0
#: The largest ``--k-override``: 2^26 is the largest table measured to fit a Salad box.
MAX_K = 1 << 26
#: Expected matches per task (work x K / 2^D, K at its largest) refused at load: verify.py's
#: MAX_MATCHES (8,192) refuses a result listing more, so a task over it can never verify.
MAX_MATCHES_PER_TASK = 6000
#: A per-task ``timeout`` must be at least this many tasks' expected length ...
TIMEOUT_TASKS = 2.0
#: ... and at most that plus this much (a hung task bills for its whole timeout).
TIMEOUT_SLACK_MAX_S = 1800.0
#: A run id (UTC ``YYYYMMDD-HHMMSS-xxxxxx``) this much older than the programme's first record
#: is not the programme's: never booked by its key_seed alone.
ID_SLACK_S = 120.0
WATCHER_CHECK = "fleet_watcher"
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


def parse_json_out(text: str) -> dict[str, Any] | None:
    """A lab command's JSON object from its stdout: the whole text (the CLI prints one
    pretty-printed document), else the last top-level JSON object in it; None if there is none."""
    s = text.strip()
    if not s:
        return None
    try:
        whole = json.loads(s)
    except ValueError:
        pass
    else:
        return whole if isinstance(whole, dict) else None
    dec, last, i = json.JSONDecoder(), None, 0
    while (i := s.find("{", i)) != -1:
        try:
            obj, end = dec.raw_decode(s, i)
        except ValueError:
            i += 1
            continue
        if isinstance(obj, dict):
            last = obj
        i = end
    return last


# ---- plan --------------------------------------------------------------------------------


def parse_k(text: str) -> int:
    m = re.fullmatch(r"\s*2\^(\d+)\s*", text)
    k = 1 << int(m.group(1)) if m else int(text)
    if k < 1:
        raise PlanError(f"--k-override {text!r} must be positive")
    if k > MAX_K:
        raise PlanError(f"--k-override {text!r} is over 2^26: a larger table was never measured "
                        "to fit a Salad box (4 GB)")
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
        gate = r.get("requires_lines_from_block")
        if gate is not None and str(gate) not in blocks:
            raise PlanError(f"{e.name}: requires_lines_from_block names no block ({gate!r})")
        if r.get("k_from_override") and k_override is not None:
            n = int(r["groups"])
            if k_override % n:
                raise PlanError(f"{e.name}: --k-override {k_override} not divisible by "
                                f"groups {n}")
            m = k_override // n
            r["group_size"] = f"{m}-{m}"
    return plan, entries


# ---- tasks -------------------------------------------------------------------------------


def task_seconds(plan: dict[str, Any], e: Entry) -> float:
    """One task's expected length: work / the plan's rate for the entry's accelerator."""
    rates = plan.get("rates_log2") or {}
    acc = e.raw["accelerator"]
    if acc not in rates:
        raise PlanError(f"{e.name}: no slowest rate for accelerator {acc!r} in the plan")
    return float(e.raw["work"]) / 2 ** float(rates[acc])


def per_machine_tasks(plan: dict[str, Any], e: Entry) -> int:
    """Tasks one machine can work through before the run's max_s: ceil(max_s / (work /
    slowest rate of the entry's accelerator))."""
    return max(1, math.ceil(float(e.raw["measure_max_s"]) / task_seconds(plan, e)))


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


def k_max(e: Entry) -> int:
    """The entry's largest K: groups x the top of its ``group_size`` range."""
    lo, _, hi = str(e.raw["group_size"]).partition("-")
    return int(e.raw["groups"]) * int(hi or lo)


def matches_per_task(e: Entry) -> float:
    """Expected matches of one task: work x K / 2^D, K at its largest."""
    return int(e.raw["work"]) * k_max(e) / 2 ** int(e.raw["difficulty"])


def measure_floor(e: Entry) -> float:
    """The shortest ``measure_max_s`` a deadline clamp may leave: ``measure_min_s`` (default
    ``MIN_MEASURE_S``), never above the plan's own value."""
    return min(float(e.raw["measure_max_s"]), float(e.raw.get("measure_min_s", MIN_MEASURE_S)))


def matches_issue(e: Entry) -> str | None:
    m = matches_per_task(e)
    if m >= MAX_MATCHES_PER_TASK:
        return (f"expects {m:,.0f} matches per task (work x K / 2^D), at or over "
                f"{MAX_MATCHES_PER_TASK:,}: verify refuses a result listing more than 8,192; "
                "use more, shorter tasks (less work)")
    return None


def timeout_issue(plan: dict[str, Any], e: Entry) -> str | None:
    """The per-task ``timeout`` must be 2x to 2x + 30 min of a task's expected length."""
    t, task = seconds_of(str(e.raw["timeout"])), task_seconds(plan, e)
    if t < TIMEOUT_TASKS * task:
        return (f"per-task timeout {e.raw['timeout']} is under 2x a task's {task:.0f} s: "
                "healthy tasks would be killed")
    if t > TIMEOUT_TASKS * task + TIMEOUT_SLACK_MAX_S:
        return (f"per-task timeout {e.raw['timeout']} is over 2x a task's {task:.0f} s + 30 min: "
                "a hung task bills that long")
    return None


# ---- command -----------------------------------------------------------------------------


def seconds_of(text: str) -> float:
    from lab._util import parse_duration
    s = parse_duration(text)
    if s is None:
        raise PlanError(f"bad duration {text!r}")
    return s


def build_command(plan: dict[str, Any], e: Entry, measure_max_s: int | None = None) -> list[str]:
    """``lab sweep`` for one entry: the d5-launch template with fixed fleets (``--machines N
    --accelerators MODEL:1``) and the measure-mode grid keys. ``measure_max_s`` replaces the
    plan's (a deadline clamp)."""
    L = plan["launch"]
    r = e.raw
    max_s = r["measure_max_s"] if measure_max_s is None else measure_max_s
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
        ("measure_max_s", max_s), ("measure_max_tries", L["measure_max_tries"])]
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


def lock_run_dir(run_dir: Path) -> IO[str]:
    """An exclusive ``flock`` on ``<run-dir>/programme.lock``, held while the returned file is
    open; a second orchestrator on the same directory is refused."""
    f = open(run_dir / "programme.lock", "a", encoding="utf-8")  # noqa: SIM115 - held for life
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise PlanError(f"{run_dir / 'programme.lock'} is held: another orchestrator is running "
                        "on this --run-dir") from None
    return f


def id_time(run_id: str) -> float | None:
    """The UTC creation second a lab id (``YYYYMMDD-HHMMSS-xxxxxx``) carries."""
    try:
        return datetime.strptime(run_id[:15], "%Y%m%d-%H%M%S").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


# ---- the programme -----------------------------------------------------------------------


@dataclass
class Active:
    entry: Entry
    run_id: str
    launched_at: float
    measure_max_s: float
    handle: Handle | None = None
    wait_tries: int = 0
    cancelled_at: float | None = None
    rented_at: float | None = None  # when a status read first showed a machine
    lines: int | None = None  # counted lines, once a status read showed some
    next_check_at: float | None = None  # a deferred health verdict's next read
    done_file: str = ""


@dataclass
class Unknown:
    """A launch whose outcome is unreadable: booked at its full budget (and its machines in
    flight) until a run carrying its key_seed turns up on disk, or ``lab list`` reads and none
    has after ``UNKNOWN_SETTLE_S``."""
    entry: Entry
    at: float
    key: str
    measure_max_s: float | None = None  # what the launch asked for (a clamp), if known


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
    run_names: dict[str, str] = field(default_factory=dict)  # run_id -> entry name
    run_max_s: dict[str, float] = field(default_factory=dict)  # run_id -> measure_max_s launched
    lines: dict[str, int] = field(default_factory=dict)  # run_id -> counted lines recorded
    pending: deque[Entry] = field(default_factory=deque)
    not_ours: set[str] = field(default_factory=set)  # run ids on disk that carry no plan key
    unread: set[str] = field(default_factory=set)  # run ids of ours whose manifest is unreadable
    watcher_checked: set[str] = field(default_factory=set)  # blocks
    last_vast_launch: float | None = None
    halted: bool = False
    deadline_hit: bool = False
    epoch_at: float = 0.0  # the programme's first record: older run ids are not its
    _severity: set[int] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.epoch_at = self.clock.now()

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

    def entry(self, name: str | None) -> Entry | None:
        return next((x for x in self.entries if x.name == name), None)

    def replay(self) -> None:
        """Resume from programme.jsonl: runs already launched are not launched again, a launched
        run without a ``done`` record is active (committed at budget) until adopted, and a
        ``launch_intent`` with no outcome is an unknown launch."""
        if not self.log_path.exists():
            return
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            try:
                at = datetime.fromisoformat(str(rec.get("at"))).timestamp()
                self.epoch_at = min(self.epoch_at, at)
            except ValueError:
                pass
            act, name, rid = rec.get("action"), rec.get("name"), rec.get("run_id")
            if act == "launch" and rid:
                self.launched[name] = rec
                self.unknown.pop(name, None)
                self.budgets[rid] = float(rec["budget_usd"])
                self.run_names[rid] = str(name)
                if rec.get("measure_max_s") is not None:
                    self.run_max_s[rid] = float(rec["measure_max_s"])
            elif act == "done" and rid:
                self.finished[rid] = True
                if isinstance(rec.get("lines"), int):
                    self.lines[rid] = rec["lines"]
            elif act == "health" and rid and isinstance(rec.get("lines"), int):
                self.lines[rid] = rec["lines"]
            elif act in ("launch_intent", "launch_unknown") and name not in self.launched:
                e = self.entry(name)
                if e is not None:
                    prev = self.unknown.get(e.name)
                    mx = rec.get("measure_max_s", prev.measure_max_s if prev else None)
                    self.unknown[e.name] = Unknown(e, self.clock.now(), str(e.raw["key_seed"]),
                                                   None if mx is None else float(mx))
            elif act == "launch_released":
                self.unknown.pop(name or "", None)

    # -- manifests
    def manifest(self, run_id: str) -> dict[str, Any] | None:
        try:
            m = json.loads((self.run_dir / "runs" / run_id / "manifest.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return m if isinstance(m, dict) else None

    def manifest_spent(self, run_id: str) -> float | None:
        try:
            v = (self.manifest(run_id) or {})["fleet"]["spent_usd"]
        except (KeyError, TypeError):
            return None
        return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None

    def manifest_keys(self, run_id: str) -> list[str] | None:
        """The key_seed values a run's manifest grid carries ([] for none); None while the
        manifest cannot be read."""
        m = self.manifest(run_id)
        if m is None:
            return None
        try:
            v = m["run"]["resolved_config"]["grid"]["key_seed"]
        except (KeyError, TypeError):
            return []
        return [str(x) for x in (v if isinstance(v, list) else [v])]

    def manifest_lines(self, run_id: str) -> int | None:
        """Counted lines in a run's referee summary (``fleet.live.summary.lines``)."""
        try:
            v = (self.manifest(run_id) or {})["fleet"]["live"]["summary"]["lines"]
        except (KeyError, TypeError):
            return None
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    def ours(self, run_id: str) -> bool:
        """A run created since the programme's first record (ids carry their UTC second)."""
        t = id_time(run_id)
        return t is not None and t >= self.epoch_at - ID_SLACK_S

    # -- ledger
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
        """Machines held per provider: active runs and launches whose outcome is unknown."""
        return (sum(a.entry.need().get(provider, 0) for a in self.active.values())
                + sum(u.entry.need().get(provider, 0) for u in self.unknown.values()))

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

    def clamped_max_s(self, e: Entry) -> int | None:
        """The entry's ``measure_max_s``, cut so the run ends by the deadline minus
        ``END_MARGIN_S`` (``BOOT_ALLOWANCE_S`` before its first counted line); None when that
        leaves less than its floor (``measure_min_s``, default ``MIN_MEASURE_S``)."""
        plan_s = float(e.raw["measure_max_s"])
        if self.deadline is None:
            return int(plan_s)
        room = math.floor(self.deadline - self.clock.now() - BOOT_ALLOWANCE_S - END_MARGIN_S)
        v = min(plan_s, room)
        return int(v) if v >= measure_floor(e) else None

    # -- actions
    def launch(self, e: Entry, measure_max_s: int | None = None) -> None:
        mx = int(e.raw["measure_max_s"]) if measure_max_s is None else measure_max_s
        argv = build_command(self.plan, e, mx)
        before = self.ledger(e.budget)  # what the cap check saw, new run included
        timeout = LAUNCH_CALL_S
        if self.deadline is not None:  # a launch must not run past the deadline
            timeout = min(timeout, max(60.0, self.deadline - self.clock.now()))
        # Written before the call: a restart while it runs treats the entry as an unknown
        # launch (booked at budget, found by its key_seed), never as one to launch again.
        self.log("launch_intent", name=e.name, block=e.block, key_seed=e.raw["key_seed"],
                 budget_usd=e.budget, measure_max_s=mx)
        res = self.call(argv, timeout)
        out = parse_json_out(res.stdout)
        run_id = None
        if out is not None:
            ids = out.get("job_ids")
            if isinstance(ids, list) and ids:
                run_id = str(ids[0])
            elif out.get("sweep_id"):
                run_id = str(out["sweep_id"])
        if "vast" in e.providers:
            self.last_vast_launch = self.clock.now()
        if run_id is None or res.returncode != 0:
            if run_id is not None:
                self.log("launch_nonzero", name=e.name, run_id=run_id,
                         returncode=res.returncode)
            self.unknown[e.name] = Unknown(e, self.clock.now(), str(e.raw["key_seed"]), mx)
            self.log("launch_unknown", name=e.name, returncode=res.returncode,
                     booked_usd=e.budget, stderr_tail=self.scrub(res.stderr[-300:]),
                     ledger=self.ledger())
            if run_id is not None:
                self.adopt_unknown(self.unknown[e.name], run_id, "named by the launch", mx)
            self.deadline_pass()
            return
        self.budgets[run_id] = e.budget
        self.run_names[run_id] = e.name
        self.launched[e.name] = {"run_id": run_id}
        done_file = str(self.run_dir / "programme" / f"{run_id}.done.json")
        (self.run_dir / "programme").mkdir(exist_ok=True)
        a = Active(e, run_id, self.clock.now(), mx, done_file=done_file)
        self.active[run_id] = a
        extra = {"clamped_from": e.raw["measure_max_s"]} if mx != e.raw["measure_max_s"] else {}
        self.log("launch", name=e.name, block=e.block, run_id=run_id, budget_usd=e.budget,
                 returncode=res.returncode, ledger=before, argv=argv, measure_max_s=mx, **extra)
        self.start_wait(a)
        self.deadline_pass()  # the launch call may have taken us past it

    def adopt(self, e: Entry, run_id: str, how: str, measure_max_s: float | None = None,
              *, duplicate: bool = False) -> None:
        """Book ``run_id`` as a run of ``e`` (at its full budget) and watch it. A second run of
        an entry already launched is booked and cancelled."""
        self.budgets[run_id] = e.budget
        self.run_names[run_id] = e.name
        self.launched[e.name] = {"run_id": run_id}
        (self.run_dir / "programme").mkdir(exist_ok=True)
        mx = float(e.raw["measure_max_s"]) if measure_max_s is None else measure_max_s
        a = Active(e, run_id, self.clock.now(), mx, done_file=str(
            self.run_dir / "programme" / f"{run_id}.done.json"))
        self.active[run_id] = a
        self.log("launch", name=e.name, block=e.block, run_id=run_id, budget_usd=e.budget,
                 adopted=how, measure_max_s=mx, **({"duplicate": True} if duplicate else {}))
        self.start_wait(a)
        if duplicate:
            self._severity.add(5)
            self.cancel(a, f"a second run of {e.name}: the entry was already launched")
        self.deadline_pass()  # a run adopted after the deadline is cancelled at once

    def adopt_unknown(self, u: Unknown, run_id: str, how: str,
                      measure_max_s: float | None = None) -> None:
        """Adopt an unknown launch's run, watched with the ``measure_max_s`` its launch asked
        for (a deadline clamp), not the plan's."""
        self.unknown.pop(u.entry.name, None)
        self.adopt(u.entry, run_id, how,
                   u.measure_max_s if measure_max_s is None else measure_max_s)

    def book_strays(self) -> None:
        """Book every run on disk, created since the programme started, whose manifest carries a
        selected entry's key_seed and that no record books (I4): an unknown launch's run, a run
        that turned up after its launch was released, or one a killed invocation started. A
        manifest that cannot be read yet is looked at again next poll."""
        fresh = self.run_ids_on_disk() - set(self.budgets) - self.not_ours
        self.unread = set()
        if not fresh:
            return
        by_key = {str(e.raw["key_seed"]): e for e in self.entries}
        for rid in sorted(fresh):
            if not self.ours(rid):
                self.not_ours.add(rid)
                continue
            keys = self.manifest_keys(rid)
            if keys is None:
                self.unread.add(rid)
                continue
            e = next((by_key[k] for k in keys if k in by_key), None)
            if e is None:
                self.not_ours.add(rid)
            elif e.name in self.unknown:
                self.adopt_unknown(self.unknown[e.name], rid, "found on disk")
            elif e.name in self.launched:
                self.adopt(e, rid, "found on disk", duplicate=True)
            else:
                if e in self.pending:
                    self.pending.remove(e)
                self.adopt(e, rid, "found on disk before its launch")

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
        """Adopt each unknown launch's run once its manifest is readable and carries the
        entry's key_seed (M7: never a run on its newness alone); release the budget when
        ``lab list`` reads, no run of ours is still unreadable, and the settle time is over."""
        self.book_strays()
        for u in list(self.unknown.values()):
            if self.unread or self.clock.now() - u.at < UNKNOWN_SETTLE_S:
                continue
            listed = self.listed_ids()
            if listed is None:
                continue
            self.unknown.pop(u.entry.name)
            self._severity.add(5)
            self.log("launch_released", name=u.entry.name,
                     why="no run was created: budget released", ledger=self.ledger())

    def start_wait(self, a: Active, timeout_s: float | None = None) -> None:
        t = timeout_s if timeout_s is not None else (
            a.measure_max_s + BOOT_ALLOWANCE_S + WAIT_SLACK_S)
        argv = self.lab("wait", a.run_id, "--done-file", a.done_file, "--timeout",
                        f"{int(t)}s", "--interval", "30")
        a.handle = self.runner.spawn(argv, self.env, str(self.run_dir))
        a.wait_tries += 1
        self.log("wait", run_id=a.run_id, timeout_s=int(t))

    def read_status(self, run_id: str) -> tuple[dict[str, Any] | None, str]:
        """``lab status``'s document for ``run_id`` and "" -- or None and why it is unreadable:
        a non-zero exit (an ``{"error": ...}`` answer), no JSON, or an object that is not this
        run's status (no ``job_id``/``state``: e.g. the last-object fallback picking a nested
        object out of a truncated document)."""
        res = self.call(self.lab("status", run_id))
        if res.returncode != 0:
            return None, f"lab status exit {res.returncode}"
        d = parse_json_out(res.stdout)
        if d is None:
            return None, "no JSON object in lab status output"
        if d.get("job_id") != run_id or not isinstance(d.get("state"), str):
            return None, "not this run's status document (no job_id/state)"
        return d, ""

    def status(self, run_id: str) -> dict[str, Any] | None:
        return self.read_status(run_id)[0]

    def first_rent_at(self, a: Active) -> float:
        """When the run rented its first machine: the earliest ``rented_at`` in its
        ``fleet_state.json``, else the first status read that saw a machine."""
        try:
            st = json.loads((self.run_dir / "runs" / a.run_id / "fleet_state.json").read_text(
                encoding="utf-8"))
            times = [datetime.fromisoformat(str(m["rented_at"])).timestamp()
                     for m in st["machines"].values()]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            times = []
        observed = a.rented_at if a.rented_at is not None else self.clock.now()
        return min([*times, observed])

    def cancel(self, a: Active, why: str) -> None:
        res = self.call(self.lab("cancel", a.run_id))
        a.cancelled_at = self.clock.now()
        self.log("cancel", run_id=a.run_id, name=a.entry.name, why=why,
                 returncode=res.returncode, stderr_tail=self.scrub(res.stderr[-200:]))

    def finish(self, a: Active, how: str, **extra: Any) -> None:
        self.active.pop(a.run_id, None)
        self.finished[a.run_id] = True
        lines = self.manifest_lines(a.run_id)
        if lines is not None:
            self.lines[a.run_id] = lines
        self.log("done", run_id=a.run_id, name=a.entry.name, how=how, lines=lines, **extra)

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
            if st is not None and st.get("state") in TERMINAL:
                self.finish(a, "terminal", wait_rc=rc, status=st.get("state"))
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

    def check_health(self) -> None:
        """At most a few status reads per run. 10 min after its launch it must have rented a
        machine; ``NO_LINES_S`` after that read saw one, its referee summary must show a counted
        line. A "0 counted lines" verdict is re-read once, and waits (read again
        ``HEALTH_RECHECK_S`` later) while the first rent is under ``HEALTH_MIN_RENT_AGE_S`` old,
        or machines are live and it is under ``HEALTH_MAX_WAIT_S``. A cancel raises the exit
        severity (5). An unreadable answer is logged and read again next poll, never a verdict;
        a terminal run is left to its ``lab wait``."""
        for a in list(self.active.values()):
            if a.cancelled_at is not None or a.lines:
                continue
            now = self.clock.now()
            if a.rented_at is None:
                if now - a.launched_at < NO_RENT_S:
                    continue
            elif now < (a.next_check_at or a.rented_at + NO_LINES_S):
                continue
            fleet = self.health_read(a)
            if fleet is None:
                continue
            if self.saw_lines(a, fleet):
                continue
            if a.rented_at is None:
                if int(fleet.get("machines_total") or 0) > 0:
                    a.rented_at = now
                else:
                    self._severity.add(5)
                    self.cancel(a, "rented nothing after 10 min")
                continue
            fleet = self.health_read(a)  # re-read once before a "0 counted lines" cancel
            if fleet is None or self.saw_lines(a, fleet):
                continue
            age = now - self.first_rent_at(a)
            live = int(fleet.get("machines_live") or 0)
            if age < HEALTH_MIN_RENT_AGE_S or (live > 0 and age < HEALTH_MAX_WAIT_S):
                a.next_check_at = now + HEALTH_RECHECK_S
                self.log("health_wait", run_id=a.run_id, name=a.entry.name, lines=0,
                         machines_live=live, first_rent_age_s=int(age))
                continue
            self._severity.add(5)
            self.cancel(a, f"0 counted lines {age / 60:.0f} min after its first rent, with "
                        f"{live} machine(s) live (crash loop, OOM, or every line invalid)")

    def health_read(self, a: Active) -> dict[str, Any] | None:
        """The run's ``fleet`` block from a readable, non-terminal status; None otherwise (an
        unreadable one is logged)."""
        st, why = self.read_status(a.run_id)
        if st is not None and st.get("state") in TERMINAL:
            return None  # its lab wait finishes it
        if st is not None and not isinstance(st.get("fleet"), dict):
            st, why = None, "no fleet block in lab status"
        if st is None:
            self.log("health_unreadable", run_id=a.run_id, name=a.entry.name, why=why)
            return None
        fleet: dict[str, Any] = st["fleet"]
        return fleet

    def saw_lines(self, a: Active, fleet: dict[str, Any]) -> bool:
        """Record and report counted lines in ``fleet.live.summary.lines``."""
        live = fleet.get("live") if isinstance(fleet.get("live"), dict) else {}
        summary = live.get("summary") if isinstance(live.get("summary"), dict) else {}
        lines = summary.get("lines")
        if not isinstance(lines, int) or isinstance(lines, bool) or lines <= 0:
            return False
        a.lines = self.lines[a.run_id] = lines
        a.rented_at = a.rented_at or self.clock.now()
        self.log("health", run_id=a.run_id, name=a.entry.name, lines=lines)
        return True

    def deadline_pass(self) -> None:
        """At or past the deadline: cancel every active run not cancelled yet, every time this
        is called, so a run adopted after the first pass is cancelled too."""
        if self.deadline is None or self.clock.now() < self.deadline:
            return
        if not self.deadline_hit:
            self.deadline_hit = True
            self._severity.add(4)
            self.log("deadline", cancelling=sorted(self.active))
        for a in list(self.active.values()):
            if a.cancelled_at is None:
                self.cancel(a, "deadline")

    def gate(self, e: Entry) -> bool | None:
        """``requires_lines_from_block``: True once a run of that block recorded counted lines;
        None while that block still has runs to launch or finish; False when it has none."""
        b = e.raw.get("requires_lines_from_block")
        if b is None:
            return True
        names = {str(r.get("name")) for r in (self.plan.get("blocks") or {}).get(str(b), [])}
        rids = [rid for rid, n in self.run_names.items() if n in names]
        if any(self.lines.get(rid, 0) > 0 for rid in rids):
            return True
        busy = (any(rid in self.active for rid in rids) or any(n in names for n in self.unknown)
                or any(x.name in names for x in self.pending))
        return None if busy else False

    def watcher_ok(self, e: Entry) -> bool:
        """Before the first launch of a block that uses Salad: the fleet watcher's heartbeat,
        read by the lab's own check (``lab doctor --cloud fleet --providers salad --json``). A
        failing check (stale, missing, another bucket/org) refuses the block's pending entries;
        a check that cannot answer is logged and does not block (the launch's own preflight
        reads it again)."""
        if e.block in self.watcher_checked:
            return True
        self.watcher_checked.add(e.block)
        if not any("salad" in x.providers for x in self.entries if x.block == e.block):
            return True
        res = self.call(self.lab("doctor", "--cloud", "fleet", "--providers", "salad", "--json",
                                 "--no-cache"))
        d = parse_json_out(res.stdout) or {}
        checks = d.get("checks") if isinstance(d.get("checks"), list) else []
        chk = next((c for c in checks if isinstance(c, dict)
                    and c.get("name") == WATCHER_CHECK), None)
        status = str(chk.get("status")) if chk else "unreadable"
        detail = self.scrub(str(chk.get("detail") if chk else res.stderr[-200:]))[:300]
        if status != "fail":
            self.log("watcher", block=e.block, status=status, detail=detail)
            return True
        names = [x.name for x in self.pending if x.block == e.block]
        self.pending = deque(x for x in self.pending if x.block != e.block)
        self._severity.add(5)
        why = (f"block {e.block} refused: the fleet watcher's heartbeat does not cover Salad "
               f"(fresh = under 300 s): {detail}. Redeploy the watcher "
               "(deploy/fleet-watcher/deploy.sh) and run this block again")
        self.log("refused", names=names, block=e.block, why=why)
        print(f"error: {why}", file=sys.stderr)
        return False

    def run(self) -> int:
        self.replay()
        self.pending = deque(e for e in self.entries
                             if e.name not in self.launched and e.name not in self.unknown)
        for run_id, name in list(self.run_names.items()):  # what an earlier invocation left
            if run_id in self.finished or run_id in self.active:
                continue
            e = self.entry(name)
            if e is None:
                continue
            st = self.status(run_id)
            if st is not None and st.get("state") in TERMINAL:
                self.finished[run_id] = True
                lines = self.manifest_lines(run_id)
                if lines is not None:
                    self.lines[run_id] = lines
                self.log("done", run_id=run_id, name=name, how="terminal_on_resume",
                         lines=lines)
                continue
            a = Active(e, run_id, self.clock.now(), self.run_max_s.get(
                run_id, float(e.raw["measure_max_s"])), done_file=str(
                self.run_dir / "programme" / f"{run_id}.done.json"))
            self.active[run_id] = a
            self.start_wait(a)
            self.log("adopt", run_id=run_id, name=name)
        while self.pending or self.active or self.unknown:
            self.poll_active()
            self.reconcile_unknowns()
            if self.unknown and all(self.clock.now() - u.at >= UNKNOWN_GIVEUP_S
                                    for u in self.unknown.values()) and not self.active:
                self._severity.add(3)
                self.log("unknown_unresolved", names=sorted(self.unknown),
                         why="a launch's outcome could not be read: run `lab reconcile`")
                break
            self.deadline_pass()
            self.check_health()
            if self.deadline_hit or self.halted:
                if self.pending:
                    self.log("skipped", names=[e.name for e in self.pending],
                             why="deadline" if self.deadline_hit else "halted")
                    self.pending.clear()
            wake = self.poll_s
            if self.pending:
                wake = self.try_launch(wake)
            if not (self.pending or self.active or self.unknown):
                break
            if self.deadline_hit and self.active and any(
                    a.cancelled_at is not None
                    and self.clock.now() - a.cancelled_at > CANCEL_GRACE_S
                    for a in self.active.values()):
                self.log("unconfirmed_after_cancel", run_ids=sorted(self.active))
                self._severity.add(3)
                break
            self.clock.sleep(max(1.0, wake))
        return self.final_code()

    def try_launch(self, wake: float) -> float:
        self.book_strays()  # a run of the head entry already on disk is adopted, not relaunched
        if not self.pending:
            return 0.0
        e = self.pending[0]
        too_big = self.exceeds_ceiling(e)
        if too_big:
            self.pending.popleft()
            self._severity.add(5)
            self.log("refused", name=e.name, why=f"can never fit a ceiling: {too_big}")
            return 0.0
        gate = self.gate(e)
        if gate is None:
            return wake  # its block's runs are still going
        if gate is False:
            self.pending.popleft()
            self._severity.add(5)
            self.log("refused", name=e.name, why=f"block {e.raw['requires_lines_from_block']} "
                     "recorded no counted lines")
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
            self.pending.popleft()
            self._severity.add(5)
            self.log("refused", name=e.name, why="over cap", ledger=led)
            return 0.0
        if not self.watcher_ok(e):
            return 0.0
        mx = self.clamped_max_s(e)
        if mx is None:
            self.pending.popleft()
            self._severity.add(4)
            self.log("skipped", names=[e.name], why=(
                "too close to the deadline: its measure_max_s clamped under its floor of "
                f"{measure_floor(e):.0f} s"))
            return 0.0
        self.pending.popleft()
        self.launch(e, mx)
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
    if prog.deadline is not None:
        print(f"# deadline {datetime.fromtimestamp(prog.deadline, UTC).isoformat()}: a run "
              f"launched later than 'full by' gets a shorter measure_max_s (boot allowance "
              f"{BOOT_ALLOWANCE_S:.0f} s, end margin {END_MARGIN_S:.0f} s = teardown "
              f"{TEARDOWN_CONFIRM_S:.0f} s + billing tail {BILLING_TAIL_S:.0f} s)", file=out)
    for e in entries:
        argv = build_command(plan, e)
        print(f"\n[{e.name}] (block {e.block})\n  " + shlex.join(argv), file=out)
        cum += e.budget
        issues = []
        if cum > args.cap_usd + 1e-9:
            issues.append("OVER CAP")
        for tag, why in (("TASKS SHORT", tasks_short(plan, e)), ("MATCHES/TASK", matches_issue(e)),
                         ("TIMEOUT", timeout_issue(plan, e))):
            if why:
                issues.append(f"{tag}: {why}")
        c = prog.exceeds_ceiling(e)
        if c:
            issues.append(f"CEILING {c}")
        bad += bool(issues)
        rows.append((e, cum, issues))
    print("\n# ledger (worst case: every earlier run in this selection at its full budget)",
          file=out)
    print("| block | run | providers | machines | tasks | matches/task | task timeout | "
          "full by (UTC) | budget $ | cumulative $ | note |", file=out)
    print("|---|---|---|---|---|---|---|---|---|---|---|", file=out)
    for e, c, issues in rows:
        need = "+".join(f"{p}:{n}" for p, n in e.need().items())
        full_by = "-"
        if prog.deadline is not None:
            t = prog.deadline - BOOT_ALLOWANCE_S - END_MARGIN_S - float(e.raw["measure_max_s"])
            full_by = datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d %H:%M")
        note = "; ".join(issues) or "ok"
        if e.raw.get("requires_lines_from_block") is not None and not issues:
            note = f"ok (gated on block {e.raw['requires_lines_from_block']}'s counted lines)"
        print(f"| {e.block} | {e.name} | {','.join(e.providers)} | {need} | "
              f"{task_count(plan, e)} | {matches_per_task(e):,.1f} | {e.raw['timeout']} | "
              f"{full_by} | {e.budget:g} | {c:g} | {note} |", file=out)
    for blk in sorted({e.block for e in entries}, key=int):
        es = [e for e in entries if e.block == blk]
        print(f"# block {blk}: {len(es)} runs, ${sum(x.budget for x in es):g}", file=out)
    print(f"# TOTAL worst case ${cum:g} of cap ${args.cap_usd:g}"
          f" ({'OK' if cum <= args.cap_usd + 1e-9 else 'OVER'})", file=out)
    return 5 if bad else 0


def main(argv: list[str] | None = None, runner: Runner | None = None,
         clock: Clock | None = None, out: Any = None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("plan", type=Path)
    ap.add_argument("--block", help="a block number or 'all' (default with --only: all)")
    ap.add_argument("--only", metavar="NAME", help="run only this plan entry (a smoke run), "
                    "booked in the same ledger and cap")
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--cap-usd", type=float, default=500.0)
    ap.add_argument("--deadline", help="ISO time (naive = UTC), required unless --dry-run: "
                    "runs are clamped to end before it, nothing launches after it and running "
                    "runs are cancelled")
    ap.add_argument("--max-salad", type=int, default=45)
    ap.add_argument("--max-vast", type=int, default=120)
    ap.add_argument("--k-override", help="K for entries marked k_from_override, e.g. 2^24 "
                    "(at most 2^26)")
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--poll-s", type=float, default=POLL_S)
    a = ap.parse_args(argv)
    lock: IO[str] | None = None
    try:
        if a.block is None and a.only is None:
            raise PlanError("pass --block N|all or --only NAME")
        if a.deadline is None and not a.dry_run:
            raise PlanError("--deadline is required unless --dry-run")
        k = parse_k(a.k_override) if a.k_override else None
        plan, entries = load_plan(a.plan, a.block or "all", k)
        if a.only is not None:
            entries = [e for e in entries if e.name == a.only]
            if not entries:
                raise PlanError(f"--only {a.only!r}: no such entry in the plan"
                                + (f" (block {a.block})" if a.block else ""))
        for e in entries:
            required_tasks(plan, e)  # names an accelerator with no known rate
            if not a.dry_run:
                for why in (tasks_short(plan, e), matches_issue(e), timeout_issue(plan, e)):
                    if why:
                        raise PlanError(f"{e.name}: {why}")
        deadline = None
        if a.deadline:
            d = datetime.fromisoformat(a.deadline)
            deadline = (d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp()
        file_env = load_env_file(a.env_file) if a.env_file else {}
        if not a.dry_run:
            if not a.run_dir.is_dir():
                raise PlanError(f"--run-dir {a.run_dir} is not a directory")
            lock = lock_run_dir(a.run_dir)
    except (PlanError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        env = {**os.environ, **file_env, "LAB_FLEET_IO_WORKERS": str(plan.get("io_workers", 8))}
        prog = Programme(plan, entries, a.run_dir, runner or SubprocessRunner(),
                         clock or Clock(), env, a.cap_usd, deadline, a.max_salad, a.max_vast,
                         a.poll_s, secrets=[v for v in file_env.values() if len(v) >= 4])
        if a.dry_run:
            return dry_run(plan, entries, a, prog, out, len(file_env))
        prog.log("start", block=a.block, only=a.only, cap_usd=a.cap_usd,
                 runs=[e.name for e in entries], env_names=sorted(file_env))
        code = prog.run()
        prog.log("end", exit_code=code, ledger=prog.ledger())
        return code
    finally:
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    sys.exit(main())
