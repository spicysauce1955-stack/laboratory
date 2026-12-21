"""Cross-run rate priors for optimise mode (Task 15): which GPU models to *try first*.

A fleet run in optimise mode measures each GPU model's rate (cycles/s) on the work itself. When
it ends, those measured rates are remembered here, per workload, in a user-global JSON-lines
memo (:func:`default_path`: ``~/.lab/fleet/rates.jsonl``, or ``$LAB_FLEET_PRIORS_FILE``). The
next optimise run of the *same* workload reads them back once, at its start
(:func:`load_priors`), and :mod:`lab.fleet.decide` uses them for one thing only: to choose which
models its opening spread and its in-run exploration rent first. A model chosen by a prior is
still unmeasured in the new run -- rented as exploration, inside the allowance, and ranked by its
own in-run rate once measured. Money, projections, R30's rankings, releases, upgrades, the
hand-out, backups and fixed mode never read a prior, so a stale one costs at most one
exploration slot.

Why: the opening spread picks models by price position and in-run exploration takes the
cheapest unmeasured model first, so a run can spend its life on a mediocre card while a better
one is listed (pair 3 of the evaluation, ``research/18-vast-fleet/eval/pair-3/notes.md``: no
RTX 4080-class card was tried, and the run took 46 min instead of ~32). An earlier run of the
same workload is a real measurement of that work, which Vast's DLPerf and the kernel race are
not.

**What is remembered** (one line per finished run, :data:`PRIORS_FILE_ENV`'s file): the
workload key (:func:`workload_key`), the run id, when it ended, its mode, and per model
(:func:`~lab.fleet.predict.model_of`: the card alone on Vast, as every line so far has it, and
provider-prefixed elsewhere) the median *measured* rate of its machines, how many machines that
is and one canonical (Vast) spelling of the card. Measured means a verified task
(:func:`~lab.fleet.predict.machine_rate_cps`): an in-task (provisional) rate reads high and is
never remembered. No prices, no hosts, no secrets.

**Advisory, like** ``lab.placement``'s ``CapacityMemo`` **and** ``DeadHostMemo``: a missing,
unreadable or corrupt memo reads as "nothing known" and a failed write is swallowed -- neither
function here ever raises. ``LAB_FLEET_PRIORS=0`` turns it off both ways.

Imports only the standard library and :mod:`lab.fleet.model` / :mod:`lab.fleet.predict`, so it
works without the ``fleet`` extra: ``python -m lab.fleet.priors backfill RUN_DIR...`` records
finished runs from their ``fleet_spec.json`` and ``fleet_state.json`` (how the evaluation's runs
seed a later one).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from lab.fleet.model import FleetSpec, FleetState
from lab.fleet.predict import gpu_key, machine_rate_cps, model_of

#: The memo's file (blank means unset: :data:`DEFAULT_PATH`).
PRIORS_FILE_ENV = "LAB_FLEET_PRIORS_FILE"
#: ``"0"`` turns the memo off: :func:`load_priors` returns ``{}`` and :func:`record_run` writes
#: nothing.
PRIORS_SWITCH_ENV = "LAB_FLEET_PRIORS"
DEFAULT_PATH = "~/.lab/fleet/rates.jsonl"
#: Runs that ended longer ago than this are not read: the market's hosts and drivers move.
PRIOR_MAX_AGE_DAYS = 30
#: Per model, of the runs young enough that measured it, only the newest this many count (fix
#: round 2: per run, a few fixed fleets -- one model each -- evicted every other model).
PRIOR_MAX_RUNS = 5
#: The line format's version; a line of any other is skipped.
VERSION = 1
#: A run directory's files (``lab.backends.fleet``'s names; a test pins that they match).
SPEC_FILE = "fleet_spec.json"
STATE_FILE = "fleet_state.json"

USAGE = "usage: python -m lab.fleet.priors backfill RUN_DIR [RUN_DIR ...]"


@dataclass(frozen=True)
class Prior:
    """A model's rate on this workload in earlier runs: ``cps`` (cycles/s) is the median of
    ``runs`` runs' rates, the newest of which ended at ``newest``."""

    cps: float
    runs: int
    newest: datetime


def enabled() -> bool:
    """Whether the memo is on (``LAB_FLEET_PRIORS`` is anything but ``0``)."""
    return (os.environ.get(PRIORS_SWITCH_ENV) or "").strip() != "0"


def default_path() -> Path:
    """``$LAB_FLEET_PRIORS_FILE`` if set, else ``~/.lab/fleet/rates.jsonl``."""
    override = (os.environ.get(PRIORS_FILE_ENV) or "").strip()
    return Path(override).expanduser() if override else Path(DEFAULT_PATH).expanduser()


def workload_key(spec: FleetSpec) -> str:
    """The sha256 hex of the canonical JSON of what the work is: project, command, uv project,
    cycles metric and image. Tasks, seeds, budget and mode are not part of it: a rate is
    cycles/s, the same whichever tasks a run was given."""
    canon = json.dumps(
        {"project": spec.project, "command": spec.command, "uv_project": spec.uv_project,
         "cycles_metric": spec.cycles_metric, "image": spec.image},
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(canon.encode()).hexdigest()


def run_rates(state: FleetState, now: datetime) -> dict[str, tuple[float, int, str]]:
    """Per model (:func:`~lab.fleet.predict.model_of`): the median measured rate of this run's
    machines that verified cycles (:func:`~lab.fleet.predict.machine_rate_cps` at ``now``), how
    many machines that is, and one ``gpu_name`` (canonical: as Vast spells it). Measured rates
    only, never a provisional in-task one."""
    rates: dict[str, list[float]] = {}
    names: dict[str, str] = {}
    for key in sorted(state.machines):
        m = state.machines[key]
        if m.cycles_verified <= 0:
            continue
        cps = _positive(machine_rate_cps(m, state, now))
        if cps is None:
            continue
        g = model_of(m)
        rates.setdefault(g, []).append(cps)
        names.setdefault(g, m.gpu_name)
    return {g: (float(statistics.median(xs)), len(xs), names[g]) for g, xs in sorted(rates.items())}


def record_run(
    spec: FleetSpec,
    state: FleetState,
    now: datetime,
    path: Path | None = None,
    *,
    why: list[str] | None = None,
) -> bool:
    """Append this run's measured per-model rates to the memo as one JSON line; ``True`` when
    written. Nothing is written (``False``) when no model was measured, when the memo is off,
    when a line with this run id and workload key is already there (a backfill and the loop's
    own end never count a run twice), or on any error: this never raises. ``why``, if given,
    gets one line saying what happened. The parent directory is created."""
    ok, reason = _record(spec, state, now, path)
    if why is not None:
        why.append(reason)
    return ok


def _record(
    spec: FleetSpec, state: FleetState, now: datetime, path: Path | None
) -> tuple[bool, str]:
    try:
        if not enabled():
            return False, f"the memo is off ({PRIORS_SWITCH_ENV}=0)"
        if now.tzinfo is None:
            return False, "the end time is not timezone-aware"
        rates = run_rates(state, now)
        if not rates:
            return False, "no model was measured (no machine verified a task)"
        key = workload_key(spec)
        line = json.dumps({
            "v": VERSION, "key": key, "run_id": spec.run_id, "ended_at": now.isoformat(),
            "mode": spec.mode.value,
            "models": {g: {"cps": cps, "machines": n, "gpu_name": name}
                       for g, (cps, n, name) in rates.items()},
        })
        target = Path(path) if path is not None else default_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        # Only ever appended to (never replaced), so the file itself can carry the lock: the
        # duplicate check and the append are one step against a concurrent backfill.
        with target.open("a+", encoding="utf-8", errors="replace") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                f.seek(0)
                text = f.read()
                if _recorded(text, key, spec.run_id):
                    return False, f"run {spec.run_id} is already recorded for this workload"
                # a writer killed mid-line left no newline: start on a line of our own
                f.write(("\n" if text and not text.endswith("\n") else "") + line + "\n")
                f.flush()
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        named = ", ".join(f"{g} x{n}" for g, (_c, n, _name) in rates.items())
        return True, f"recorded {len(rates)} model(s) ({named}) in {target}"
    except Exception as e:  # noqa: BLE001 — advisory: a memo write must never fail a run
        return False, f"the memo could not be written ({type(e).__name__}: {e})"[:300]


def _recorded(text: str, key: str, run_id: str) -> bool:
    for raw in text.splitlines():
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("key") == key and d.get("run_id") == run_id:
            return True
    return False


def load_priors(spec: FleetSpec, now: datetime, path: Path | None = None) -> dict[str, Prior]:
    """Per model (:func:`~lab.fleet.predict.model_of`; a line's keys are keyed again with
    ``gpu_key``, which keeps them), its prior on ``spec``'s workload: of the lines for its
    workload key whose ``ended_at`` is within :data:`PRIOR_MAX_AGE_DAYS` of ``now``, the newest
    :data:`PRIOR_MAX_RUNS` runs *that measured that model* (ties: the run id), and the median of
    their rates for it; ``Prior.runs`` is how many that is and ``Prior.newest`` the newest of
    their ends. The cap is per model, not per run: a run that measured one model (a fixed
    fleet) never pushes another model's runs out of its window. A malformed line, or one of
    another version, is skipped. ``{}`` on any error or when the memo is off: this never
    raises."""
    try:
        if not enabled():
            return {}
        key = workload_key(spec)
        target = Path(path) if path is not None else default_path()
        max_age = timedelta(days=PRIOR_MAX_AGE_DAYS)
        runs: dict[str, tuple[datetime, dict[str, float]]] = {}
        with target.open(encoding="utf-8", errors="replace") as f:
            for raw in f:
                parsed = _parse(raw, key)
                if parsed is None:
                    continue
                run_id, ended, models = parsed
                if abs(now - ended) > max_age:
                    continue
                if run_id not in runs or ended > runs[run_id][0]:
                    runs[run_id] = (ended, models)
        seen: dict[str, list[tuple[datetime, str, float]]] = {}
        for run_id, (ended, models) in runs.items():
            for g, cps in models.items():
                seen.setdefault(g, []).append((ended, run_id, cps))
        out: dict[str, Prior] = {}
        for g, xs in sorted(seen.items()):
            mine = sorted(xs, reverse=True)[:PRIOR_MAX_RUNS]  # this model's newest runs
            out[g] = Prior(cps=float(statistics.median(c for _, _, c in mine)), runs=len(mine),
                           newest=mine[0][0])
        return out
    except Exception:  # noqa: BLE001 — advisory: absent/corrupt/unreadable mean "nothing known"
        return {}


def _parse(raw: str, key: str) -> tuple[str, datetime, dict[str, float]] | None:
    """One line for workload ``key``: its run id, end and usable per-model rates; ``None`` for
    a malformed line, another version, another workload or one with no usable rate."""
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    v = d.get("v")
    if isinstance(v, bool) or v != VERSION or d.get("key") != key:
        return None
    run_id, ended, models = d.get("run_id"), _when(d.get("ended_at")), d.get("models")
    if not isinstance(run_id, str) or not run_id or ended is None or not isinstance(models, dict):
        return None
    out: dict[str, float] = {}
    for g, m in models.items():
        cps = _positive(m.get("cps")) if isinstance(g, str) and isinstance(m, dict) else None
        if cps is not None:
            out[gpu_key(g)] = cps
    return (run_id, ended, out) if out else None


def _when(v: Any) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        t = datetime.fromisoformat(v)
    except ValueError:
        return None
    return t if t.tzinfo is not None else None


def _positive(v: Any) -> float | None:
    """A usable rate: a positive finite number, else nothing."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) and f > 0 else None


# ------------------------------------------------------------------------------- the backfill


def _diag(msg: str) -> None:
    print(f"lab.fleet.priors: {msg}", file=sys.stderr)


def _backfill_one(run_dir: Path, path: Path) -> dict[str, Any]:
    row: dict[str, Any] = {"dir": str(run_dir)}

    def skipped(why: str) -> dict[str, Any]:
        _diag(f"{run_dir}: skipped: {why}")
        return {**row, "status": "skipped", "why": why}

    try:
        spec = FleetSpec.model_validate_json((run_dir / SPEC_FILE).read_text())
    except Exception as e:  # noqa: BLE001 — reported per dir; the others go on
        return skipped(f"{SPEC_FILE} is unreadable ({type(e).__name__}: {e})"[:300])
    row["run_id"] = spec.run_id
    try:
        state = FleetState.model_validate_json((run_dir / STATE_FILE).read_text())
    except Exception as e:  # noqa: BLE001
        return skipped(f"{STATE_FILE} is unreadable ({type(e).__name__}: {e})"[:300])
    if state.spec_digest != spec.digest():
        return skipped(f"{STATE_FILE} belongs to a different spec")
    ends = [m.ended_at for m in state.machines.values() if m.ended_at is not None]
    now = max(ends) if ends else state.observed_at
    if now is None:
        return skipped("no machine ended and the state was never observed: no time to record")
    row["ended_at"] = now.isoformat()
    why: list[str] = []
    if not record_run(spec, state, now, path, why=why):
        return skipped(why[-1] if why else "not recorded")
    _diag(f"{run_dir}: {why[-1]}")
    return {**row, "status": "recorded", "why": why[-1], "models": {
        g: {"cps": cps, "machines": n} for g, (cps, n, _name) in run_rates(state, now).items()}}


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m lab.fleet.priors backfill RUN_DIR [RUN_DIR ...]``: record each finished run
    (its ``fleet_spec.json`` and ``fleet_state.json``) at the latest end of its machines, else
    its state's ``observed_at``. One JSON object on stdout (per dir: recorded or skipped, and
    why), diagnostics on stderr; exit 0 even when dirs are skipped, 2 on bad usage."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2 or args[0] != "backfill":
        print(USAGE, file=sys.stderr)
        return 2
    path = default_path()
    if not enabled():
        _diag(f"{PRIORS_SWITCH_ENV}=0: the memo is off, nothing is recorded")
    rows = [_backfill_one(Path(d), path) for d in args[1:]]
    print(json.dumps({"file": str(path), "enabled": enabled(), "dirs": rows}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
