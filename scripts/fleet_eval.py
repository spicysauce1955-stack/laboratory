#!/usr/bin/env python3
"""Evaluation harness for ``lab sweep --embarrassingly-parallel --optimize`` (Task 10 of the
Vast-fleet plan). NOT part of the ``lab`` package. The method is
``research/18-vast-fleet/eval-protocol.md``; this script is its mechanics.

Three commands:

``pair``  **PAID** (2 x ``--budget`` at most). One pair of runs on the same tasks and budget:

1. Refuse if ``--spent-so-far`` (the ledger's total) + B would exceed ``--money-cap``.
2. Refuse if any rental of an evaluation run survives (``VastFleet.instances_for_run``, read-only,
   re-checked over a settle window because Vast keeps listing a destroyed instance for a while).
3. Run the **optimised** arm (``--optimize``), ``lab wait`` for it, snapshot its files.
4. Size the **baseline** by the fixed rule: the cheapest-per-hour single-GPU model among the
   filtered offers right now, ``N = max(1, floor(B / (dph_cheapest x T_opt_hours)))``, capped at
   20 (and at ``--max-machines``), where ``T_opt`` is the optimised run's wall-clock.
5. Repeat 1-2 (the money check now counts the optimised run's spend), run the baseline (a fixed
   fleet of N x that model), wait, snapshot, and check once more that nothing of ours survives.

It never destroys anything (that is each run's own teardown) and never runs a benchmark locally:
it only runs ``uv run lab sweep|wait`` and reads files. ``pair.json`` in ``--out`` records every
step, so re-running the same command resumes; a run whose id is recorded is never resubmitted.

``report``  Free. Reads only committed snapshots (``<eval>/pair-*/{optimised,baseline}/``) or,
failing that, local ``runs/<run_id>/``; never calls Vast. Prints markdown (or ``--format json``);
``--write`` also writes ``summary.md`` and ``summary.json`` into the eval dir.

``survivors``  Free, read-only. Lists any surviving rental of the evaluation's runs; exit 3 if any.

``summarize RUN_DIR`` and ``size``  Free. One run's measurements as JSON (used on Task 9's smoke to
fix the workload), and the protocol's sizing formula.

Exit codes: 0 ok; 2 bad arguments; 3 a rental of ours survives (or the listing could not be read);
4 the money cap would be exceeded; 5 a ``lab`` command failed, gave up, or a step needs a human.
stdout carries JSON (or the markdown report); diagnostics go to stderr.

Secrets: nothing secret is read into this process beyond what ``lab.env.load_lab_env`` puts in the
environment for the Vast client; error texts pass through ``lab.redact`` with URL query strings
stripped; snapshots are scrubbed the same way and never include ``result.json`` (tens of MB of
results per task) or task logs.

Usage (from the repo root)::

    uv run python scripts/fleet_eval.py pair --budget 8 --spent-so-far 21.40 \\
        --tasks 'seeds=0-139;work=137438953472;batch=65536;timeout=60m' \\
        --out research/18-vast-fleet/eval/pair-1
    uv run python scripts/fleet_eval.py report --write
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import re
import shlex
import statistics
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
DEFAULT_EVAL_DIR = REPO / "research" / "18-vast-fleet" / "eval"
DEFAULT_RUNS_DIR = REPO / "runs"

# The modmult workload, fixed for the evaluation (eval-protocol.md).
COMMAND = "python experiments/modmult/modmult.py"
UV_PROJECT = "experiments/modmult"
VERIFIER = "experiments/modmult/verify.py:check"
WORK_KEY = "work"
CYCLES_METRIC = "modmults"
DEFAULT_BATCH = "65536"

BASELINE_CAP = 20
DEFAULT_MAX_MACHINES = 20
DEFAULT_MONEY_CAP = 100.0
DEFAULT_MIN_CUDA = 12.8  # the default fleet image needs cuda_max_good >= 12.8 (spike)
DEFAULT_DISK_GB = 30  # FleetSpec.disk_gb's default
DEFAULT_WAIT_TIMEOUT = "8h"
# Re-checks of a still-listed rental before it counts as a survivor (Vast lists a destroyed
# instance for a while; we never poll it faster than every 15 s).
SETTLE_DELAYS_S: tuple[float, ...] = (30.0, 60.0, 90.0)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_SURVIVOR = 3
EXIT_MONEY = 4
EXIT_RUN = 5

LAB = ["uv", "run", "lab"]
ARMS = ("optimised", "baseline")

# Files a snapshot keeps. Top-level ones are the run's record; per-task ones are small.
TOP_FILES = ("manifest.json", "fleet_spec.json", "fleet_state.json", "fleet_decisions.jsonl")
TASK_FILES = frozenset({"metrics.jsonl", "verification.json", "gpu.json", "effective_config.json"})
MAX_TASK_FILE_BYTES = 2_000_000

# Decision-log conventions this report reads (Task 8 owns the strings; see eval-protocol.md).
EXPLORE_RE = re.compile(r"explor|opening|spread|unmeasured", re.IGNORECASE)
DEAD_RE = re.compile(r"dead|no heartbeat|boot", re.IGNORECASE)
FINISH_KEY_RE = re.compile(
    r"(?:^|_)(?:eta|finish|remaining_work_time|remaining_time)(?:_|$)", re.IGNORECASE
)
PROJECTED_KEY_RE = re.compile(r"projected_total", re.IGNORECASE)

_URL_QUERY = re.compile(r"(https?://[^\s?'\"]+)\?[^\s'\"]*")
_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

Runner = Callable[[list[str]], tuple[int, str]]


def say(msg: str) -> None:
    print(f"[fleet-eval] {msg}", file=sys.stderr, flush=True)


def safe_text(x: object, limit: int = 500) -> str:
    """Error/output text fit for a committed file: secrets masked, URL query strings dropped."""
    from lab.redact import redact

    return _URL_QUERY.sub(r"\1?<query-redacted>", redact(str(x)))[:limit]


def _strip_queries(text: str) -> str:
    return _URL_QUERY.sub(r"\1?<query-redacted>", text)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


# ----------------------------------------------------------------------------- small parsers


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _int(v: Any) -> int | None:
    f = _num(v)
    return int(f) if f is not None else None


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _ts(v: Any) -> datetime | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _median(xs: Iterable[float]) -> float | None:
    vals = [x for x in xs if x is not None]
    return statistics.median(vals) if vals else None


def parse_seeds(s: str) -> list[int]:
    """``0-139`` or ``0,1,2`` (or a mix, ``0-3,7``)."""
    out: list[int] = []
    for part in (p.strip() for p in s.split(",")):
        if not part:
            continue
        lo, sep, hi = part.partition("-")
        if sep:
            a, b = int(lo), int(hi)
            if b < a:
                raise ValueError(f"seed range {part!r} runs backwards")
            out.extend(range(a, b + 1))
        else:
            out.append(int(part))
    if not out:
        raise ValueError(f"no seeds in {s!r}")
    if len(set(out)) != len(out):
        raise ValueError(f"duplicate seeds in {s!r}")
    return out


# ----------------------------------------------------------------------------- workload


@dataclass(frozen=True)
class Workload:
    """The tasks of one run: every (grid cell, seed). ``work`` is a task's modmults."""

    seeds: str
    grid: dict[str, list[str]]
    task_timeout: str | None = None

    def cells(self) -> list[dict[str, str]]:
        keys = list(self.grid)
        return [dict(zip(keys, vals, strict=True))
                for vals in itertools.product(*(self.grid[k] for k in keys))]

    def n_tasks(self) -> int:
        return len(parse_seeds(self.seeds)) * len(self.cells())

    def total_work(self) -> float:
        n = len(parse_seeds(self.seeds))
        return float(sum(int(c[WORK_KEY]) * n for c in self.cells()))

    def sweep_args(self) -> list[str]:
        args = ["--seeds", self.seeds]
        for k, vs in self.grid.items():
            args += ["--grid", f"{k}={','.join(vs)}"]
        args += [
            "--work-key", WORK_KEY, "--cycles-metric", CYCLES_METRIC,
            "--uv-project", UV_PROJECT, "--command", COMMAND, "--verifier", VERIFIER,
        ]
        if self.task_timeout:
            args += ["--timeout", self.task_timeout]
        return args


def parse_workload(spec: str) -> Workload:
    """``seeds=0-139;work=137438953472;batch=65536;timeout=60m``. ``seeds`` and ``work`` are
    required; ``batch`` defaults to 65536; ``timeout`` is the per-task timeout; every other key is
    a grid key (``k=v1,v2``). Refuses a ``work`` that is not a multiple of ``batch`` — the fixture
    would refuse it on the machine, after we paid for the boot."""
    seeds: str | None = None
    timeout: str | None = None
    grid: dict[str, list[str]] = {}
    for part in (p.strip() for p in spec.split(";")):
        if not part:
            continue
        key, sep, val = part.partition("=")
        key, val = key.strip(), val.strip()
        if not sep or not key or not val:
            raise ValueError(f"workload part {part!r} is not key=value")
        if key == "seeds":
            seeds = val
        elif key == "timeout":
            timeout = val
        elif key == "seed":
            raise ValueError("use seeds=..., not a grid key 'seed'")
        else:
            vals = [v.strip() for v in val.split(",") if v.strip()]
            if not vals:
                raise ValueError(f"grid key {key!r} has no values")
            grid[key] = vals
    if seeds is None:
        raise ValueError("the workload needs seeds=...")
    parse_seeds(seeds)
    if WORK_KEY not in grid:
        raise ValueError(f"the workload needs {WORK_KEY}=... (modmults per task)")
    grid.setdefault("batch", [DEFAULT_BATCH])
    for w in grid[WORK_KEY]:
        for b in grid["batch"]:
            try:
                wi, bi = int(w), int(b)
            except ValueError as e:
                raise ValueError(f"work and batch must be integers (got {w!r}, {b!r})") from e
            if bi < 1 or wi < bi or wi % bi:
                raise ValueError(f"work={w} must be a positive multiple of batch={b}")
    return Workload(seeds=seeds, grid=grid, task_timeout=timeout)


# ----------------------------------------------------------------------------- sizing


def size_workload(
    *,
    budget: float,
    usd_per_gmodmult: float,
    rate_mid: float,
    frac: float = 0.60,
    task_s: float = 300.0,
    batch: int = int(DEFAULT_BATCH),
    timeout: str = "120m",
    boot_s: float = 600.0,
    machines_eff: float = 15.0,
    rate_avg: float | None = None,
) -> dict[str, Any]:
    """The protocol's sizing formula (eval-protocol.md, "Workload"). A task is ``batch`` chains of
    ``x`` steps, ``x`` the power of two nearest ``rate_mid x task_s / batch`` (so ``work`` is an
    exact multiple of ``batch``); the run is as many tasks as make the expected all-in spend
    ``frac x budget`` at ``usd_per_gmodmult``. Also returns the expected spend and a rough
    wall-clock (boot + work / (machines_eff x rate_avg)) for the 30-60 min check. Pure."""
    for name, v in (("budget", budget), ("usd_per_gmodmult", usd_per_gmodmult),
                    ("rate_mid", rate_mid), ("frac", frac), ("task_s", task_s),
                    ("machines_eff", machines_eff)):
        if not (math.isfinite(v) and v > 0):
            raise ValueError(f"{name} must be positive (got {v})")
    if batch < 1:
        raise ValueError(f"batch must be at least 1 (got {batch})")
    x = 2 ** max(0, round(math.log2(max(1.0, rate_mid * task_s / batch))))
    work = batch * x
    n = max(1, round(frac * budget / usd_per_gmodmult * 1e9 / work))
    total = n * work
    avg = rate_avg or rate_mid
    return {
        "tasks": f"seeds=0-{n - 1};work={work};batch={batch};timeout={timeout}",
        "n_tasks": n,
        "x": x,
        "work_per_task": work,
        "total_modmults": float(total),
        "expected_usd": total / 1e9 * usd_per_gmodmult,
        "expected_frac_of_budget": total / 1e9 * usd_per_gmodmult / budget,
        "task_s_at_rate_mid": work / rate_mid,
        "est_wall_min": (boot_s + total / (machines_eff * avg)) / 60.0,
        "inputs": {"budget": budget, "usd_per_gmodmult": usd_per_gmodmult, "rate_mid": rate_mid,
                   "frac": frac, "task_s": task_s, "batch": batch, "boot_s": boot_s,
                   "machines_eff": machines_eff, "rate_avg": avg},
    }


# ----------------------------------------------------------------------------- money


def money_refusal(
    *, spent_so_far: float, budget: float, cap: float, committed: float = 0.0
) -> str | None:
    """Why starting a run of ``budget`` would break the money cap, or ``None`` if it fits.
    ``committed`` is spend of this pair not yet in the ledger total (the optimised run)."""
    total = spent_so_far + committed + budget
    if total > cap + 1e-9:
        parts = [f"ledger spend ${spent_so_far:.2f}"]
        if committed:
            parts.append(f"this pair's optimised run ${committed:.2f}")
        parts.append(f"this run's budget ${budget:.2f}")
        return f"money cap: {' + '.join(parts)} = ${total:.2f} > cap ${cap:.2f}"
    return None


# ----------------------------------------------------------------------------- baseline rule


@dataclass(frozen=True)
class BaselinePlan:
    gpu_name: str
    dph_cheapest: float
    budget_usd: float
    t_opt_hours: float
    machines_raw: int  # floor(B / (dph x T)) before the minimum and the cap
    machines: int
    cap: int
    capped: bool
    offers_considered: int  # single-GPU offers the rule chose from
    offers_of_model: int  # how many of those were the chosen model (its supply right now)
    cheapest_by_model: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def baseline_rule(
    offers: Iterable[Any], *, budget_usd: float, t_opt_hours: float, cap: int = BASELINE_CAP
) -> BaselinePlan:
    """The user's fixed baseline: the cheapest-per-hour single-GPU model among ``offers`` (already
    filtered like the fleet filters them), and as many machines as ``budget_usd`` pays for over
    the optimised run's duration — ``max(1, floor(B / (dph x T)))``, at most ``cap``. Multi-GPU
    offers never count: every fleet machine is a single-GPU rental. Pure."""
    if not (math.isfinite(t_opt_hours) and t_opt_hours > 0):
        raise ValueError(f"the optimised run's duration must be positive (got {t_opt_hours} h)")
    if not (math.isfinite(budget_usd) and budget_usd > 0):
        raise ValueError(f"the budget must be positive (got {budget_usd})")
    if cap < 1:
        raise ValueError(f"the machine cap must be at least 1 (got {cap})")
    single: list[tuple[str, float]] = []
    for o in offers:
        name = getattr(o, "gpu_name", None)
        dph = _num(getattr(o, "dph_total", None))
        if getattr(o, "num_gpus", None) != 1 or not isinstance(name, str) or not name:
            continue
        if dph is None or dph <= 0:
            continue
        single.append((name, dph))
    if not single:
        raise ValueError("no single-GPU offer to choose the baseline model from")
    gpu, dph = min(single, key=lambda x: (x[1], x[0]))
    by_model: dict[str, list[float]] = {}
    for name, p in single:
        by_model.setdefault(name, []).append(p)
    ranked = sorted(by_model.items(), key=lambda kv: (min(kv[1]), kv[0]))
    # The epsilon keeps a product like 8 / (0.2 x 10/3) = 11.999999999999998 at 12.
    raw = math.floor(budget_usd / (dph * t_opt_hours) + 1e-9)
    n = min(cap, max(1, raw))
    return BaselinePlan(
        gpu_name=gpu,
        dph_cheapest=dph,
        budget_usd=budget_usd,
        t_opt_hours=t_opt_hours,
        machines_raw=raw,
        machines=n,
        cap=cap,
        capped=raw > cap,
        offers_considered=len(single),
        offers_of_model=len(by_model[gpu]),
        cheapest_by_model=[
            {"gpu_name": k, "dph_min": round(min(v), 4), "offers": len(v)} for k, v in ranked[:12]
        ],
    )


# ----------------------------------------------------------------------------- survivors

_ROW_FIELDS = ("id", "label", "actual_status", "intended_status", "cur_state", "gpu_name",
               "dph_total", "start_date")


@dataclass
class SurvivorReport:
    ok: bool
    runs: list[str]
    survivors: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    checks: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def check_survivors(
    vast: Any,
    runs: Sequence[tuple[str, str]],
    *,
    sleep: Callable[[float], None],
    settle_delays: Sequence[float] = SETTLE_DELAYS_S,
) -> SurvivorReport:
    """Is any rental of these runs still listed? Read-only — it never destroys anything. A run
    whose listing cannot be read counts against ``ok`` (fail closed: an unreadable listing proves
    nothing). Anything found is re-checked after each of ``settle_delays``, because Vast keeps
    listing a destroyed instance for a while; only what is still there at the end survives."""
    todo = list(dict.fromkeys(runs))
    report = SurvivorReport(ok=True, runs=[r for r, _ in todo])
    delays = list(settle_delays)
    while True:
        survivors: dict[str, list[dict[str, Any]]] = {}
        errors: dict[str, str] = {}
        for run_id, project in todo:
            report.checks += 1
            try:
                rows = vast.instances_for_run(run_id, project)
            except Exception as e:  # noqa: BLE001 — any listing failure is "cannot tell"
                errors[run_id] = safe_text(f"{type(e).__name__}: {e}")
                continue
            if rows:
                survivors[run_id] = [
                    {k: r[k] for k in _ROW_FIELDS if k in r} for r in rows if isinstance(r, dict)
                ]
        report.survivors, report.errors = survivors, errors
        if (not survivors and not errors) or not delays:
            break
        sleep(delays.pop(0))
        todo = [r for r in todo if r[0] in survivors or r[0] in errors]
    report.ok = not report.survivors and not report.errors
    return report


# ----------------------------------------------------------------------------- run files


@dataclass
class RunFiles:
    run_dir: Path
    manifest: dict[str, Any] | None = None
    spec: dict[str, Any] | None = None
    state: dict[str, Any] | None = None
    decisions: list[dict[str, Any]] = field(default_factory=list)
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _read_json(path: Path, rf: RunFiles, name: str, *, required: bool = True) -> Any:
    if not path.is_file():
        if required:
            rf.missing.append(name)
        return None
    try:
        return json.loads(path.read_text(errors="replace"))
    except (OSError, ValueError) as e:
        rf.problems.append(f"{name}: unreadable ({type(e).__name__})")
        return None


def _shallowest(root: Path, name: str) -> Path | None:
    found = sorted(root.rglob(name), key=lambda p: (len(p.parts), str(p)))
    return found[0] if found else None


def _read_task_dir(d: Path, rf: RunFiles) -> dict[str, Any]:
    """Per-task facts: end-to-end modmults/s (the fixture's last ``modmults_per_s``), the
    self-check, and the kernel (gpu.json names CGBN's commit or NVRTC; none = the CPU path)."""
    out: dict[str, Any] = {"rate": None, "verification": None, "kernel": None,
                           "kernel_rate": None, "device": None}
    mpath = _shallowest(d, "metrics.jsonl")
    if mpath is not None:
        bad = 0
        for line in mpath.read_text(errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(row, dict) and row.get("name") == "modmults_per_s":
                out["rate"] = _num(row.get("value"))
        if bad:
            rf.problems.append(f"tasks/{d.name}/metrics.jsonl: {bad} unreadable line(s)")
    vpath = _shallowest(d, "verification.json")
    if vpath is not None:
        v = _read_json(vpath, rf, f"tasks/{d.name}/verification.json")
        out["verification"] = v if isinstance(v, dict) else {"passed": None}
    gpath = _shallowest(d, "gpu.json")
    if gpath is not None:
        g = _dict(_read_json(gpath, rf, f"tasks/{d.name}/gpu.json"))
        out["kernel"] = ("gpu-cgbn" if "cgbn_commit" in g or "nvcc_path" in g
                         else "gpu-own" if "nvrtc" in g else "gpu-?")
        out["kernel_rate"] = _num(g.get("kernel_modmults_per_s"))
        out["device"] = g.get("device") if isinstance(g.get("device"), str) else None
    elif mpath is not None:
        out["kernel"] = "cpu"  # the GPU backends always write gpu.json
    return out


def load_run(run_dir: Path) -> RunFiles:
    """Read whatever of a run's files exist; name what is missing or unreadable, never raise."""
    rf = RunFiles(run_dir=run_dir)
    for name, attr in (("manifest.json", "manifest"), ("fleet_spec.json", "spec"),
                       ("fleet_state.json", "state")):
        obj = _read_json(run_dir / name, rf, name)
        if obj is not None and not isinstance(obj, dict):
            rf.problems.append(f"{name}: not a JSON object")
            obj = None
        setattr(rf, attr, obj)
    dpath = run_dir / "fleet_decisions.jsonl"
    if dpath.is_file():
        bad = 0
        for line in dpath.read_text(errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(d, dict):
                rf.decisions.append(d)
            else:
                bad += 1
        if bad:
            rf.problems.append(f"fleet_decisions.jsonl: {bad} unreadable line(s) skipped")
    else:
        rf.missing.append("fleet_decisions.jsonl")
    tdir = run_dir / "tasks"
    if tdir.is_dir():
        for sub in sorted(p for p in tdir.iterdir() if p.is_dir()):
            rf.tasks[sub.name] = _read_task_dir(sub, rf)
    else:
        rf.missing.append("tasks/")
    return rf


def snapshot_run(src: Path, dest: Path) -> dict[str, Any]:
    """Copy a run's record into ``dest`` for committing: the four top-level files and the small
    per-task files (metrics, self-check, gpu.json, effective config). Never ``result.json`` (tens
    of MB of hex per task) or logs. URL query strings are stripped (a pre-signed URL is the one
    credential these files could plausibly carry). ``lab.redact`` is deliberately NOT applied: it
    masks the value of every ``*_key`` JSON field, which would erase ``machine_key`` and cut every
    task off its machine; these files are lab-written under FR-J1 (no secrets in run records)."""
    dest.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    missing: list[str] = []
    skipped = 0
    for name in TOP_FILES:
        p = src / name
        if p.is_file():
            (dest / name).write_text(_strip_queries(p.read_text(errors="replace")))
            copied.append(name)
        else:
            missing.append(name)
    tdir = src / "tasks"
    if tdir.is_dir():
        for p in sorted(tdir.rglob("*")):
            if not p.is_file():
                continue
            if p.name not in TASK_FILES or p.stat().st_size > MAX_TASK_FILE_BYTES:
                skipped += 1
                continue
            rel = p.relative_to(src)
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_text(_strip_queries(p.read_text(errors="replace")))
            copied.append(str(rel))
    else:
        missing.append("tasks/")
    return {"from": str(src), "copied": len(copied), "missing": missing,
            "skipped_files": skipped}


# ----------------------------------------------------------------------------- one run's summary


def run_wall_s(rf: RunFiles) -> tuple[float | None, str]:
    """The run's wall-clock (``T_opt`` for the baseline rule) and where it came from."""
    man = rf.manifest or {}
    start = _ts(man.get("started_at")) or _ts(man.get("created_at"))
    end = _ts(man.get("ended_at"))
    if start is not None and end is not None:
        src = "started_at" if _ts(man.get("started_at")) else "created_at"
        return (end - start).total_seconds(), f"manifest {src} -> ended_at"
    ms = [m for m in _dict(_dict(rf.state).get("machines")).values() if isinstance(m, dict)]
    rented = [t for t in (_ts(m.get("rented_at")) for m in ms) if t]
    ended = [t for t in (_ts(m.get("ended_at")) for m in ms) if t]
    if rented and ended and len(ended) == len(ms):
        return (max(ended) - min(rented)).total_seconds(), "fleet_state first rent -> last end"
    return None, "unreadable: no manifest started/ended_at and no fully ended machine list"


def _machine_for_target(target: Any, machines: dict[str, dict[str, Any]]) -> str | None:
    """The machine a decision's ``target`` names: a machine key (``m03``), or else an offer or
    instance id — a rent may be logged before its key exists (the loop owns that choice)."""
    if target is None:
        return None
    t = str(target)
    if t in machines:
        return t
    if re.fullmatch(r"m\d+", t):
        return None  # a key with no machine: a rent Vast never created
    found = re.search(r"\d+", t)
    if found is None:
        return None
    n = int(found.group())
    for k, m in machines.items():
        if n in (_int(m.get("offer_id")), _int(m.get("instance_id"))):
            return k
    return None


def _pick(primary: Any, fallback: Any, name: str, problems: list[str]) -> Any:
    if primary is not None and fallback is not None:
        if abs(float(primary) - float(fallback)) > 1e-6 * max(1.0, abs(float(primary))):
            problems.append(f"{name}: manifest says {primary}, fleet_state says {fallback}")
    return primary if primary is not None else fallback


def _choose_points(points: list[tuple[datetime, Any]], mid: datetime | None) -> dict[str, Any]:
    first, last = points[0], points[-1]
    middle = (min(points, key=lambda p: abs((p[0] - mid).total_seconds()))
              if mid is not None else points[len(points) // 2])
    return {"first": first, "middle": middle, "last": last}


def summarize_run(
    rf: RunFiles, *, budget_usd: float | None = None, bin_s: float = 300.0
) -> dict[str, Any]:
    """Everything the evaluation measures for one run, from its files alone. Missing inputs make
    the dependent figures ``None`` and are named in ``missing``/``problems``; nothing raises."""
    man = rf.manifest or {}
    fleet = _dict(man.get("fleet"))
    spec = rf.spec or {}
    state = rf.state or {}
    problems = list(rf.problems)
    machines = {k: m for k, m in _dict(state.get("machines")).items() if isinstance(m, dict)}
    tstate = {k: t for k, t in _dict(state.get("tasks")).items() if isinstance(t, dict)}
    spec_tasks = {t["task_id"]: t for t in spec.get("tasks") or []
                  if isinstance(t, dict) and isinstance(t.get("task_id"), str)}
    budget = budget_usd if budget_usd is not None else (
        _num(spec.get("budget_usd"))
        or _num(_dict(_dict(man.get("run")).get("resolved_config")).get("budget_usd"))
    )

    # -- clock
    rented_at = {k: _ts(m.get("rented_at")) for k, m in machines.items()}
    rented_ok = {k: t for k, t in rented_at.items() if t is not None}
    t_start = (_ts(man.get("started_at")) or _ts(man.get("created_at"))
               or min((t for t in rented_at.values() if t), default=None))
    t_end = _ts(man.get("ended_at"))
    if t_end is None and machines and all(_ts(m.get("ended_at")) for m in machines.values()):
        t_end = max(_ts(m.get("ended_at")) for m in machines.values())  # type: ignore[type-var]
    now = datetime.now(UTC)

    def m_end(m: dict[str, Any]) -> datetime:
        return _ts(m.get("ended_at")) or t_end or now

    def m_dph(m: dict[str, Any]) -> float | None:
        billed = _num(m.get("billed_dph"))
        return billed if billed is not None else _num(m.get("offer_dph"))

    def m_spend(m: dict[str, Any]) -> float | None:
        start, dph = _ts(m.get("rented_at")), m_dph(m)
        if start is None or dph is None:
            return None
        return dph * max(0.0, (m_end(m) - start).total_seconds()) / 3600.0

    for k, m in machines.items():
        if m.get("ended_at") is None and t_end is not None:
            problems.append(f"machine {k} has no ended_at; counted to the run's end")
    spend_by_machine = {k: m_spend(m) for k, m in machines.items()}

    # -- tasks: the accepted attempt of every verified task
    accepted: dict[str, dict[str, Any]] = {}
    wrong = 0
    for tid, t in tstate.items():
        atts = [a for a in t.get("attempts") or [] if isinstance(a, dict)]
        wrong += sum(1 for a in atts if a.get("outcome") == "wrong")
        if t.get("state") != "verified":
            continue
        oks = [a for a in atts if a.get("outcome") == "ok"]
        if not oks:
            problems.append(f"task {tid} is verified but has no ok attempt")
            continue
        a = oks[-1]
        accepted[tid] = {
            "machine": a.get("machine_key"),
            "start": _ts(a.get("started_at")),
            "end": _ts(a.get("ended_at")),
            "cycles": _num(a.get("cycles")) or _num(_dict(spec_tasks.get(tid)).get("cycles")),
        }
    have_state = rf.state is not None
    n_ver_state = len(accepted) if have_state else None
    n_fail_state = (sum(1 for t in tstate.values() if t.get("state") == "failed")
                    if have_state else None)
    tasks_total = (_int(fleet.get("tasks_total")) or len(spec_tasks) or len(tstate) or None)
    tasks_verified = _pick(_int(fleet.get("tasks_verified")) if "tasks_verified" in fleet
                           else None, n_ver_state, "tasks_verified", problems)
    tasks_failed = _pick(_int(fleet.get("tasks_failed")) if "tasks_failed" in fleet else None,
                         n_fail_state, "tasks_failed", problems)
    cycles_state = (sum(a["cycles"] or 0.0 for a in accepted.values()) if have_state else None)
    cycles = _pick(_num(fleet.get("cycles_verified")) if "cycles_verified" in fleet else None,
                   cycles_state, "cycles_verified", problems)

    spent_state = (sum(v for v in spend_by_machine.values() if v is not None)
                   if machines else None)
    spent = _num(fleet.get("spent_usd"))
    spent_source = "manifest.fleet.spent_usd"
    if spent is None:
        spent, spent_source = spent_state, ("fleet_state machines" if machines else "unknown")

    ends = [a["end"] for a in accepted.values() if a["end"] is not None]
    t_last = max(ends) if ends else None
    t_last_s = (t_last - t_start).total_seconds() if t_last and t_start else None
    wall_s = (t_end - t_start).total_seconds() if t_end and t_start else None
    complete = bool(tasks_total) and tasks_verified == tasks_total

    gmod = cycles / 1e9 if cycles else None
    usd_per_gmod = spent / gmod if spent is not None and gmod else None
    avg_rate = gmod / t_last_s if gmod and t_last_s else None

    # -- dead launches: rented, ended, never became ready
    dead = [k for k, m in machines.items() if m.get("ready_at") is None
            and (m.get("ended_at") is not None or m.get("phase") == "ended")]
    dead_launches = {
        "count": len(dead),
        "usd": sum(spend_by_machine.get(k) or 0.0 for k in dead),
        "machines": dead,
        "destroy_decisions_naming_dead": sum(
            1 for d in rf.decisions
            if d.get("kind") == "destroy" and DEAD_RE.search(str(d.get("reason") or ""))
        ),
    }

    # -- GPU models
    models: dict[str, dict[str, Any]] = {}

    def model_entry(name: str) -> dict[str, Any]:
        return models.setdefault(name, {
            "machines": 0, "usd": 0.0, "machines_unpriced": 0, "tasks_verified": 0,
            "gmodmult_verified": 0.0, "_rates": [], "_krates": [], "kernels": Counter(),
            "dead_launches": 0,
        })

    for k, m in machines.items():
        e = model_entry(str(m.get("gpu_name") or "?"))
        e["machines"] += 1
        e["dead_launches"] += k in dead
        sp = spend_by_machine[k]
        if sp is None:
            e["machines_unpriced"] += 1
        else:
            e["usd"] += sp
    for tid, a in accepted.items():
        mrec = machines.get(str(a["machine"]))
        e = model_entry(str(mrec.get("gpu_name") or "?") if mrec else "?")
        e["tasks_verified"] += 1
        e["gmodmult_verified"] += (a["cycles"] or 0.0) / 1e9
        tf = rf.tasks.get(tid)
        if tf is None:
            e["kernels"]["unknown"] += 1
            continue
        e["kernels"][tf.get("kernel") or "unknown"] += 1
        if tf.get("rate"):
            e["_rates"].append(tf["rate"])
        if tf.get("kernel_rate"):
            e["_krates"].append(tf["kernel_rate"])
    for e in models.values():
        rates, krates = e.pop("_rates"), e.pop("_krates")
        e["kernels"] = dict(e["kernels"])
        r = _median(rates)
        kr = _median(krates)
        e["median_task_gmodmults_per_s"] = r / 1e9 if r is not None else None
        e["median_kernel_gmodmults_per_s"] = kr / 1e9 if kr is not None else None
        e["usd_per_gmodmult"] = (e["usd"] / e["gmodmult_verified"]
                                 if e["gmodmult_verified"] else None)

    # -- every answer checked?
    verifier = spec.get("verifier") if rf.spec is not None else None
    sc: Counter[str] = Counter()
    for tid in accepted:
        ver = _dict(rf.tasks.get(tid, {}).get("verification"))
        sc["missing" if not ver else "passed" if ver.get("passed") is True else "failed"] += 1
    all_checked = (bool(verifier) and have_state and sc["missing"] == 0 and sc["failed"] == 0
                   and tasks_verified == len(accepted))
    answers = {
        "verifier": verifier,
        "tasks_verified": tasks_verified,
        "wrong_results": wrong if have_state else None,
        "self_check_passed": sc["passed"],
        "self_check_failed": sc["failed"],
        "self_check_missing": sc["missing"],
        "all_checked": all_checked,
    }

    # -- modmults/s over time (verified work spread over its attempt window) + the decision log
    series: list[dict[str, Any]] = []
    if have_state and t_start is not None:
        stops = [t for t in [t_end, t_last, *(m_end(m) for m in machines.values())] if t]
        t_stop = max(stops, default=t_start)
        span = max(0.0, (t_stop - t_start).total_seconds())
        nbins = max(1, min(5000, math.ceil(span / bin_s))) if span > 0 else 1
        rate = [0.0] * nbins

        def b_of(sec: float) -> int:
            return min(nbins - 1, max(0, int(sec // bin_s)))

        for a in accepted.values():
            if a["end"] is None or not a["cycles"]:
                continue
            e1 = (a["end"] - t_start).total_seconds()
            s1 = (a["start"] - t_start).total_seconds() if a["start"] else e1
            if e1 <= s1:
                rate[b_of(e1)] += a["cycles"]
                continue
            for i in range(b_of(s1), b_of(e1) + 1):
                lo, hi = max(s1, i * bin_s), min(e1, (i + 1) * bin_s)
                if hi > lo:
                    rate[i] += a["cycles"] * (hi - lo) / (e1 - s1)
        kinds: list[Counter[str]] = [Counter() for _ in range(nbins)]
        for d in rf.decisions:
            at = _ts(d.get("at"))
            if at is not None:
                kinds[b_of((at - t_start).total_seconds())][str(d.get("kind"))] += 1
        for i in range(nbins):
            lo_t, hi_t = t_start + timedelta(seconds=i * bin_s), t_start + timedelta(
                seconds=(i + 1) * bin_s)
            live = [m for k, m in machines.items()
                    if k in rented_ok and rented_ok[k] < hi_t and m_end(m) > lo_t]
            series.append({
                "t_min": i * bin_s / 60.0,
                "gmodmults_per_s": rate[i] / bin_s / 1e9,
                "machines_live": len(live),
                "usd_per_h": sum(m_dph(m) or 0.0 for m in live),
                "rents": kinds[i]["rent"],
                "releases": kinds[i]["release"],
                "destroys": kinds[i]["destroy"],
            })

    # -- the optimiser's own quality signals
    kinds_all = Counter(str(d.get("kind")) for d in rf.decisions)
    explore_rents = [d for d in rf.decisions
                     if d.get("kind") == "rent" and EXPLORE_RE.search(str(d.get("reason") or ""))]
    explore_keys = {k for k in (_machine_for_target(d.get("target"), machines)
                                for d in explore_rents) if k is not None}
    exploration_usd = (sum(spend_by_machine.get(k) or 0.0 for k in explore_keys)
                       if explore_rents else None)
    first_measured: dict[str, datetime] = {}
    for a in accepted.values():
        mrec = machines.get(str(a["machine"]))
        if mrec and a["end"]:
            g = str(mrec.get("gpu_name"))
            first_measured[g] = min(first_measured.get(g, a["end"]), a["end"])
    blind = [k for k, m in machines.items() if k in rented_ok
             and (str(m.get("gpu_name")) not in first_measured
                  or rented_ok[k] < first_measured[str(m.get("gpu_name"))])]
    lifetimes = [(m_end(m) - rented_ok[k]).total_seconds() / 60.0
                 for k, m in machines.items() if k in rented_ok]
    boots = [(ready - rented_ok[k]).total_seconds() for k, m in machines.items()
             if k in rented_ok and (ready := _ts(m.get("ready_at"))) is not None]
    mid = t_start + (t_last - t_start) / 2 if t_start and t_last else None

    finish_pts: list[tuple[datetime, Any]] = []
    proj_pts: list[tuple[datetime, Any]] = []
    finish_keys: set[str] = set()
    for d in rf.decisions:
        at = _ts(d.get("at"))
        nums = _dict(d.get("numbers"))
        if at is None:
            continue
        for key, val in nums.items():
            x = _num(val)
            if x is None:
                continue
            if FINISH_KEY_RE.search(key):
                end = (datetime.fromtimestamp(x, UTC) if key.endswith("_at") or x > 1e9
                       else at + timedelta(seconds=x))
                finish_pts.append((at, end))
                finish_keys.add(key)
            elif PROJECTED_KEY_RE.search(key):
                proj_pts.append((at, x))
    actual_end = t_last if complete else None

    def rel_min(t: datetime | None) -> float | None:
        return (t - t_start).total_seconds() / 60.0 if t and t_start else None

    finish_prediction: dict[str, Any]
    if finish_pts:
        finish_prediction = {"keys": sorted(finish_keys), "n": len(finish_pts),
                             "actual_end_min": rel_min(actual_end)}
        for name, (at, end) in _choose_points(finish_pts, mid).items():
            finish_prediction[name] = {
                "at_min": rel_min(at), "predicted_end_min": rel_min(end),
                "error_s": (end - actual_end).total_seconds() if actual_end else None,
            }
    else:
        finish_prediction = {"n": 0, "note": "no finish-time key in Decision.numbers"}
    projected_total: dict[str, Any] = {
        "final_manifest": _num(fleet.get("projected_total_usd")), "n": len(proj_pts)}
    if proj_pts:
        for name, (at, val) in _choose_points(proj_pts, mid).items():
            projected_total[name] = {"at_min": rel_min(at), "value": val,
                                     "minus_actual_usd": val - spent if spent is not None
                                     else None}

    optimiser = {
        "rents": kinds_all["rent"],
        "releases": kinds_all["release"],
        "destroys": kinds_all["destroy"],
        "extends": kinds_all["extend"],
        "machines_total": _int(fleet.get("machines_total")) or len(machines) or None,
        "median_machine_life_min": _median(lifetimes),
        "median_boot_s": _median(boots),
        "exploration_usd": exploration_usd,
        "exploration_frac_of_budget": (exploration_usd / budget
                                       if exploration_usd is not None and budget else None),
        "exploration_source": ("rent decisions whose reason names exploration" if explore_rents
                               else "no rent decision tagged as exploration"),
        "exploration_rents_unmatched": len(explore_rents) - len(explore_keys),
        "blind_rent_usd": sum(spend_by_machine.get(k) or 0.0 for k in blind),
        "blind_rent_machines": len(blind),
        "finish_prediction": finish_prediction,
        "projected_total": projected_total,
    }

    return {
        "run_id": man.get("job_id") or spec.get("run_id") or rf.run_dir.name,
        "mode": spec.get("mode") or _dict(_dict(man.get("run")).get("resolved_config")).get("mode"),
        "status": man.get("status"),
        "end_reason": man.get("end_reason"),
        "stopped_reason": fleet.get("stopped_reason") or state.get("stopped_reason"),
        "teardown_status": man.get("teardown_status"),
        "budget_usd": budget,
        "tasks_total": tasks_total,
        "tasks_verified": tasks_verified,
        "tasks_failed": tasks_failed,
        "complete": complete,
        "started_at": iso(t_start) if t_start else None,
        "wall_s": wall_s,
        "t_last_verified_s": t_last_s,
        "spent_usd": spent,
        "spent_source": spent_source,
        "spent_state_usd": spent_state,
        "over_budget": (spent > budget + 1e-9) if spent is not None and budget else None,
        "cycles_verified": cycles,
        "usd_per_gmodmult": usd_per_gmod,
        "avg_gmodmults_per_s": avg_rate,
        "dead_launches": dead_launches,
        "gpu_models": models,
        "answers": answers,
        "rate_series": series,
        "optimiser": optimiser,
        "missing": list(rf.missing),
        "problems": problems,
    }


# ----------------------------------------------------------------------------- lab commands


def subprocess_runner(cmd: list[str]) -> tuple[int, str]:
    """Run a ``lab`` command from the repo root: stdout captured (JSON), stderr passed through,
    stdin closed so nothing can wait on a prompt."""
    say("$ " + " ".join(shlex.quote(c) for c in cmd))
    p = subprocess.run(cmd, cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       text=True, check=False)
    return p.returncode, p.stdout


def _fmt_usd(x: float) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".")


def sweep_cmd(
    workload: Workload,
    *,
    budget: float,
    max_machines: int,
    optimize: bool,
    accelerators: str | None = None,
    machines: int | None = None,
) -> list[str]:
    cmd = [*LAB, "sweep", "--embarrassingly-parallel"]
    if optimize:
        cmd.append("--optimize")
    cmd += ["--budget", _fmt_usd(budget)]
    if accelerators is not None:
        cmd += ["--accelerators", accelerators, "--machines", str(machines)]
    cmd += ["--max-machines", str(max_machines), *workload.sweep_args(), "--yes"]
    return cmd


def _last_json_object(text: str) -> dict[str, Any] | None:
    try:
        obj = json.loads(text.strip())
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    starts = [m.start() for m in re.finditer(r"(?m)^\{", text)]
    for pos in reversed(starts):
        try:
            obj = json.loads(text[pos:])
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def parse_run_id(stdout: str) -> str | None:
    """The run id from ``lab sweep``'s JSON (``{sweep_id, count, job_ids: [run_id]}``)."""
    obj = _last_json_object(stdout) or {}
    ids = obj.get("job_ids")
    cands = [ids[0]] if isinstance(ids, list) and ids else []
    cands += [obj.get(k) for k in ("run_id", "job_id", "sweep_id")]
    for c in cands:
        if isinstance(c, str) and _RUN_ID_RE.fullmatch(c):
            return c
    return None


def _compact_wait(stdout: str) -> dict[str, Any] | None:
    obj = _last_json_object(stdout)
    if obj is None:
        return None
    jobs = [{k: j.get(k) for k in ("job_id", "status", "end_reason", "teardown_status")}
            for j in obj.get("jobs") or [] if isinstance(j, dict)]
    return {"all_terminal": obj.get("all_terminal"), "teardown_leaks": obj.get("teardown_leaks"),
            "teardown_unknown": obj.get("teardown_unknown"), "jobs": jobs}


_WAIT_MEANING = {1: "gave up on --timeout", 2: "bad arguments", 3: "teardown leaked",
                 4: "--fail-fast tripped", 6: "teardown outcome unknown"}


# ----------------------------------------------------------------------------- pair


@dataclass
class PairOptions:
    out: Path
    budget: float
    workload: Workload
    workload_spec: str
    spent_so_far: float
    money_cap: float = DEFAULT_MONEY_CAP
    runs_dir: Path = DEFAULT_RUNS_DIR
    eval_dir: Path | None = None  # where the other pairs live; default: out's parent
    project: str = REPO.name  # label project when a run's own spec cannot be read
    max_machines: int = DEFAULT_MAX_MACHINES
    baseline_cap: int = BASELINE_CAP
    wait_timeout: str = DEFAULT_WAIT_TIMEOUT
    min_cuda: float = DEFAULT_MIN_CUDA
    disk_gb: int | None = None
    settle_delays: tuple[float, ...] = SETTLE_DELAYS_S
    also_check: tuple[str, ...] = ()
    optimised_run_id: str | None = None
    baseline_run_id: str | None = None


def _load_obj(path: Path) -> dict[str, Any] | None:
    try:
        obj = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def _save(path: Path, rec: dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rec, indent=2, sort_keys=True, default=str) + "\n")
    tmp.replace(path)


def _run_dir_for(run_id: str, opts: PairOptions, eval_dir: Path) -> Path | None:
    """Where a run's files are: local ``runs/`` first, else a committed snapshot."""
    if (opts.runs_dir / run_id / "manifest.json").is_file():
        return opts.runs_dir / run_id
    for pj in sorted(eval_dir.glob("*/pair.json")):
        rec = _load_obj(pj) or {}
        for arm in ARMS:
            if _dict(rec.get(arm)).get("run_id") == run_id and (pj.parent / arm).is_dir():
                return pj.parent / arm
    return None


def _project_of(run_id: str, opts: PairOptions, eval_dir: Path) -> str:
    """The project the run's labels were minted under (its spec), else ``opts.project``."""
    d = _run_dir_for(run_id, opts, eval_dir)
    spec = _load_obj(d / "fleet_spec.json") if d is not None else None
    proj = (spec or {}).get("project")
    return proj if isinstance(proj, str) else opts.project


def _known_runs(eval_dir: Path, rec: dict[str, Any], extra: Iterable[str]) -> list[str]:
    ids: list[str] = []
    for pj in sorted(eval_dir.glob("*/pair.json")):
        other = _load_obj(pj) or {}
        ids += [_dict(other.get(arm)).get("run_id") for arm in ARMS]  # type: ignore[misc]
    ids += [_dict(rec.get(arm)).get("run_id") for arm in ARMS]  # type: ignore[misc]
    ids += list(extra)
    return [i for i in dict.fromkeys(ids) if isinstance(i, str) and _RUN_ID_RE.fullmatch(i)]


def run_pair(
    opts: PairOptions,
    *,
    runner: Runner,
    vast: Any,
    sleep: Callable[[float], None],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[int, dict[str, Any]]:
    """One optimised run then its baseline. Returns ``(exit code, pair record)``; the record is
    also ``<out>/pair.json``, rewritten after every step."""
    out = opts.out
    eval_dir = opts.eval_dir or out.parent
    out.mkdir(parents=True, exist_ok=True)
    path = out / "pair.json"
    rec = _load_obj(path) or {}

    def save() -> None:
        _save(path, rec)

    def stop(code: int, status: str) -> tuple[int, dict[str, Any]]:
        rec["status"] = status
        rec.setdefault("events", []).append({"at": iso(now()), "status": status})
        save()
        say(status)
        return code, rec

    if rec.get("budget_usd") not in (None, opts.budget) or rec.get("workload") not in (
        None, opts.workload_spec
    ):
        return EXIT_USAGE, {**rec, "status": (
            f"refused: {path} was started with budget {rec.get('budget_usd')} and workload "
            f"{rec.get('workload')!r}; use a new --out for a different pair")}
    rec.update(pair=out.name, budget_usd=opts.budget, workload=opts.workload_spec,
               money_cap_usd=opts.money_cap, spent_so_far_usd=opts.spent_so_far,
               max_machines=opts.max_machines)
    for arm, adopt in (("optimised", opts.optimised_run_id), ("baseline", opts.baseline_run_id)):
        a = rec.setdefault(arm, {})
        if adopt:
            a.update(run_id=adopt, adopted=True)
            a.pop("submitting_at", None)
    save()

    def survivors_ok() -> SurvivorReport:
        ids = _known_runs(eval_dir, rec, opts.also_check)
        rep = check_survivors(vast, [(i, _project_of(i, opts, eval_dir)) for i in ids],
                              sleep=sleep, settle_delays=opts.settle_delays)
        rec["survivor_check"] = {"at": iso(now()), **rep.as_dict()}
        save()
        return rep

    def run_arm(arm: str, committed: float, build: Callable[[], list[str]]) -> int | None:
        a = rec[arm]
        if not a.get("run_id"):
            if a.get("submitting_at"):
                stop(EXIT_RUN, (
                    f"refused: a {arm} submit began at {a['submitting_at']} but its run id was "
                    "never recorded, so it may have created a paid run. Find it with `uv run lab "
                    f"list` and pass --{arm}-run-id <id> to adopt it (or delete the {arm} entry "
                    "from pair.json if there is none)"))
                return EXIT_RUN
            why = money_refusal(spent_so_far=opts.spent_so_far, budget=opts.budget,
                                cap=opts.money_cap, committed=committed)
            if why:
                stop(EXIT_MONEY, f"refused before the {arm} run: {why}")
                return EXIT_MONEY
            rep = survivors_ok()
            if not rep.ok:
                stop(EXIT_SURVIVOR, (
                    f"refused before the {arm} run: a rental of ours survives or the listing "
                    f"could not be read (survivors: {sorted(rep.survivors)}, unreadable: "
                    f"{sorted(rep.errors)}). This harness never destroys; the run's own "
                    "teardown and `lab reconcile` (dry run first) are the remedies"))
                return EXIT_SURVIVOR
            cmd = build()
            a.update(command=cmd, submitting_at=iso(now()))
            save()
            rc, stdout = runner(cmd)
            run_id = parse_run_id(stdout) if rc == 0 else None
            a["sweep_exit"] = rc
            if run_id is None:
                # lab refuses before claiming a run id, and a failed submit rents nothing
                # (Task 6a), so a non-zero exit without an id is safe to retry.
                a.pop("submitting_at", None)
                a["sweep_output"] = safe_text(stdout, limit=2000)
                stop(EXIT_RUN, f"the {arm} sweep exited {rc} without a run id; see sweep_output")
                return EXIT_RUN
            a.update(run_id=run_id, submitted_at=iso(now()))
            save()
        run_id = a["run_id"]
        rc, stdout = runner([*LAB, "wait", run_id, "--timeout", opts.wait_timeout])
        a.update(wait_exit=rc, wait_summary=_compact_wait(stdout), waited_at=iso(now()))
        save()
        if rc not in (0, 3, 6):
            stop(EXIT_RUN, (
                f"`lab wait {run_id}` exited {rc} ({_WAIT_MEANING.get(rc, 'unexpected')}); the "
                "run may still be live (its budget bounds it). Re-run this same command to "
                "resume: a recorded run is never resubmitted"))
            return EXIT_RUN
        if rc in (3, 6):
            a["teardown_warning"] = (
                f"lab wait exited {rc} ({_WAIT_MEANING[rc]}); the survivor check decides")
            say(a["teardown_warning"])
        src = opts.runs_dir / run_id
        if src.is_dir():
            a["snapshot"] = snapshot_run(src, out / arm)
        else:
            a["snapshot"] = {"from": str(src), "missing": ["run directory"]}
        save()
        return None

    # -- optimised arm
    code = run_arm("optimised", 0.0, lambda: sweep_cmd(
        opts.workload, budget=opts.budget, max_machines=opts.max_machines, optimize=True))
    if code is not None:
        return code, rec
    opt_id = rec["optimised"]["run_id"]
    opt_dir = out / "optimised" if (out / "optimised" / "manifest.json").is_file() else (
        opts.runs_dir / opt_id)
    opt_files = load_run(opt_dir)
    opt_spent = _num(_dict(_dict(opt_files.manifest).get("fleet")).get("spent_usd"))
    if opt_spent is None:
        opt_spent = opts.budget  # unreadable: count the whole budget, never zero
        rec["optimised"]["spent_note"] = "spend unreadable; counted as the full budget"
    rec["optimised"]["spent_usd"] = opt_spent

    # -- the baseline rule, taken once, right after the optimised run
    if "baseline_rule" not in rec and not rec["baseline"].get("run_id"):
        why = money_refusal(spent_so_far=opts.spent_so_far, budget=opts.budget,
                            cap=opts.money_cap, committed=opt_spent)
        if why:
            return stop(EXIT_MONEY, f"refused before the baseline run: {why}")
        t_opt_s, t_src = run_wall_s(opt_files)
        if t_opt_s is None or t_opt_s <= 0:
            return stop(EXIT_RUN, f"cannot size the baseline: optimised run wall-clock {t_src}")
        disk = opts.disk_gb or _int(_dict(opt_files.spec).get("disk_gb")) or DEFAULT_DISK_GB
        try:
            offers = vast.search(gpu_names=None, disk_gb=disk, min_cuda=opts.min_cuda)
        except Exception as e:  # noqa: BLE001
            return stop(EXIT_RUN, (f"offer search failed ({safe_text(e)}); re-run to retry — "
                                   "the rule is taken when a search succeeds"))
        try:
            plan = baseline_rule(offers, budget_usd=opts.budget, t_opt_hours=t_opt_s / 3600.0,
                                 cap=min(opts.baseline_cap, opts.max_machines))
        except ValueError as e:
            return stop(EXIT_RUN, f"cannot size the baseline: {e}")
        rec["baseline_rule"] = {
            **plan.as_dict(), "t_opt_s": t_opt_s, "t_opt_source": t_src,
            "searched_at": iso(now()), "disk_gb": disk, "min_cuda": opts.min_cuda,
            "offer_filters": "VastFleet.search: num_gpus=1, reliability>=0.95, rentable, "
                             f"disk>={disk} GB, inet_down<=0.02 $/GB, cuda>={opts.min_cuda}",
        }
        save()
        say(f"baseline: {plan.machines} x {plan.gpu_name} at ${plan.dph_cheapest:.4f}/h "
            f"(raw {plan.machines_raw}, T_opt {t_opt_s / 60:.1f} min)")
    rule = _dict(rec.get("baseline_rule"))

    # -- baseline arm
    code = run_arm("baseline", opt_spent, lambda: sweep_cmd(
        opts.workload, budget=opts.budget, max_machines=opts.max_machines, optimize=False,
        accelerators=str(rule["gpu_name"]).replace(" ", "_"), machines=int(rule["machines"])))
    if code is not None:
        return code, rec

    rep = survivors_ok()
    if not rep.ok:
        return stop(EXIT_SURVIVOR, (
            "both runs ended but a rental of ours survives or the listing could not be read: "
            f"{sorted(rep.survivors) or sorted(rep.errors)}"))
    return stop(EXIT_OK, "complete")


# ----------------------------------------------------------------------------- report


def _ratio(a: float | None, b: float | None) -> float | None:
    return a / b if a is not None and b else None


def compare(opt: dict[str, Any] | None, base: dict[str, Any] | None) -> dict[str, Any]:
    """Baseline over optimised for time and $/Gmodmult (> 1 = the optimiser did better);
    optimised over baseline for throughput (> 1 = the optimiser did better)."""
    if opt is None or base is None:
        return {"time_ratio": None, "usd_per_gmodmult_ratio": None, "throughput_ratio": None,
                "spend_ratio": None, "time_note": "an arm is missing"}
    note = ""
    time_ratio = None
    if opt["complete"] and base["complete"]:
        time_ratio = _ratio(base["t_last_verified_s"], opt["t_last_verified_s"])
    else:
        note = (f"incomplete (optimised {opt['tasks_verified']}/{opt['tasks_total']}, baseline "
                f"{base['tasks_verified']}/{base['tasks_total']} verified): time to the last "
                "verified task is not comparable; compare $/Gmodmult and throughput")
    return {
        "time_ratio": time_ratio,
        "usd_per_gmodmult_ratio": _ratio(base["usd_per_gmodmult"], opt["usd_per_gmodmult"]),
        "throughput_ratio": _ratio(opt["avg_gmodmults_per_s"], base["avg_gmodmults_per_s"]),
        "spend_ratio": _ratio(base["spent_usd"], opt["spent_usd"]),
        "time_note": note,
    }


RATIO_KEYS = ("time_ratio", "usd_per_gmodmult_ratio", "throughput_ratio", "spend_ratio")


def _spread(values: list[float | None]) -> dict[str, Any]:
    vals = [v for v in values if v is not None]
    return {"values": values, "n": len(vals), "min": min(vals, default=None),
            "median": _median(vals), "max": max(vals, default=None)}


def _natural(p: Path) -> list[Any]:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", p.name)]


def build_report(eval_dir: Path, *, runs_dir: Path = DEFAULT_RUNS_DIR,
                 bin_s: float = 300.0) -> dict[str, Any]:
    """Every pair under ``eval_dir`` summarised and compared, plus the spread across pairs and a
    per-GPU-model view. Reads files only; never calls Vast."""
    pairs: list[dict[str, Any]] = []
    pdirs = sorted((p for p in eval_dir.iterdir() if (p / "pair.json").is_file()),
                   key=_natural) if eval_dir.is_dir() else []
    for pdir in pdirs:
        rec = _load_obj(pdir / "pair.json") or {}
        budget = _num(rec.get("budget_usd"))
        entry: dict[str, Any] = {"name": pdir.name, "budget_usd": budget,
                                 "status": rec.get("status"), "workload": rec.get("workload"),
                                 "baseline_rule": rec.get("baseline_rule"), "missing": []}
        for arm in ARMS:
            run_id = _dict(rec.get(arm)).get("run_id")
            if (pdir / arm / "manifest.json").is_file():
                src: Path | None = pdir / arm
            elif isinstance(run_id, str) and (runs_dir / run_id).is_dir():
                src = runs_dir / run_id
            else:
                src = None
            if src is None:
                entry[arm] = None
                entry["missing"].append(
                    f"{arm}: " + (f"no snapshot in {pdir.name}/{arm}/ and no runs/{run_id}/"
                                  if run_id else "no run id recorded"))
                continue
            s = summarize_run(load_run(src), budget_usd=budget, bin_s=bin_s)
            s["source"] = str(src)
            entry[arm] = s
        entry["comparison"] = compare(entry["optimised"], entry["baseline"])
        pairs.append(entry)
    spread = {k: _spread([p["comparison"][k] for p in pairs]) for k in RATIO_KEYS}
    by_model: dict[str, dict[str, dict[str, Any]]] = {}
    for p in pairs:
        for arm in ARMS:
            s = p[arm]
            if s is None:
                continue
            for name, e in s["gpu_models"].items():
                kernels = "+".join(sorted(e["kernels"])) or "-"
                agg = by_model.setdefault(arm, {}).setdefault(f"{name} [{kernels}]", {
                    "runs": 0, "machines": 0, "dead_launches": 0, "tasks_verified": 0,
                    "gmodmult_verified": 0.0, "usd": 0.0, "_rates": [], "_krates": []})
                agg["runs"] += 1
                for k in ("machines", "dead_launches", "tasks_verified", "gmodmult_verified",
                          "usd"):
                    agg[k] += e[k]
                agg["_rates"].append(e["median_task_gmodmults_per_s"])
                agg["_krates"].append(e["median_kernel_gmodmults_per_s"])
    for arm_models in by_model.values():
        for agg in arm_models.values():
            agg["median_task_gmodmults_per_s"] = _median(agg.pop("_rates"))
            agg["median_kernel_gmodmults_per_s"] = _median(agg.pop("_krates"))
            agg["usd_per_gmodmult"] = (agg["usd"] / agg["gmodmult_verified"]
                                       if agg["gmodmult_verified"] else None)
    return {"generated_at": iso(datetime.now(UTC)), "eval_dir": str(eval_dir), "pairs": pairs,
            "spread": spread, "by_model": by_model}


def _f(x: Any, nd: int = 2) -> str:
    if x is None:
        return "–"
    if isinstance(x, bool):
        return "yes" if x else "no"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def _t(usd_per_gmod: float | None) -> str:
    """$ per 10^12 modmults, the unit of kernel-race.md."""
    return _f(usd_per_gmod * 1000.0, 3) if usd_per_gmod is not None else "–"


def _m(seconds: float | None) -> str:
    return _f(seconds / 60.0, 1) if seconds is not None else "–"


def _table(head: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return out


def render_markdown(rep: dict[str, Any]) -> str:
    L: list[str] = [f"# Fleet evaluation summary (generated {rep['generated_at']})", "",
                    "Ratios: time and $/Gmodmult are baseline / optimised, throughput is "
                    "optimised / baseline; > 1 means the optimiser did better.", ""]
    runs = [(p, arm, p[arm]) for p in rep["pairs"] for arm in ARMS if p[arm] is not None]

    L += ["## Per run", ""]
    L += _table(
        ["pair", "arm", "run", "status", "GPU models (machines)", "verified/total",
         "t last verified (min)", "wall (min)", "spent $", "$/Gmodmult", "$/10^12",
         "avg Gmodmult/s", "dead launches", "answers checked", "teardown"],
        [[p["name"], arm, str(s["run_id"]), _f(s["status"]),
          ", ".join(f"{k} ({v['machines']})" for k, v in s["gpu_models"].items()) or "–",
          f"{_f(s['tasks_verified'])}/{_f(s['tasks_total'])}", _m(s["t_last_verified_s"]),
          _m(s["wall_s"]), _f(s["spent_usd"], 3), _f(s["usd_per_gmodmult"], 6),
          _t(s["usd_per_gmodmult"]), _f(s["avg_gmodmults_per_s"], 2),
          f"{s['dead_launches']['count']} (${s['dead_launches']['usd']:.3f})",
          _f(s["answers"]["all_checked"]), _f(s["teardown_status"])]
         for p, arm, s in runs])

    L += ["", "## Pairs", ""]
    rows = []
    for p in rep["pairs"]:
        c, r = p["comparison"], _dict(p["baseline_rule"])
        rule = (f"{r.get('machines')} x {r.get('gpu_name')} @ ${_f(_num(r.get('dph_cheapest')), 4)}"
                f"/h, T_opt {_m(_num(r.get('t_opt_s')))} min" if r else "–")
        rows.append([p["name"], _f(c["time_ratio"]), _f(c["usd_per_gmodmult_ratio"]),
                     _f(c["throughput_ratio"]), _f(c["spend_ratio"]), rule,
                     c["time_note"] or "", "; ".join(p["missing"]) or ""])
    L += _table(["pair", "time ratio", "$/Gmodmult ratio", "throughput ratio", "spend ratio",
                 "baseline rule", "note", "missing"], rows)

    L += ["", "## Spread across pairs", ""]
    L += _table(["metric", "per pair", "n", "min", "median", "max"],
                [[k, ", ".join(_f(v) for v in s["values"]), str(s["n"]), _f(s["min"]),
                  _f(s["median"]), _f(s["max"])] for k, s in rep["spread"].items()])

    L += ["", "## GPU models (all pairs, per arm)", ""]
    L += _table(["arm", "model [kernel]", "runs", "machines", "dead", "tasks verified",
                 "median task Gmodmult/s", "median kernel Gmodmult/s", "$", "$/Gmodmult",
                 "$/10^12"],
                [[arm, name, str(a["runs"]), str(a["machines"]), str(a["dead_launches"]),
                  str(a["tasks_verified"]), _f(a["median_task_gmodmults_per_s"], 3),
                  _f(a["median_kernel_gmodmults_per_s"], 3), _f(a["usd"], 3),
                  _f(a["usd_per_gmodmult"], 6), _t(a["usd_per_gmodmult"])]
                 for arm, models in rep["by_model"].items() for name, a in models.items()])

    L += ["", "## Optimiser signals", ""]
    rows = []
    for p, arm, s in runs:
        o = s["optimiser"]
        fp, pt = o["finish_prediction"], o["projected_total"]

        def pred(k: str, fp: dict[str, Any] = fp) -> str:
            e = fp.get(k)
            if not e:
                return "–"
            return f"@{_f(e['at_min'], 0)}m: {_f(e['predicted_end_min'], 0)}m ({_f(e['error_s'], 0)} s)"

        def proj(k: str, pt: dict[str, Any] = pt) -> str:
            e = pt.get(k)
            return f"@{_f(e['at_min'], 0)}m: ${_f(e['value'], 2)}" if e else "–"

        rows.append([p["name"], arm, _f(o["exploration_usd"], 3),
                     _f(o["exploration_frac_of_budget"] * 100 if o["exploration_frac_of_budget"]
                        is not None else None, 1),
                     _f(o["blind_rent_usd"], 3), f"{o['rents']}/{o['releases']}/{o['destroys']}",
                     _f(o["median_machine_life_min"], 1), pred("first"), pred("middle"),
                     pred("last"), _f(fp.get("actual_end_min"), 1), proj("first"),
                     proj("last"), _f(s["spent_usd"], 3)])
    L += _table(["pair", "arm", "exploration $", "% of B", "blind-rent $", "rent/release/destroy",
                 "median life (min)", "finish pred. first", "middle", "last", "actual end (min)",
                 "projected $ first", "last", "actual $"], rows)
    L += ["", "Exploration $ = spend on machines whose rent decision names exploration; blind-rent"
          " $ = spend on machines rented before their GPU model had a verified result. Finish "
          "predictions are (decision time: predicted end (error vs the actual last verified "
          "task)).", ""]

    L += ["## Throughput over time", ""]
    for p, arm, s in runs:
        L += [f"### {p['name']} {arm} ({s['run_id']})", ""]
        if not s["rate_series"]:
            L += ["(no fleet_state.json: no time series)", ""]
            continue
        L += _table(["t (min)", "Gmodmult/s", "machines live", "$/h", "rents", "releases",
                     "destroys"],
                    [[_f(b["t_min"], 0), _f(b["gmodmults_per_s"], 3), str(b["machines_live"]),
                      _f(b["usd_per_h"], 3), str(b["rents"]), str(b["releases"]),
                      str(b["destroys"])] for b in s["rate_series"]])
        L.append("")

    gaps = [f"- {p['name']} {arm}: missing {', '.join(s['missing'])}"
            + (f"; problems: {'; '.join(s['problems'])}" if s["problems"] else "")
            for p, arm, s in runs if s["missing"] or s["problems"]]
    gaps += [f"- {p['name']}: {m}" for p in rep["pairs"] for m in p["missing"]]
    if gaps:
        L += ["## Missing data and problems", "", *gaps, ""]
    return "\n".join(L)


# ----------------------------------------------------------------------------- CLI


def _real_vast() -> Any:
    from lab.env import load_lab_env
    from lab.fleet.vast import VastFleet

    load_lab_env(REPO)  # names only; values stay in the environment
    return VastFleet()


def _cmd_pair(ns: argparse.Namespace) -> int:
    try:
        wl = parse_workload(ns.tasks)
    except ValueError as e:
        say(f"bad --tasks: {e}")
        return EXIT_USAGE
    if ns.budget <= 0 or ns.spent_so_far < 0 or ns.money_cap <= 0:
        say("--budget and --money-cap must be positive, --spent-so-far non-negative")
        return EXIT_USAGE
    out = Path(ns.out).resolve()
    opts = PairOptions(
        out=out, budget=ns.budget, workload=wl, workload_spec=ns.tasks,
        spent_so_far=ns.spent_so_far, money_cap=ns.money_cap, runs_dir=Path(ns.runs_dir),
        eval_dir=Path(ns.eval_dir) if ns.eval_dir else None,
        project=ns.project or REPO.name, max_machines=ns.max_machines,
        baseline_cap=ns.baseline_cap, wait_timeout=ns.wait_timeout, min_cuda=ns.min_cuda,
        disk_gb=ns.disk_gb, also_check=tuple(ns.also_check or ()),
        optimised_run_id=ns.optimised_run_id, baseline_run_id=ns.baseline_run_id,
    )
    say(f"pair {out.name}: {wl.n_tasks()} task(s), {wl.total_work():.4g} modmults, B=${ns.budget}"
        f", ledger ${ns.spent_so_far:.2f} of cap ${ns.money_cap:.2f}")
    import time

    code, rec = run_pair(opts, runner=subprocess_runner, vast=_real_vast(), sleep=time.sleep)
    print(json.dumps(rec, indent=2, sort_keys=True, default=str))
    return code


def _cmd_survivors(ns: argparse.Namespace) -> int:
    import time

    eval_dir = Path(ns.eval_dir)
    opts = PairOptions(out=eval_dir / "_", budget=1.0, workload=Workload("0", {}),
                       workload_spec="", spent_so_far=0.0, runs_dir=Path(ns.runs_dir),
                       project=ns.project or REPO.name)
    ids = _known_runs(eval_dir, {}, ns.run_id or ())
    rep = check_survivors(_real_vast(), [(i, _project_of(i, opts, eval_dir)) for i in ids],
                          sleep=time.sleep)
    print(json.dumps(rep.as_dict(), indent=2))
    return EXIT_OK if rep.ok else EXIT_SURVIVOR


def _cmd_report(ns: argparse.Namespace) -> int:
    eval_dir = Path(ns.eval_dir)
    rep = build_report(eval_dir, runs_dir=Path(ns.runs_dir), bin_s=ns.bin_min * 60.0)
    md = render_markdown(rep)
    js = json.dumps(rep, indent=2, sort_keys=True, default=str)
    if ns.write:
        eval_dir.mkdir(parents=True, exist_ok=True)
        (eval_dir / "summary.md").write_text(md + "\n")
        (eval_dir / "summary.json").write_text(js + "\n")
        say(f"wrote {eval_dir / 'summary.md'} and summary.json")
    print(js if ns.format == "json" else md)
    return EXIT_OK


def _cmd_summarize(ns: argparse.Namespace) -> int:
    s = summarize_run(load_run(Path(ns.run_dir)), budget_usd=ns.budget, bin_s=ns.bin_min * 60.0)
    print(json.dumps(s, indent=2, sort_keys=True, default=str))
    return EXIT_OK


def _cmd_size(ns: argparse.Namespace) -> int:
    try:
        out = size_workload(
            budget=ns.budget, usd_per_gmodmult=ns.usd_per_gmodmult, rate_mid=ns.rate_mid,
            frac=ns.frac, task_s=ns.task_min * 60.0, batch=ns.batch, timeout=ns.timeout,
            boot_s=ns.boot_min * 60.0, machines_eff=ns.machines_eff, rate_avg=ns.rate_avg)
    except ValueError as e:
        say(str(e))
        return EXIT_USAGE
    print(json.dumps(out, indent=2))
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fleet_eval.py", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pair", help="PAID: one optimised run, then its sized baseline")
    p.add_argument("--budget", type=float, required=True, help="B in USD, per run")
    p.add_argument("--tasks", required=True,
                   help="workload, e.g. 'seeds=0-139;work=137438953472;batch=65536;timeout=60m'")
    p.add_argument("--out", required=True, help="pair dir, e.g. research/18-vast-fleet/eval/pair-1")
    p.add_argument("--spent-so-far", type=float, required=True,
                   help="the money ledger's total spend so far, USD")
    p.add_argument("--money-cap", type=float, default=DEFAULT_MONEY_CAP)
    p.add_argument("--max-machines", type=int, default=DEFAULT_MAX_MACHINES)
    p.add_argument("--baseline-cap", type=int, default=BASELINE_CAP)
    p.add_argument("--wait-timeout", default=DEFAULT_WAIT_TIMEOUT,
                   help="per `lab wait`; on timeout the harness stops (re-run to resume)")
    p.add_argument("--min-cuda", type=float, default=DEFAULT_MIN_CUDA)
    p.add_argument("--disk-gb", type=int, default=None,
                   help="baseline offer filter (default: the optimised run's spec, else 30)")
    p.add_argument("--runs-dir", default=str(DEFAULT_RUNS_DIR))
    p.add_argument("--eval-dir", default=None, help="other pairs' dir (default: --out's parent)")
    p.add_argument("--project", default=None,
                   help="label project when a run's spec is unreadable (default: repo dir name)")
    p.add_argument("--also-check", action="append", metavar="RUN_ID",
                   help="another run whose rentals must be gone first (repeatable)")
    p.add_argument("--optimised-run-id", default=None, help="adopt an already-submitted run")
    p.add_argument("--baseline-run-id", default=None, help="adopt an already-submitted run")
    p.set_defaults(func=_cmd_pair)

    r = sub.add_parser("report", help="aggregate every pair (files only, no Vast)")
    r.add_argument("--eval-dir", default=str(DEFAULT_EVAL_DIR))
    r.add_argument("--runs-dir", default=str(DEFAULT_RUNS_DIR))
    r.add_argument("--format", choices=("md", "json"), default="md")
    r.add_argument("--write", action="store_true", help="also write summary.md + summary.json")
    r.add_argument("--bin-min", type=float, default=5.0, help="time-series bin, minutes")
    r.set_defaults(func=_cmd_report)

    s = sub.add_parser("survivors", help="read-only: any rental of the evaluation's runs left?")
    s.add_argument("--eval-dir", default=str(DEFAULT_EVAL_DIR))
    s.add_argument("--runs-dir", default=str(DEFAULT_RUNS_DIR))
    s.add_argument("--run-id", action="append", help="also check this run (repeatable)")
    s.add_argument("--project", default=None)
    s.set_defaults(func=_cmd_survivors)

    m = sub.add_parser("summarize", help="one run's measurements, as JSON (files only)")
    m.add_argument("run_dir", help="runs/<run_id> or a snapshot dir")
    m.add_argument("--budget", type=float, default=None)
    m.add_argument("--bin-min", type=float, default=5.0)
    m.set_defaults(func=_cmd_summarize)

    z = sub.add_parser("size", help="the protocol's workload sizing formula (pure arithmetic)")
    z.add_argument("--usd-per-gmodmult", type=float, required=True,
                   help="all-in $ per 10^9 modmults of an optimise run (Task 9's)")
    z.add_argument("--rate-mid", type=float, required=True,
                   help="end-to-end modmults/s of one task on a mid card (RTX 3090 class)")
    z.add_argument("--budget", type=float, default=8.0)
    z.add_argument("--frac", type=float, default=0.60)
    z.add_argument("--task-min", type=float, default=5.0)
    z.add_argument("--batch", type=int, default=int(DEFAULT_BATCH))
    z.add_argument("--timeout", default="120m")
    z.add_argument("--boot-min", type=float, default=10.0)
    z.add_argument("--machines-eff", type=float, default=15.0)
    z.add_argument("--rate-avg", type=float, default=None)
    z.set_defaults(func=_cmd_size)

    ns = ap.parse_args(argv)
    return int(ns.func(ns))


if __name__ == "__main__":
    raise SystemExit(main())
