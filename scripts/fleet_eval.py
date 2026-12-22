#!/usr/bin/env python3
"""Evaluation harness for ``lab sweep --embarrassingly-parallel --optimize`` (Task 10 of the
Vast-fleet plan). NOT part of the ``lab`` package. The method is
``research/18-vast-fleet/eval-protocol.md``; this script is its mechanics.

Three commands:

``pair``  **PAID** (2 x ``--budget`` at most). One pair of runs on the same tasks and budget:

1. Refuse if ``--spent-so-far`` (the ledger's total) + B would exceed ``--money-cap``.
2. Refuse if any rental of an evaluation run survives (each provider's ``instances_for_run``,
   read-only, re-checked over a settle window because Vast keeps listing a destroyed instance
   for a while).
3. Run the **optimised** arm (``--optimize``), ``lab wait`` for it, snapshot its files, and
   record its spend conservatively (the largest readable figure; the whole B when unknown, and
   at least B when its loop died). If its loop died or never ran, the pair is void: stop here,
   before the baseline (R25). If its loop stopped on a local fault (``fleet loop error``, the
   verifier raised or returned a non-bool, a result that could not be verified for 30 min), stop
   here too, exit 5: the run measured the harness, and a baseline would most likely stop the
   same way.
4. Repeat 1-2 (the money check now counts the optimised run's spend).
5. Only then, right before the submit, size the **baseline** by the fixed rule: the
   cheapest-per-hour single-GPU model among the filtered offers right now,
   ``N = max(1, floor(B / (dph_cheapest x T_opt_hours)))``, capped at 20 (and at
   ``--max-machines``), where ``T_opt`` is the optimised run's time to its last verified task.
   Every take of the rule is kept in ``baseline_rule_history``.
6. Run the baseline (a fixed fleet of N x that model), wait, snapshot, record its spend, and
   check once more that nothing of ours survives.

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
stripped; snapshots have URL query strings stripped (not ``lab.redact``, which masks the values of
structured ``*_key`` fields such as ``machine_key``) and never include ``result.json`` (tens of MB
of results per task) or task logs.

Usage (from the repo root)::

    uv run python scripts/fleet_eval.py pair --budget 8 --spent-so-far 21.40 \\
        --tasks 'seeds=0-139;work=137438953472;batch=65536;timeout=120m' \\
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
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from lab.fleet.model import FleetSpec, MachineRecord
from lab.fleet.providers import PROVIDER_NAMES
from lab.fleet.vast import MAX_INET_COST_PER_GB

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

GOAL_REACHED = "goal reached"  # end_reason prefix of a live run its referee ended (lab.fleet.live)
GOAL_NOT_REACHED = "goal not reached"  # ... of one whose every task verified without the goal
#: How ``lab.backends.fleet`` (Task 6a) marks a run whose loop did not record its own verdict.
#: Mirrored because this branch predates it; ``test_dead_loop_markers_match_the_backend`` pins
#: them against the backend once it is importable.
LOOP_DIED = "fleet loop died"  # end_reason of a run whose loop died
LOOP_NEVER_STARTED = "fleet loop never started"  # end_reason prefix: no loop was recorded
#: ``teardown_detail.via`` written only by the backend's dead-loop cleanup: its destroy round, or
#: "none" when the spec was unreadable so nothing could be named.
DEAD_LOOP_VIA_PREFIX = "fleet destroy round"
DEAD_LOOP_VIA_NONE = "none"
#: ``teardown_detail.via`` prefix of a run that ended before any loop ran (nothing was rented).
NOTHING_RENTED_VIA_PREFIX = "none: the fleet loop never started"
#: ``teardown_detail.via`` of a run whose own loop refused to go on after it may have rented
#: (``lab.fleet.loop.LOOP_UNNAMED_VIA``): it cannot name its rentals, so it measured nothing and
#: nothing it saved bounds its spend -- a dead loop. ``test_a_loop_that_cannot_name_its_rentals_
#: voids_its_pair`` pins it against the loop.
LOOP_UNNAMED_VIA = "fleet loop: the run's rentals cannot be named (run `lab reconcile`)"

LAB = ["uv", "run", "lab"]
ARMS = ("optimised", "baseline")

# Files a snapshot keeps. Top-level ones are the run's record; per-task ones are small.
TOP_FILES = ("manifest.json", "fleet_spec.json", "fleet_state.json", "fleet_decisions.jsonl")
TASK_FILES = frozenset({"metrics.jsonl", "verification.json", "gpu.json", "effective_config.json"})
MAX_TASK_FILE_BYTES = 2_000_000

# Decision-log conventions this report reads (Task 8 owns the strings; see eval-protocol.md).
EXPLORE_RE = re.compile(r"explor|opening|spread|unmeasured", re.IGNORECASE)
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
    """``seeds=0-139;work=137438953472;batch=65536;timeout=120m``. ``seeds`` and ``work`` are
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


#: Plausibility bounds for the sizing inputs. Their job is to catch a units slip (modmults/s fed
#: where Gmodmult/s is meant, or $/10^12 where $/Gmodmult is meant), which would otherwise size
#: a run of one task or of hundreds of thousands.
RATE_GPS_RANGE = (0.01, 100.0)  # Gmodmult/s per card; an RTX 3090 is about 0.45
USD_PER_GMOD_RANGE = (1e-6, 1e-1)  # the kernel race measured 1.4e-4 to 2.1e-4
TASK_MIN_RANGE = (2.0, 10.0)  # minutes per task on a mid card (decided)
N_TASKS_RANGE = (20, 2000)


def size_workload(
    *,
    budget: float,
    usd_per_gmodmult: float,
    rate_mid_gps: float,
    frac: float = 0.60,
    task_s: float = 300.0,
    batch: int = int(DEFAULT_BATCH),
    timeout: str = "120m",
    boot_s: float = 600.0,
    machines_eff: float = 15.0,
    rate_avg_gps: float | None = None,
) -> dict[str, Any]:
    """The protocol's sizing formula (eval-protocol.md, "Workload"). **One unit throughout:
    rates in Gmodmult/s and cost in $ per Gmodmult, exactly as ``summarize`` prints them.**

    A task is ``batch`` chains of ``x`` steps, ``x`` the power of two nearest
    ``rate_mid x task_s / batch`` (so ``work`` is an exact multiple of ``batch``); the run is as
    many tasks as make the expected all-in spend ``frac x budget`` at ``usd_per_gmodmult``. Also
    returns the expected spend and a rough wall-clock (boot + work / (machines_eff x rate_avg))
    for the 30-60 min check. Refuses (``ValueError``) inputs outside plausible ranges, a task
    outside 2-10 min at ``rate_mid``, and an implausible task count. Pure."""
    for name, v in (("budget", budget), ("usd_per_gmodmult", usd_per_gmodmult),
                    ("rate_mid_gps", rate_mid_gps), ("frac", frac), ("task_s", task_s),
                    ("machines_eff", machines_eff)):
        if not (math.isfinite(v) and v > 0):
            raise ValueError(f"{name} must be positive (got {v})")
    if batch < 1:
        raise ValueError(f"batch must be at least 1 (got {batch})")
    avg_gps = rate_avg_gps if rate_avg_gps is not None else rate_mid_gps
    for name, v in (("rate_mid_gps", rate_mid_gps), ("rate_avg_gps", avg_gps)):
        if not RATE_GPS_RANGE[0] <= v <= RATE_GPS_RANGE[1]:
            raise ValueError(
                f"{name}={v:g} is outside {RATE_GPS_RANGE} Gmodmult/s: rates are in Gmodmult/s "
                "(summarize's *_gmodmults_per_s; an RTX 3090 is about 0.45), not modmults/s")
    if not USD_PER_GMOD_RANGE[0] <= usd_per_gmodmult <= USD_PER_GMOD_RANGE[1]:
        raise ValueError(
            f"usd_per_gmodmult={usd_per_gmodmult:g} is outside {USD_PER_GMOD_RANGE}: it is $ per "
            "10^9 modmults (summarize's usd_per_gmodmult), not $ per 10^12")
    rate_mid = rate_mid_gps * 1e9
    x = 2 ** max(0, round(math.log2(max(1.0, rate_mid * task_s / batch))))
    work = batch * x
    task_min = work / rate_mid / 60.0
    if not TASK_MIN_RANGE[0] <= task_min <= TASK_MIN_RANGE[1]:
        raise ValueError(f"a task takes {task_min:.2f} min at rate_mid; the protocol wants "
                         f"{TASK_MIN_RANGE[0]:g}-{TASK_MIN_RANGE[1]:g} min (check --task-min)")
    n = max(1, round(frac * budget / usd_per_gmodmult * 1e9 / work))
    if not N_TASKS_RANGE[0] <= n <= N_TASKS_RANGE[1]:
        raise ValueError(f"{n} tasks is implausible (expected {N_TASKS_RANGE[0]}-"
                         f"{N_TASKS_RANGE[1]}); check the units of the inputs")
    total = n * work
    return {
        "tasks": f"seeds=0-{n - 1};work={work};batch={batch};timeout={timeout}",
        "n_tasks": n,
        "x": x,
        "work_per_task": work,
        "total_modmults": float(total),
        "expected_usd": total / 1e9 * usd_per_gmodmult,
        "expected_frac_of_budget": total / 1e9 * usd_per_gmodmult / budget,
        "task_min_at_rate_mid": task_min,
        "est_wall_min": (boot_s + total / (machines_eff * avg_gps * 1e9)) / 60.0,
        "inputs": {"budget": budget, "usd_per_gmodmult": usd_per_gmodmult,
                   "rate_mid_gps": rate_mid_gps, "rate_avg_gps": avg_gps, "frac": frac,
                   "task_s": task_s, "batch": batch, "boot_s": boot_s,
                   "machines_eff": machines_eff},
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


def _survivor_row(inst: Any) -> dict[str, Any]:
    """A listed rental as the report shows it: its provider, id and label, then the fields of
    the provider's own row (``Instance.raw``) the report keeps."""
    raw = inst.raw if isinstance(inst.raw, Mapping) else {}
    return {"provider": inst.provider, "id": inst.instance_id, "label": inst.label,
            **{k: raw[k] for k in _ROW_FIELDS if k in raw and k not in ("id", "label")}}


def check_survivors(
    providers: Any,
    runs: Sequence[tuple[str, str]],
    *,
    sleep: Callable[[float], None],
    settle_delays: Sequence[float] = SETTLE_DELAYS_S,
) -> SurvivorReport:
    """Is any rental of these runs still listed, on any provider? ``providers``: a provider set
    by name (``lab.fleet.providers.ProviderSet``) or one provider. Read-only — it never destroys
    anything. A run whose listing cannot be read on some provider counts against ``ok`` (fail
    closed: an unreadable listing proves nothing). Anything found is re-checked after each of
    ``settle_delays``, because Vast keeps listing a destroyed instance for a while; only what
    is still there at the end survives."""
    clients = (dict(providers) if isinstance(providers, Mapping)
               else {getattr(providers, "name", "vast"): providers})
    todo = list(dict.fromkeys(runs))
    report = SurvivorReport(ok=True, runs=[r for r, _ in todo])
    delays = list(settle_delays)
    while True:
        survivors: dict[str, list[dict[str, Any]]] = {}
        errors: dict[str, str] = {}
        for run_id, project in todo:
            report.checks += 1
            found: list[dict[str, Any]] = []
            for name, provider in clients.items():
                try:
                    found += [_survivor_row(i) for i in provider.instances_for_run(run_id, project)]
                except Exception as e:  # noqa: BLE001 — any listing failure is "cannot tell"
                    where = f"{name}: " if len(clients) > 1 else ""
                    errors[run_id] = safe_text(f"{where}{type(e).__name__}: {e}")
                    break
            else:
                if found:
                    survivors[run_id] = found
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
    """The run's wall-clock and where it came from. Recorded beside ``T_opt``, and ``T_opt``'s
    fallback only when no task was verified (see :func:`t_opt_of`)."""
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


# A decision target naming a provider-prefixed (str) id: an offer or instance of a provider
# other than Vast, whose ids are never Vast's ints.
_STR_ID_TARGET = re.compile(
    rf"(?:instance )?(?:{'|'.join(p for p in PROVIDER_NAMES if p != 'vast')}):")


def _machine_for_target(target: Any, machines: dict[str, dict[str, Any]]) -> str | None:
    """The machine a decision's ``target`` names: a machine key (``m03``), or else an offer or
    instance id — a rent may be logged before its key exists (the loop owns that choice). A
    provider-prefixed (str) id is matched whole, never by the digits inside it; Vast's int ids
    by the number in the target (``instance 123``)."""
    if target is None:
        return None
    t = str(target)
    if t in machines:
        return t
    if re.fullmatch(r"m\d+", t):
        return None  # a key with no machine: a rent the provider never created
    for k, m in machines.items():
        if any(isinstance(i, str) and i in (t, t.removeprefix("instance "))
               for i in (m.get("offer_id"), m.get("instance_id"))):
            return k
    if _STR_ID_TARGET.match(t):
        return None  # a str id no machine holds: its digits name no Vast id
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

    # Spend has one definition (R13): the decision core's ``MachineRecord.spent_usd`` -- the
    # billed $/h, or the offer's x 1.10 while unseen (R39), x time rented, plus the run's
    # billing tail once ended (R10, R37) -- never a re-derivation here. A live machine counts to
    # the run's end. A record that does not validate has no spend (named in ``problems``).
    tail_s = _num(spec.get("billing_tail_s"))
    if tail_s is None:
        tail_s = float(FleetSpec.model_fields["billing_tail_s"].default)
    records: dict[str, MachineRecord | None] = {}
    for k, m in machines.items():
        try:
            records[k] = MachineRecord.model_validate(m)
        except ValueError as e:
            records[k] = None
            problems.append(f"machine {k}'s record is unreadable, so its spend is unknown: "
                            f"{safe_text(e, 200)}")

    def m_dph(m: dict[str, Any]) -> float | None:
        rec = records.get(str(m.get("key")))
        if rec is not None:
            return rec.dph
        billed = _num(m.get("billed_dph"))
        return billed if billed is not None else _num(m.get("offer_dph"))

    def m_spend(k: str, m: dict[str, Any]) -> float | None:
        rec = records.get(k)
        return rec.spent_usd(m_end(m), billing_tail_s=tail_s) if rec is not None else None

    for k, m in machines.items():
        if m.get("ended_at") is None and t_end is not None:
            problems.append(f"machine {k} has no ended_at; counted to the run's end")
    spend_by_machine = {k: m_spend(k, m) for k, m in machines.items()}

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

    # A readable state with no machines sums to $0 here. That is a true $0 only if the loop lived
    # to save its last state: a loop that saved, rented and died leaves a state that undercounts
    # by any amount, so conservative_spend counts a dead loop's run as its whole budget.
    spent_state = (sum(v for v in spend_by_machine.values() if v is not None)
                   if have_state else None)
    spent_manifest = _num(fleet.get("spent_usd"))
    known_spend = [v for v in (spent_manifest, spent_state) if v is not None]
    # The headline is the larger: the manifest's 0.0 may be FleetRuntime's default, and the loop
    # may price at the highest billed $/h it saw.
    spent = max(known_spend) if known_spend else None
    spent_source = (
        "max(manifest.fleet.spent_usd, fleet_state)" if len(known_spend) == 2
        else "manifest.fleet.spent_usd" if spent_manifest is not None
        else "fleet_state machines" if spent_state is not None else "unknown")
    if (spent_manifest is not None and spent_state is not None
            and abs(spent_manifest - spent_state)
            > max(0.01, 0.02 * max(spent_manifest, spent_state))):
        problems.append(f"spend disagrees: manifest.fleet.spent_usd ${spent_manifest:.4f} vs "
                        f"fleet_state ${spent_state:.4f} (the headline uses the larger)")
    failure = loop_failure(rf)
    if failure is not None:
        problems.append(f"the run {failure['why']}: its pair is void"
                        + ("; its spend figures may undercount" if failure["kind"] == "died"
                           else ""))

    ends = [a["end"] for a in accepted.values() if a["end"] is not None]
    t_last = max(ends) if ends else None
    t_last_s = (t_last - t_start).total_seconds() if t_last and t_start else None
    wall_s = (t_end - t_start).total_seconds() if t_end and t_start else None
    # A live run ends on the referee's goal (spec 3.6): "goal reached: ..." is a completed run
    # (the tasks it did not need stay unverified, by design), "goal not reached: ..." is a
    # failed one even though every task verified. Everything else: all tasks verified.
    end_text = str(man.get("end_reason") or "")
    goal = ("reached" if end_text.startswith(GOAL_REACHED)
            else "not_reached" if end_text.startswith(GOAL_NOT_REACHED) else None)
    complete = (goal == "reached" if goal is not None
                else bool(tasks_total) and tasks_verified == tasks_total)

    gmod = cycles / 1e9 if cycles else None
    usd_per_gmod = spent / gmod if spent is not None and gmod else None
    avg_rate = gmod / t_last_s if gmod and t_last_s else None

    # -- dead launches: rented, ended, never became ready
    dead = [k for k, m in machines.items() if m.get("ready_at") is None
            and (m.get("ended_at") is not None or m.get("phase") == "ended")]

    def dead_launch_destroy(d: dict[str, Any]) -> bool:
        """A Destroy line for a dead launch, by its structured flags -- never its reason, which
        may quote anything (run 1's m05 destroy quoted an upgrade's "dead launches p=0.28"):
        ``dead_launch`` (lab.fleet.loop, Task 13), else for an older line its ``strike`` on a
        machine the state shows never became ready (a struck wrong answer or silent worker
        came from a box that was)."""
        nums = _dict(d.get("numbers"))
        flag = _num(nums.get("dead_launch"))
        if flag is not None:
            return flag > 0
        target = _machine_for_target(d.get("target"), machines)
        mrec = machines.get(target) if target is not None else None
        return bool((_num(nums.get("strike")) or 0) > 0 and mrec is not None
                    and mrec.get("ready_at") is None)

    dead_launches = {
        "count": len(dead),
        "usd": sum(spend_by_machine.get(k) or 0.0 for k in dead),
        "machines": dead,
        "destroy_decisions_dead_launch": sum(
            1 for d in rf.decisions if d.get("kind") == "destroy" and dead_launch_destroy(d)),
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
    all_rates = [r for e in models.values() for r in e["_rates"]]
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

    # -- the end of the run (Task 13): backups, superseded attempts, held tasks and the tail --
    # from the moment the last task was first handed out to the run's end (and to its last
    # verified task)
    firsts: dict[str, datetime] = {}
    backups_state, backup_field, superseded = 0, False, 0
    for tid, t in tstate.items():
        atts = [a for a in t.get("attempts") or [] if isinstance(a, dict)]
        starts = [st for a in atts if (st := _ts(a.get("started_at"))) is not None]
        if starts:
            firsts[tid] = min(starts)
        backups_state += sum(1 for a in atts if a.get("backup") is True)
        backup_field = backup_field or any("backup" in a for a in atts)
        superseded += sum(1 for a in atts if a.get("outcome") == "superseded")
    backup_lines = sum(1 for d in rf.decisions if d.get("kind") == "assign"
                       and (_num(_dict(d.get("numbers")).get("backup")) or 0) > 0)
    held = [x for d in rf.decisions if d.get("kind") == "release"
            and (x := _num(_dict(d.get("numbers")).get("held_tasks"))) is not None]
    last_task = max(firsts, key=lambda k: (firsts[k], k)) if firsts else None
    last_first = firsts[last_task] if last_task is not None else None
    tail = {
        # the state says which attempts were backups; a state from before Task 13 cannot, so
        # then the assign lines' ``backup`` number counts them
        "backups": backups_state if backup_field else backup_lines,
        "superseded": superseded if have_state else None,
        "held_releases": len(held),
        "held_tasks_max": int(max(held)) if held else 0,
        "last_task": last_task,
        "last_first_assigned_s": (last_first - t_start).total_seconds()
        if last_first and t_start else None,
        "tail_s": (t_end - last_first).total_seconds() if last_first and t_end else None,
        "tail_to_last_verified_s": (t_last - last_first).total_seconds()
        if last_first and t_last else None,
    }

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
        "goal": goal,
        "started_at": iso(t_start) if t_start else None,
        "wall_s": wall_s,
        "t_last_verified_s": t_last_s,
        "spent_usd": spent,
        "spent_source": spent_source,
        "spent_manifest_usd": spent_manifest,
        "loop_failure": failure,
        "spent_state_usd": spent_state,
        "committed_usd": _num(fleet.get("committed_usd")),
        "over_budget": (spent > budget + 1e-9) if spent is not None and budget else None,
        "cycles_verified": cycles,
        "usd_per_gmodmult": usd_per_gmod,
        "avg_gmodmults_per_s": avg_rate,
        # Per-task end-to-end rates over every verified task (all models): the protocol's r_avg.
        "task_rate_mean_gmodmults_per_s": (statistics.fmean(all_rates) / 1e9
                                           if all_rates else None),
        "task_rate_median_gmodmults_per_s": (statistics.median(all_rates) / 1e9
                                             if all_rates else None),
        "dead_launches": dead_launches,
        "tail": tail,
        "gpu_models": models,
        "answers": answers,
        "rate_series": series,
        "optimiser": optimiser,
        "missing": list(rf.missing),
        "problems": problems,
    }


def t_opt_of(rf: RunFiles) -> dict[str, Any]:
    """``T_opt`` for the baseline rule: the optimised run's **time to its last verified task**
    (the method's "time the paired optimised run took"). The wall-clock is recorded beside it and
    used only when no task was verified, with that named in ``t_opt_source``."""
    s = summarize_run(rf)
    wall, wall_src = run_wall_s(rf)
    out: dict[str, Any] = {
        "t_last_verified_s": s["t_last_verified_s"], "wall_s": wall, "wall_source": wall_src,
        "opt_complete": s["complete"], "opt_tasks_verified": s["tasks_verified"],
        "opt_tasks_total": s["tasks_total"],
    }
    t_last = s["t_last_verified_s"]
    if t_last is not None and t_last > 0:
        out.update(t_opt_s=t_last, t_opt_source="time to the last verified task")
    elif wall is not None and wall > 0:
        out.update(t_opt_s=wall,
                   t_opt_source=f"FALLBACK wall-clock ({wall_src}): no verified task to time")
    else:
        out.update(t_opt_s=None, t_opt_source="unreadable (no verified task and no wall-clock)")
    if not s["complete"]:
        out["t_opt_note"] = (f"the optimised run was incomplete ({s['tasks_verified']}/"
                             f"{s['tasks_total']} verified)")
    return out


def loop_failure(rf: RunFiles) -> dict[str, str] | None:
    """Whether the run's fleet loop failed to record its own verdict, as ``{"kind", "why"}``:

    * ``died``: ``end_reason`` (or ``fleet.stopped_reason``) is :data:`LOOP_DIED`, or the
      teardown was the backend's dead-loop cleanup (``teardown_detail.via`` is its destroy round,
      or ``"none"``), or the loop ended unable to name what it may have rented
      (:data:`LOOP_UNNAMED_VIA`). Everything the loop last saved may undercount, by any amount.
    * ``never_started``: the run ended before any loop ran (nothing was rented).

    Either way the run measured nothing, so its pair is void (R25). ``None`` otherwise."""
    man = _dict(rf.manifest)
    reasons = [str(man.get("end_reason") or ""),
               str(_dict(man.get("fleet")).get("stopped_reason") or "")]
    via = str(_dict(man.get("teardown_detail")).get("via") or "")
    if any(r.startswith(LOOP_DIED) for r in reasons):
        return {"kind": "died", "why": f"ended because its fleet loop died ({LOOP_DIED!r})"}
    if via.startswith(DEAD_LOOP_VIA_PREFIX) or via == DEAD_LOOP_VIA_NONE:
        return {"kind": "died", "why": (f"was torn down by the backend's dead-loop cleanup "
                                        f"(end_reason {reasons[0]!r}, via {via!r})")}
    if via == LOOP_UNNAMED_VIA:
        return {"kind": "died", "why": (f"ended with rentals its loop cannot name (end_reason "
                                        f"{reasons[0]!r}, via {via!r})")}
    if (any(r.startswith(LOOP_NEVER_STARTED) for r in reasons)
            or via.startswith(NOTHING_RENTED_VIA_PREFIX)):
        return {"kind": "never_started",
                "why": f"ended before its fleet loop ran (end_reason {reasons[0]!r})"}
    return None


#: What the loop's ``end_reason`` leads with when it stopped for a fault on *this* side: its own
#: repeated tick error, or the verifier (raised, or answered with something not a bool); plus a
#: result whose check never finished (:data:`_UNVERIFIABLE`). The strings are
#: ``lab.fleet.loop``'s; final review minor 17.
LOCAL_FAULT_PREFIXES = ("fleet loop error", "verifier raised", "verifier returned")
_UNVERIFIABLE = re.compile(r"^result of \S+ attempt \d+ could not be verified for ")


def local_fault(rf: RunFiles) -> str | None:
    """The ``end_reason`` of a run its loop stopped for a fault on this side, else ``None``.
    Such a run measured the harness, not the optimiser, and a baseline bought after it would
    most likely stop the same way: :func:`run_pair` stops before buying one."""
    man = _dict(rf.manifest)
    for r in (str(man.get("end_reason") or ""),
              str(_dict(man.get("fleet")).get("stopped_reason") or "")):
        if r.startswith(LOCAL_FAULT_PREFIXES) or _UNVERIFIABLE.match(r):
            return r
    return None


def conservative_spend(rf: RunFiles, budget: float) -> tuple[float, str]:
    """What a finished run is counted as having spent, for the money gate and ``pair.json``:
    the largest of the manifest's ``spent_usd`` and ``committed_usd`` and the state-derived
    spend. The whole ``budget`` instead when none is readable, when the only evidence is a
    manifest $0 (``FleetRuntime.spent_usd`` defaults to 0.0 and is written at submit) with no
    ``fleet_state.json`` to confirm it, or when only the state is readable and has unpriced
    machines. ``max(evidence, budget)`` when the run's loop died (:func:`loop_failure`): its last
    saved state may predate rentals, so no figure in its files is an upper bound."""
    fleet = _dict(_dict(rf.manifest).get("fleet"))
    s = summarize_run(rf, budget_usd=budget)
    known = {k: v for k, v in (("manifest.fleet.spent_usd", _num(fleet.get("spent_usd"))),
                               ("manifest.fleet.committed_usd", _num(fleet.get("committed_usd"))),
                               ("fleet_state", s["spent_state_usd"])) if v is not None}
    died = loop_failure(rf)
    if died is not None and died["kind"] == "died":
        ev = max(known.values(), default=None)
        return max(ev or 0.0, budget), (
            f"the run's loop died, so its saved spend (${ev:.2f}) may undercount: counted as "
            f"max(evidence, budget)" if ev is not None else
            "the run's loop died and no spend is readable: counted as the full budget")
    if not known:
        return budget, "unreadable: counted as the full budget"
    unpriced = sum(_int(e.get("machines_unpriced")) or 0 for e in s["gpu_models"].values())
    if set(known) == {"fleet_state"} and unpriced:
        return budget, (f"only fleet_state is readable and {unpriced} machine(s) in it have no "
                        "price, so its sum is a lower bound: counted as the full budget")
    name = max(known, key=lambda k: known[k])
    value = known[name]
    if value <= 0 and rf.state is None:
        return budget, ("the manifest says $0, which may be its default, and there is no "
                        "fleet_state.json to confirm it: counted as the full budget")
    return value, f"max of {', '.join(sorted(known))} = {name}"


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


TaskKey = tuple[tuple[str, ...], int, float]


def workload_task_keys(workload: Workload) -> list[TaskKey]:
    """The tasks ``lab sweep`` builds from this workload, as (sorted overrides, seed, cycles):
    one per (grid cell, seed), overrides the cell's ``key=value`` items, cycles its ``work``
    (``lab.core``'s fleet task builder). Sorted, so it compares as a multiset."""
    seeds = parse_seeds(workload.seeds)
    return sorted((tuple(sorted(f"{k}={v}" for k, v in cell.items())), seed,
                   float(cell[WORK_KEY])) for cell in workload.cells() for seed in seeds)


def spec_task_keys(spec: dict[str, Any]) -> list[TaskKey] | None:
    """A ``fleet_spec.json``'s tasks in the form of :func:`workload_task_keys`; ``None`` if
    their shape is unreadable."""
    out: list[TaskKey] = []
    for t in spec.get("tasks") or []:
        ov, seed, cycles = _dict(t).get("overrides"), _int(_dict(t).get("seed")), _num(
            _dict(t).get("cycles"))
        if not isinstance(ov, list) or seed is None or cycles is None:
            return None
        out.append((tuple(sorted(str(o) for o in ov)), seed, cycles))
    return sorted(out)


def adopt_mismatch(rf: RunFiles | None, *, arm: str, budget: float,
                   workload: Workload) -> str | None:
    """Why the run ``rf`` cannot be this pair's ``arm``, or ``None`` if its spec matches: the
    mode (optimise for the optimised arm, fixed for the baseline), the budget and the tasks."""
    spec = rf.spec if rf is not None else None
    if spec is None:
        return ("its fleet_spec.json cannot be read (no runs/<id>/ and no snapshot), so it "
                "cannot be shown to be this pair's run")
    bad: list[str] = []
    want = "optimize" if arm == "optimised" else "fixed"
    if spec.get("mode") != want:
        bad.append(f"its mode is {spec.get('mode')!r}, not {want!r}")
    b = _num(spec.get("budget_usd"))
    if b is None or abs(b - budget) > 1e-9:
        bad.append(f"its budget is {spec.get('budget_usd')!r}, not {budget:g}")
    if spec_task_keys(spec) != workload_task_keys(workload):
        bad.append("its tasks are not this pair's --tasks")
    return "; ".join(bad) or None


def _adopt_msg(arm: str, why: str) -> str:
    return (f"refused: {why}, so it may have created a paid run that nothing tracks. Find it with "
            f"`uv run lab list` and pass --{arm}-run-id <id> to adopt it (or delete the {arm} "
            "entry from pair.json if `lab list` shows none)")


def run_pair(
    opts: PairOptions,
    *,
    runner: Runner,
    vast: Any,
    sleep: Callable[[float], None],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[int, dict[str, Any]]:
    """One optimised run then its baseline. Returns ``(exit code, pair record)``; the record is
    also ``<out>/pair.json``, rewritten after every step.

    Before each submit, in this order: a run whose submit began but whose id was never recorded
    refuses (it may exist and bill); the money gate; the survivor gate; only then the arm is
    prepared — for the baseline that is where the rule is taken, so it is never staler than the
    gates' settle time, and a resume that has no baseline run yet takes it again (every take is
    kept in ``baseline_rule_history``)."""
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

    def refuse_usage(msg: str) -> tuple[int, dict[str, Any]]:
        say(f"refused: {msg}")
        return EXIT_USAGE, {**rec, "status": f"refused: {msg}"}  # pair.json left untouched

    # -- a resume must be the same pair
    for key, want in (("budget_usd", opts.budget), ("workload", opts.workload_spec),
                      ("max_machines", opts.max_machines)):
        if rec.get(key) not in (None, want):
            return refuse_usage(f"{path} was started with {key}={rec.get(key)!r}, not {want!r}; "
                                "use a new --out for a different pair")
    adopts = {"optimised": opts.optimised_run_id, "baseline": opts.baseline_run_id}
    ids = {arm: adopts[arm] or _dict(rec.get(arm)).get("run_id") for arm in ARMS}
    if ids["optimised"] and ids["optimised"] == ids["baseline"]:
        return refuse_usage(f"run {ids['optimised']} cannot be both arms of the pair")
    elsewhere = {i: pj.parent.name for pj in sorted(eval_dir.glob("*/pair.json"))
                 if pj.resolve() != path.resolve()
                 for i in (_dict(_dict(_load_obj(pj)).get(arm)).get("run_id") for arm in ARMS)
                 if isinstance(i, str)}
    for arm, adopt in adopts.items():
        if not adopt:
            continue
        recorded = _dict(rec.get(arm)).get("run_id")
        if recorded and adopt != recorded:
            return refuse_usage(f"--{arm}-run-id {adopt} differs from the recorded {arm} run "
                                f"{recorded}")
        if adopt == recorded:
            continue  # validated when it was adopted or submitted
        if adopt in elsewhere:
            return refuse_usage(f"--{arm}-run-id {adopt} is already a run of "
                                f"{elsewhere[adopt]}")
        d = _run_dir_for(adopt, opts, eval_dir)
        why = adopt_mismatch(load_run(d) if d is not None else None, arm=arm,
                             budget=opts.budget, workload=opts.workload)
        if why:
            return refuse_usage(f"--{arm}-run-id {adopt} is not this pair's {arm} run: {why}")
    opt_known = opts.optimised_run_id or _dict(rec.get("optimised")).get("run_id")
    if isinstance(opt_known, str):
        d = _run_dir_for(opt_known, opts, eval_dir)
        if d is None and (out / "optimised" / "fleet_spec.json").is_file():
            d = out / "optimised"
        opt_spec = (_load_obj(d / "fleet_spec.json") if d is not None else None) or {}
        ran_with = _int(opt_spec.get("max_machines"))
        if ran_with is not None and ran_with != opts.max_machines:
            return refuse_usage(f"the optimised run {opt_known} ran with --max-machines "
                                f"{ran_with}; its baseline must use the same, not "
                                f"{opts.max_machines}")

    rec.update(pair=out.name, budget_usd=opts.budget, workload=opts.workload_spec,
               money_cap_usd=opts.money_cap, spent_so_far_usd=opts.spent_so_far,
               max_machines=opts.max_machines)
    for arm, adopt in (("optimised", opts.optimised_run_id), ("baseline", opts.baseline_run_id)):
        a = rec.setdefault(arm, {})
        if adopt and not a.get("run_id"):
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

    def arm_files(arm: str, run_id: str) -> RunFiles:
        snap = out / arm
        return load_run(snap if (snap / "manifest.json").is_file() else opts.runs_dir / run_id)

    Prepared = list[str] | tuple[int, str]

    def run_arm(arm: str, committed: float, prepare: Callable[[], Prepared]) -> int | None:
        a = rec[arm]
        if not a.get("run_id"):
            if a.get("submitting_at"):
                stop(EXIT_RUN, _adopt_msg(
                    arm, f"the {arm} submit started at {a['submitting_at']} never recorded "
                         "its run id"))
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
            prepared = prepare()  # after both gates: nothing below waits before the submit
            if isinstance(prepared, tuple):
                stop(*prepared)
                return prepared[0]
            a.update(command=prepared, submitting_at=iso(now()))
            save()
            rc, stdout = runner(prepared)
            run_id = parse_run_id(stdout)  # whatever the exit code: an id is a run to track
            a["sweep_exit"] = rc
            if run_id is None:
                a["sweep_output"] = safe_text(stdout, limit=2000)
                if rc < 0:
                    # Killed by a signal: lab may have spawned the detached loop already.
                    stop(EXIT_RUN, _adopt_msg(arm, f"the {arm} sweep was killed by signal "
                                                   f"{-rc} before it printed a run id"))
                    return EXIT_RUN
                if rc > 0:
                    # A sweep that exits non-zero rents nothing (Task 6a: only the loop rents,
                    # and a failed submit never starts one), so naming no run, it is safe to
                    # retry.
                    a.pop("submitting_at", None)
                    stop(EXIT_RUN, (f"the {arm} sweep exited {rc} without a run id (nothing was "
                                    "created); see sweep_output, then re-run to retry"))
                    return EXIT_RUN
                # Exit 0 means lab created a run; we just could not read which. Never retry.
                stop(EXIT_RUN, _adopt_msg(arm, f"the {arm} sweep exited 0 but its output named "
                                               "no run id we could read"))
                return EXIT_RUN
            a.update(run_id=run_id, submitted_at=iso(now()))
            a.pop("submitting_at", None)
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
        spent, spent_src = conservative_spend(arm_files(arm, run_id), opts.budget)
        a.update(spent_usd=spent, spent_source=spent_src)
        save()
        return None

    # -- optimised arm
    code = run_arm("optimised", 0.0, lambda: sweep_cmd(
        opts.workload, budget=opts.budget, max_machines=opts.max_machines, optimize=True))
    if code is not None:
        return code, rec
    opt_id = str(rec["optimised"]["run_id"])
    opt_spent = float(rec["optimised"]["spent_usd"])
    void = loop_failure(arm_files("optimised", opt_id))
    if void is not None:
        # R25: the pair is void; spending up to B on its baseline would buy nothing.
        rec["void"] = {"arm": "optimised", "run_id": opt_id, **void, "at": iso(now())}
        return stop(EXIT_RUN, (
            f"void: the optimised run {opt_id} {void['why']}. The pair is kept as it is and must "
            "be re-run in a new --out (eval-protocol.md, \"Pairs are never dropped\"); no "
            f"baseline is started for it. Its spend is counted as ${opt_spent:.2f}. The next "
            "pair's survivor gate checks its rentals (`fleet_eval.py survivors` checks now)"))
    fault = local_fault(arm_files("optimised", opt_id))
    if fault is not None:
        # Final review minor 17: the loop stopped for a fault on this side, so the run measured
        # the harness; a baseline bought now would most likely stop the same way.
        rec["local_fault"] = {"arm": "optimised", "run_id": opt_id, "end_reason": fault,
                              "at": iso(now())}
        return stop(EXIT_RUN, (
            f"stopped: the optimised run {opt_id} ended on a local fault ({fault!r}), so no "
            "baseline is bought for it. Fix the fault (`fleet_loop.log` in its run directory "
            "has the trace) and run the pair again in a new --out. Its spend is counted as "
            f"${opt_spent:.2f}"))

    def take_rule() -> Prepared:
        """The baseline rule, taken now: right before the submit, after both gates."""
        history = rec.setdefault("baseline_rule_history", [])
        n = len(history) + 1
        why = "first take" if n == 1 else (
            "re-take: the baseline had not been submitted when the pair resumed")
        opt_files = arm_files("optimised", opt_id)
        t = t_opt_of(opt_files)
        if t["t_opt_s"] is None:
            msg = f"cannot size the baseline: the optimised run's T_opt is {t['t_opt_source']}"
            history.append({"take": n, "at": iso(now()), "why": why, "failed": msg})
            return EXIT_RUN, msg
        disk = opts.disk_gb or _int(_dict(opt_files.spec).get("disk_gb")) or DEFAULT_DISK_GB
        try:
            offers = vast.search(gpu_names=None, disk_gb=disk, min_cuda=opts.min_cuda)
            plan = baseline_rule(offers, budget_usd=opts.budget,
                                 t_opt_hours=t["t_opt_s"] / 3600.0,
                                 cap=min(BASELINE_CAP, opts.max_machines))  # R22
        except Exception as e:  # noqa: BLE001 — a failed search or no usable offer
            msg = (f"cannot size the baseline ({safe_text(e)}); re-run to retry — the rule is "
                   "taken again right before the submit")
            history.append({"take": n, "at": iso(now()), "why": why, "failed": msg})
            return EXIT_RUN, msg
        take = {
            **plan.as_dict(), **t, "take": n, "why": why, "searched_at": iso(now()),
            "disk_gb": disk, "min_cuda": opts.min_cuda,
            "offer_filters": "VastFleet.search: num_gpus=1, reliability>=0.95, rentable, "
                             f"disk>={disk} GB, inet_up<={MAX_INET_COST_PER_GB} $/GB, "
                             f"inet_down<={MAX_INET_COST_PER_GB} $/GB, cuda>={opts.min_cuda}",
        }
        history.append(take)
        rec["baseline_rule"] = take
        rec["baseline"]["rule_take"] = n
        save()
        say(f"baseline (take {n}): {plan.machines} x {plan.gpu_name} at "
            f"${plan.dph_cheapest:.4f}/h (raw {plan.machines_raw}"
            f"{', capped' if plan.capped else ''}; T_opt {t['t_opt_s'] / 60:.1f} min from "
            f"{t['t_opt_source']})")
        return sweep_cmd(opts.workload, budget=opts.budget, max_machines=opts.max_machines,
                         optimize=False, accelerators=plan.gpu_name.replace(" ", "_"),
                         machines=plan.machines)

    # -- baseline arm
    code = run_arm("baseline", opt_spent, take_rule)
    if code is not None:
        return code, rec
    rec["total_spent_usd"] = opt_spent + float(rec["baseline"]["spent_usd"])
    base_id = str(rec["baseline"]["run_id"])
    base_void = loop_failure(arm_files("baseline", base_id))
    if base_void is not None:
        rec["void"] = {"arm": "baseline", "run_id": base_id, **base_void, "at": iso(now())}
    save()

    rep = survivors_ok()
    if not rep.ok:
        return stop(EXIT_SURVIVOR, (
            "both runs ended but a rental of ours survives or the listing could not be read: "
            f"{sorted(rep.survivors) or sorted(rep.errors)}"))
    if base_void is not None:
        return stop(EXIT_RUN, (
            f"void: the baseline run {base_id} {base_void['why']}. The pair is kept as it is and "
            "must be re-run in a new --out (eval-protocol.md, \"Pairs are never dropped\")"))
    return stop(EXIT_OK, "complete")


# ----------------------------------------------------------------------------- report


def _ratio(a: float | None, b: float | None) -> float | None:
    return a / b if a is not None and b else None


def _vfrac(s: dict[str, Any]) -> float | None:
    v, t = s.get("tasks_verified"), s.get("tasks_total")
    return v / t if isinstance(v, int) and isinstance(t, int) and t > 0 else None


def compare(opt: dict[str, Any] | None, base: dict[str, Any] | None) -> dict[str, Any]:
    """One pair's verdict and ratios. Time, $/Gmodmult and spend are baseline / optimised;
    throughput and verified fraction are optimised / baseline; every ratio > 1 means the
    optimiser did better (for spend: spent less).

    ``winner`` and ``outcome``: both arms complete → the faster by time to the last verified
    task; exactly one complete → that arm; neither → the larger verified fraction."""
    empty: dict[str, Any] = {k: None for k in RATIO_KEYS}
    if opt is None or base is None:
        return {**empty, "winner": None, "outcome": "an arm is missing", "time_note": ""}
    v_opt, v_base = _vfrac(opt), _vfrac(base)
    vf_ratio = _ratio(v_opt, v_base)
    frac = (f"optimised {opt['tasks_verified']}/{opt['tasks_total']}, baseline "
            f"{base['tasks_verified']}/{base['tasks_total']} verified")
    time_ratio = None
    note = ""

    def by(r: float | None) -> str | None:
        return None if r is None else "optimised" if r > 1 else "baseline" if r < 1 else "tie"

    if opt["complete"] and base["complete"]:
        time_ratio = _ratio(base["t_last_verified_s"], opt["t_last_verified_s"])
        winner = by(time_ratio)
        outcome = (f"both complete; time ratio {_f(time_ratio)}" if time_ratio is not None
                   else "both complete; time to the last verified task unreadable")
    elif opt["complete"] != base["complete"]:
        winner = "optimised" if opt["complete"] else "baseline"
        outcome = f"only the {winner} arm verified every task ({frac})"
        note = "incomplete: time to the last verified task is not comparable"
    else:
        # Decided on the fractions themselves: the ratio is for display and is empty when the
        # baseline verified nothing.
        winner = (None if v_opt is None or v_base is None else "optimised" if v_opt > v_base
                  else "baseline" if v_opt < v_base else "tie")
        outcome = (f"neither complete ({frac}); verified-fraction ratio {_f(vf_ratio)}")
        note = "incomplete: time to the last verified task is not comparable"
    return {
        "time_ratio": time_ratio,
        "usd_per_gmodmult_ratio": _ratio(base["usd_per_gmodmult"], opt["usd_per_gmodmult"]),
        "throughput_ratio": _ratio(opt["avg_gmodmults_per_s"], base["avg_gmodmults_per_s"]),
        "spend_ratio": _ratio(base["spent_usd"], opt["spent_usd"]),
        "verified_fraction_ratio": vf_ratio,
        "winner": winner,
        "outcome": outcome,
        "time_note": note,
    }


RATIO_KEYS = ("time_ratio", "usd_per_gmodmult_ratio", "throughput_ratio", "spend_ratio",
              "verified_fraction_ratio")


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
                                 "baseline_rule": rec.get("baseline_rule"),
                                 "baseline_rule_takes": len(rec.get("baseline_rule_history")
                                                            or ([1] if rec.get("baseline_rule")
                                                                else [])),
                                 "missing": []}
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
        voids = [f"{arm}: {s['loop_failure']['why']}" for arm in ARMS
                 if (s := entry[arm]) is not None and s.get("loop_failure")]
        if voids:  # R25: a run that measured nothing voids its pair; never counted as a win
            # ... nor in the spread (final review I-C): it has no ratios to give.
            entry["comparison"].update(dict.fromkeys(RATIO_KEYS), winner="void", outcome=(
                "VOID, re-run in a new pair (" + "; ".join(voids) + ")"))
        pairs.append(entry)
    valid = [p for p in pairs if p["comparison"]["winner"] != "void"]
    spread = {k: _spread([p["comparison"][k] for p in valid]) for k in RATIO_KEYS}
    winners = dict(Counter(p["comparison"]["winner"] or "undecided" for p in pairs))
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
            "spread": spread, "winners": winners, "by_model": by_model}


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


def _rule_text(r: dict[str, Any], takes: int) -> str:
    """The baseline rule as the reader needs it: N x model at $/h, the raw N and whether the cap
    bound, the model's supply against N, T_opt and its source, and how many takes there were."""
    if not r:
        return "–"
    n, raw, offers = _int(r.get("machines")), _int(r.get("machines_raw")), _int(r.get(
        "offers_of_model"))
    parts = [f"{n} x {r.get('gpu_name')} @ ${_f(_num(r.get('dph_cheapest')), 4)}/h",
             f"raw {_f(raw)}" + (", capped" if r.get("capped") else "")]
    if offers is not None:
        parts.append(f"{offers} offer(s) of the model" + (
            f" < N={n}" if n is not None and offers < n else ""))
    src = str(r.get("t_opt_source") or "")
    parts.append(f"T_opt {_m(_num(r.get('t_opt_s')))} min"
                 + (" (wall-clock fallback)" if src.startswith("FALLBACK") else ""))
    if r.get("t_opt_note"):
        parts.append(str(r["t_opt_note"]))
    if takes > 1:
        parts.append(f"{takes} takes (see baseline_rule_history)")
    return "; ".join(parts)


def _table(head: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return out


def render_markdown(rep: dict[str, Any]) -> str:
    L: list[str] = [f"# Fleet evaluation summary (generated {rep['generated_at']})", "",
                    "Ratios: time, $/Gmodmult and spend are baseline / optimised; throughput "
                    "and verified fraction are optimised / baseline. Every ratio > 1 means the "
                    "optimiser did better (for spend: it spent less). $/Gmodmult = spend / "
                    "(verified modmults / 10^9); $/10^12 = $/Gmodmult x 1000.", ""]
    runs = [(p, arm, p[arm]) for p in rep["pairs"] for arm in ARMS if p[arm] is not None]

    L += ["## Per run", ""]
    L += _table(
        ["pair", "arm", "run", "status", "GPU models (machines)", "verified/total",
         "t last verified (min)", "wall (min)", "spent $ (manifest / state)", "$/Gmodmult",
         "$/10^12",
         "avg Gmodmult/s", "dead launches", "answers checked", "teardown"],
        [[p["name"], arm, str(s["run_id"]), _f(s["status"]),
          ", ".join(f"{k} ({v['machines']})" for k, v in s["gpu_models"].items()) or "–",
          f"{_f(s['tasks_verified'])}/{_f(s['tasks_total'])}", _m(s["t_last_verified_s"]),
          _m(s["wall_s"]),
          f"{_f(s['spent_usd'], 3)} ({_f(s['spent_manifest_usd'], 3)} / "
          f"{_f(s['spent_state_usd'], 3)})", _f(s["usd_per_gmodmult"], 6),
          _t(s["usd_per_gmodmult"]), _f(s["avg_gmodmults_per_s"], 2),
          f"{s['dead_launches']['count']} (${s['dead_launches']['usd']:.3f})",
          _f(s["answers"]["all_checked"]), _f(s["teardown_status"])]
         for p, arm, s in runs])

    L += ["", "## Pairs", ""]
    rows = []
    for p in rep["pairs"]:
        c = p["comparison"]
        rows.append([p["name"], _f(c["winner"]), c["outcome"], _f(c["time_ratio"]),
                     _f(c["usd_per_gmodmult_ratio"]), _f(c["throughput_ratio"]),
                     _f(c["spend_ratio"]), _f(c["verified_fraction_ratio"]),
                     _rule_text(_dict(p["baseline_rule"]), p["baseline_rule_takes"]),
                     "; ".join(p["missing"]) or ""])
    L += _table(["pair", "winner", "outcome", "time ratio", "$/Gmodmult ratio",
                 "throughput ratio", "spend ratio", "verified-fraction ratio", "baseline rule",
                 "missing"], rows)
    if rep.get("winners"):
        L += ["", "Winners across pairs: " + ", ".join(
            f"{k} {v}" for k, v in sorted(rep["winners"].items())) + "."]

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

    L += ["## The tail", ""]
    rows = []
    for p, arm, s in runs:
        t = s.get("tail") or {}
        rows.append([p["name"], arm, str(t.get("last_task") or "–"),
                     _f(t["last_first_assigned_s"] / 60 if t.get("last_first_assigned_s")
                        is not None else None, 1),
                     _f(t["tail_s"] / 60 if t.get("tail_s") is not None else None, 1),
                     _f(t["tail_to_last_verified_s"] / 60
                        if t.get("tail_to_last_verified_s") is not None else None, 1),
                     str(t.get("backups", "–")), str(t.get("superseded", "–")),
                     f"{t.get('held_releases', 0)} (max {t.get('held_tasks_max', 0)})"])
    L += _table(["pair", "arm", "last task", "first handed out (min)", "tail to run end (min)",
                 "to last verified (min)", "backups", "superseded", "held releases"], rows)
    L += ["", "The tail runs from the moment the last task was first handed out to the run's end"
          " (and to its last verified task). Backups are second attempts of a task still in "
          "flight on a slower machine; superseded attempts are the ones another attempt of "
          "their task beat; a held release ends an idle machine because every pending task "
          "waits for a machine predicted to end it sooner (optimise mode, Task 13).", ""]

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
        wait_timeout=ns.wait_timeout, min_cuda=ns.min_cuda,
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
            budget=ns.budget, usd_per_gmodmult=ns.usd_per_gmodmult,
            rate_mid_gps=ns.rate_mid_gps, frac=ns.frac, task_s=ns.task_min * 60.0,
            batch=ns.batch, timeout=ns.timeout, boot_s=ns.boot_min * 60.0,
            machines_eff=ns.machines_eff, rate_avg_gps=ns.rate_avg_gps)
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
                   help="workload, e.g. 'seeds=0-139;work=137438953472;batch=65536;timeout=120m'")
    p.add_argument("--out", required=True, help="pair dir, e.g. research/18-vast-fleet/eval/pair-1")
    p.add_argument("--spent-so-far", type=float, required=True,
                   help="the money ledger's total spend so far, USD")
    p.add_argument("--money-cap", type=float, default=DEFAULT_MONEY_CAP)
    p.add_argument("--max-machines", type=int, default=DEFAULT_MAX_MACHINES)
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

    z = sub.add_parser("size", help="the protocol's workload sizing formula (pure arithmetic); "
                       "every input in summarize's units: Gmodmult/s and $ per Gmodmult")
    z.add_argument("--usd-per-gmodmult", type=float, required=True,
                   help="all-in $ per 10^9 modmults of an optimise run (summarize's "
                        "usd_per_gmodmult)")
    z.add_argument("--rate-mid-gmodmults-per-s", dest="rate_mid_gps", type=float, required=True,
                   help="end-to-end Gmodmult/s of one task on a mid card (summarize's "
                        "gpu_models[<RTX 3090 class>].median_task_gmodmults_per_s)")
    z.add_argument("--budget", type=float, default=8.0)
    z.add_argument("--frac", type=float, default=0.60)
    z.add_argument("--task-min", type=float, default=5.0)
    z.add_argument("--batch", type=int, default=int(DEFAULT_BATCH))
    z.add_argument("--timeout", default="120m")
    z.add_argument("--boot-min", type=float, default=10.0)
    z.add_argument("--machines-eff", type=float, default=15.0)
    z.add_argument("--rate-avg-gmodmults-per-s", dest="rate_avg_gps", type=float, default=None,
                   help="per-machine Gmodmult/s across the fleet (summarize's "
                        "task_rate_mean_gmodmults_per_s); default: --rate-mid-gmodmults-per-s")
    z.set_defaults(func=_cmd_size)

    ns = ap.parse_args(argv)
    return int(ns.func(ns))


if __name__ == "__main__":
    raise SystemExit(main())
