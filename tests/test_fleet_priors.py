"""`lab.fleet.priors` (Task 15): a user-global, advisory memo of the per-model rates finished
fleet runs measured, keyed by workload, that optimise mode uses only to choose which models to
try first.

Every test here points the memo at its own ``tmp_path`` file and turns it on; ``conftest``
keeps it off (``LAB_FLEET_PRIORS=0``) for every other test. Nothing touches ``~/.lab``.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import lab.fleet.priors as priors
from lab.backends.fleet import SPEC_FILE, STATE_FILE
from lab.fleet.model import (
    Attempt,
    FleetMode,
    FleetSpec,
    FleetState,
    FleetTask,
    MachinePhase,
    MachineRecord,
    TaskRecord,
    TaskState,
)
from lab.fleet.priors import (
    PRIOR_MAX_AGE_DAYS,
    PRIOR_MAX_RUNS,
    PRIORS_FILE_ENV,
    PRIORS_SWITCH_ENV,
    Prior,
    default_path,
    load_priors,
    record_run,
    run_rates,
    workload_key,
)

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
RUN = "20261217-120000-a1b2c3"
READY = T0 - timedelta(hours=2)  # when _state's machines were ready
SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture
def memo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The memo turned on, at a file of this test's own."""
    path = tmp_path / "fleet" / "rates.jsonl"
    monkeypatch.setenv(PRIORS_SWITCH_ENV, "1")
    monkeypatch.setenv(PRIORS_FILE_ENV, str(path))
    return path


def _spec(run_id: str = RUN, **kw: object) -> FleetSpec:
    base: dict[str, object] = dict(
        run_id=run_id, project="laboratory", command="python experiments/modmult.py",
        tasks=[FleetTask(task_id=f"t{i}", overrides=[f"seed={i}"], seed=i, cycles=1e9)
               for i in range(8)],
        budget_usd=8.0, mode=FleetMode.optimize, image="nvidia/cuda:12.8.1-devel",
        cycles_metric="modmults",
    )
    base.update(kw)
    return FleetSpec(**base)  # type: ignore[arg-type]


def _at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def _state(spec: FleetSpec, machines: list[tuple[str, str, float | None]],
           *, ended_s: float | None = None) -> FleetState:
    """``machines``: (key, gpu, cps). A machine with a ``cps`` verified one task of 1e9 cycles
    from its ready status (:data:`READY`, two hours before T0) on, so its measured rate is
    ``cps``; one with ``None`` is ready and running a task it has not finished (at most a
    provisional, in-task rate)."""
    tasks: dict[str, TaskRecord] = {}
    recs: dict[str, MachineRecord] = {}
    ids = iter(t.task_id for t in spec.tasks)
    for i, (key, gpu, cps) in enumerate(machines):
        tid = next(ids)
        if cps is not None:
            a = Attempt(n=1, machine_key=key, started_at=READY,
                        ended_at=READY + timedelta(seconds=1e9 / cps), outcome="ok", cycles=1e9)
            tasks[tid] = TaskRecord(task_id=tid, state=TaskState.verified, attempts=[a])
        else:
            a = Attempt(n=1, machine_key=key, started_at=READY, outcome="running")
            tasks[tid] = TaskRecord(task_id=tid, state=TaskState.assigned, attempts=[a])
        recs[key] = MachineRecord(
            key=key, instance_id=5000 + i, offer_id=100 + i, vast_machine_id=9000 + i,
            gpu_name=gpu, offer_dph=0.2, rented_at=READY - timedelta(seconds=60),
            ready_at=READY,
            ended_at=_at(ended_s) if ended_s is not None else None,
            slice_usd=1.0, deadline_at=_at(7200),
            phase=MachinePhase.ended if ended_s is not None else MachinePhase.idle,
            cycles_verified=1e9 if cps is not None else 0.0,
        )
    return FleetState(spec_digest=spec.digest(), machines=recs, tasks=tasks,
                      observed_at=_at(3000))


def _lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]


def _record(path: Path, run_id: str, ended: datetime, rates: dict[str, float],
            spec: FleetSpec | None = None) -> None:
    """A run of ``spec``'s workload that measured ``rates`` (gpu -> cps), recorded at
    ``ended``."""
    sp = (spec or _spec()).model_copy(update={"run_id": run_id})
    st = _state(sp, [(f"m{i + 1:02d}", g, c) for i, (g, c) in enumerate(rates.items())])
    assert record_run(sp, st, ended, path=path)


# -------------------------------------------------------------------------------------- the key


def test_workload_key_is_the_work_not_the_run() -> None:
    """A rate is cycles/s of one piece of work: the key is the project, command, uv project,
    cycles metric and image -- never the tasks, seeds, budget, mode or run id."""
    sp = _spec()
    same = _spec(run_id="20261218-090000-ffffff", budget_usd=30.0, mode=FleetMode.fixed,
                 accelerators=["RTX 4080"], machines=3,
                 tasks=[FleetTask(task_id="x", overrides=["seed=99"], seed=99, cycles=5e9)])
    assert workload_key(sp) == workload_key(same)
    assert len(workload_key(sp)) == 64 and int(workload_key(sp), 16) >= 0
    for change in ({"project": "other"}, {"command": "python experiments/y.py"},
                   {"uv_project": "sub"}, {"cycles_metric": "cycles"},
                   {"cycles_metric": None}, {"image": "other:img"}):
        assert workload_key(_spec(**change)) != workload_key(sp), change


def test_default_path_and_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(PRIORS_FILE_ENV, raising=False)
    assert default_path() == Path("~/.lab/fleet/rates.jsonl").expanduser()
    monkeypatch.setenv(PRIORS_FILE_ENV, str(tmp_path / "r.jsonl"))
    assert default_path() == tmp_path / "r.jsonl"
    monkeypatch.setenv(PRIORS_FILE_ENV, "  ")  # blank means unset
    assert default_path() == Path("~/.lab/fleet/rates.jsonl").expanduser()


def test_constants() -> None:
    assert (PRIOR_MAX_AGE_DAYS, PRIOR_MAX_RUNS) == (30, 5)
    assert (PRIORS_FILE_ENV, PRIORS_SWITCH_ENV) == ("LAB_FLEET_PRIORS_FILE", "LAB_FLEET_PRIORS")
    # the backfill reads a run directory by lab.backends.fleet's names, without importing it
    assert (priors.SPEC_FILE, priors.STATE_FILE) == (SPEC_FILE, STATE_FILE)


# ------------------------------------------------------------------------------- run_rates


def test_run_rates_median_of_measured_machines_per_model() -> None:
    sp = _spec()
    st = _state(sp, [("m01", "RTX 4080", 0.6e9), ("m02", "RTX 4080", 0.8e9),
                     ("m03", "RTX_3090", 0.5e9), ("m04", "RTX 3090", None)])
    rates = run_rates(st, _at(3600))
    assert set(rates) == {"rtx_4080", "rtx_3090"}
    cps, n, name = rates["rtx_4080"]
    assert cps == pytest.approx(0.7e9) and n == 2 and name == "RTX 4080"
    cps, n, name = rates["rtx_3090"]
    assert cps == pytest.approx(0.5e9) and n == 1 and name == "RTX_3090"  # m04 never verified


def test_run_rates_counts_only_results_by_now() -> None:
    sp = _spec()
    st = _state(sp, [("m01", "RTX 4080", 1e6)])  # its only task ends 1000 s after READY
    assert run_rates(st, READY + timedelta(seconds=999)) == {}
    assert run_rates(st, READY + timedelta(seconds=1000))["rtx_4080"][0] == pytest.approx(1e6)


# ------------------------------------------------------------------------- record and load


def test_record_then_load_round_trip(memo: Path) -> None:
    sp = _spec()
    st = _state(sp, [("m01", "RTX 4080S", 0.71e9), ("m02", "RTX 4080S", 0.69e9),
                     ("m03", "Titan Xp", 0.07e9)], ended_s=3000)
    ended = _at(3600)
    assert record_run(sp, st, ended) is True  # default_path(): the env's file
    (line,) = _lines(memo)
    assert line == {
        "v": 1, "key": workload_key(sp), "run_id": RUN, "ended_at": ended.isoformat(),
        "mode": "optimize",
        "models": {
            "rtx_4080s": {"cps": pytest.approx(0.70e9), "machines": 2, "gpu_name": "RTX 4080S"},
            "titan_xp": {"cps": pytest.approx(0.07e9), "machines": 1, "gpu_name": "Titan Xp"},
        },
    }
    got = load_priors(_spec(run_id="20261219-080000-bbbbbb"), ended + timedelta(days=2))
    assert got == {
        "rtx_4080s": Prior(cps=pytest.approx(0.70e9), runs=1, newest=ended),  # type: ignore[arg-type]
        "titan_xp": Prior(cps=pytest.approx(0.07e9), runs=1, newest=ended),  # type: ignore[arg-type]
    }
    # a fixed run of the same workload is recorded too: the rates are real
    fixed = _spec(run_id="20261218-100000-cccccc", mode=FleetMode.fixed)
    assert record_run(fixed, _state(fixed, [("m01", "Titan Xp", 0.09e9)]), _at(7200))
    assert _lines(memo)[-1]["mode"] == "fixed"
    assert load_priors(sp, _at(9000))["titan_xp"].runs == 2


def test_another_command_or_project_gives_no_priors(memo: Path) -> None:
    _record(memo, RUN, _at(3600), {"RTX 4080": 0.7e9})
    assert load_priors(_spec(), _at(7200))
    assert load_priors(_spec(command="python experiments/other.py"), _at(7200)) == {}
    assert load_priors(_spec(project="tempotron-capacity"), _at(7200)) == {}
    assert load_priors(_spec(image="other:img"), _at(7200)) == {}


def test_age_filter(memo: Path) -> None:
    _record(memo, RUN, T0, {"RTX 4080": 0.7e9})
    assert load_priors(_spec(), T0 + timedelta(days=29))["rtx_4080"].runs == 1
    assert load_priors(_spec(), T0 + timedelta(days=PRIOR_MAX_AGE_DAYS)) != {}
    assert load_priors(_spec(), T0 + timedelta(days=31)) == {}


def test_only_the_newest_runs_count(memo: Path) -> None:
    """Seven runs of one model, oldest first, measured 1..7 (x 1e8): that model's newest five
    (3..7) count, so the median is 5e8, the newest is the 7th run's end, and runs is 5."""
    for i in range(7):
        _record(memo, f"20261217-1{i}0000-aaaaa{i}", T0 + timedelta(hours=i),
                {"RTX 4080": (i + 1) * 1e8})
    p = load_priors(_spec(), T0 + timedelta(days=1))["rtx_4080"]
    assert p.runs == PRIOR_MAX_RUNS == 5
    assert p.cps == pytest.approx(5e8)
    assert p.newest == T0 + timedelta(hours=6)


def test_the_recency_cap_is_per_model(memo: Path) -> None:
    """Fix round 2: the newest PRIOR_MAX_RUNS runs are counted *per model*, among the runs that
    measured it. Five newer fixed-fleet runs, each measuring one model, do not evict an older
    optimise run's other models; the model they measured is read over its own newest five."""
    _record(memo, "20261217-100000-aaaaa0", T0,
            {"RTX 4080": 7e8, "RTX 3090": 4e8, "Titan Xp": 9e8})
    for i in range(5):
        _record(memo, f"20261217-1{i + 1}0000-bbbbb{i}", T0 + timedelta(hours=i + 1),
                {"Titan Xp": (i + 1) * 1e8})
    got = load_priors(_spec(), T0 + timedelta(days=1))
    assert set(got) == {"rtx_4080", "rtx_3090", "titan_xp"}
    for g, cps, runs, newest in (("rtx_4080", 7e8, 1, T0), ("rtx_3090", 4e8, 1, T0),
                                 # the Titan Xp's own newest five: the fixed runs (1..5 x 1e8),
                                 # not the old run's 9e8
                                 ("titan_xp", 3e8, 5, T0 + timedelta(hours=5))):
        assert (got[g].cps, got[g].runs, got[g].newest) == (
            pytest.approx(cps, rel=1e-6), runs, newest), g
    # the age filter still applies per line: 31 days on, nothing is left
    assert load_priors(_spec(), T0 + timedelta(days=31)) == {}


def test_the_evaluation_s_seven_runs_keep_the_rtx_4080(memo: Path) -> None:
    """The shape that found it (rates illustrative): this evaluation's seven runs in end order
    -- pair 1 optimised, the supplementary RTX 4080 run, pair 1 baseline (Titan Xp), pair 2
    optimised, pair 2 baseline, pair 3 optimised, pair 3 baseline (Titan Xp each). A window of
    the newest five runs dropped the only two runs that measured the plain RTX 4080."""
    runs = [
        ("20261217-100000-aaaaa1", {"RTX 4080": 0.70e9, "RTX 4080S": 0.71e9, "Titan Xp": 0.12e9}),
        ("20261217-110000-aaaaa2", {"RTX 4080": 0.69e9}),
        ("20261217-120000-aaaaa3", {"Titan Xp": 0.11e9}),
        ("20261217-130000-aaaaa4", {"RTX 4080S": 0.72e9, "Titan Xp": 0.12e9}),
        ("20261217-140000-aaaaa5", {"Titan Xp": 0.12e9}),
        ("20261217-150000-aaaaa6", {"RTX PRO 4000": 0.46e9, "Titan Xp": 0.11e9}),
        ("20261217-160000-aaaaa7", {"Titan Xp": 0.12e9}),
    ]
    for i, (run_id, rates) in enumerate(runs):
        _record(memo, run_id, T0 + timedelta(hours=i), rates)
    got = load_priors(_spec(), T0 + timedelta(days=1))
    assert got["rtx_4080"].runs == 2 and got["rtx_4080"].newest == T0 + timedelta(hours=1)
    assert got["rtx_4080"].cps == pytest.approx(0.695e9)
    assert got["rtx_4080s"].runs == 2 and got["rtx_pro_4000"].runs == 1
    assert got["titan_xp"].runs == PRIOR_MAX_RUNS  # measured in six runs: its newest five
    assert got["titan_xp"].newest == T0 + timedelta(hours=6)


def test_median_across_runs_over_the_runs_that_measured_the_model(memo: Path) -> None:
    _record(memo, "20261217-120000-aaaaa1", _at(0), {"RTX 4080": 1e8, "RTX 3090": 4e8})
    _record(memo, "20261217-130000-aaaaa2", _at(3600), {"RTX 4080": 2e8})
    _record(memo, "20261217-140000-aaaaa3", _at(7200), {"RTX 4080": 10e8})
    got = load_priors(_spec(), _at(9000))
    assert got["rtx_4080"].cps == pytest.approx(2e8) and got["rtx_4080"].runs == 3
    assert got["rtx_4080"].newest == _at(7200)
    assert got["rtx_3090"].cps == pytest.approx(4e8) and got["rtx_3090"].runs == 1
    assert got["rtx_3090"].newest == _at(0)


def test_malformed_and_other_version_lines_are_ignored(memo: Path) -> None:
    _record(memo, RUN, _at(0), {"RTX 4080": 7e8})
    key = workload_key(_spec())
    good = _lines(memo)[0]
    with memo.open("a") as f:
        f.write("{not json\n")
        f.write("[1, 2, 3]\n")
        f.write(json.dumps({**good, "v": 2, "run_id": "r2", "models": {
            "rtx_4080": {"cps": 1e12, "machines": 1, "gpu_name": "RTX 4080"}}}) + "\n")
        f.write(json.dumps({**good, "run_id": "r3", "ended_at": "yesterday"}) + "\n")
        f.write(json.dumps({**good, "run_id": "r4", "models": {
            "rtx_4080": {"cps": -1.0}, "rtx_3090": {"cps": "fast"},
            "rtx_5090": {"cps": float("nan")}}}) + "\n")
        f.write(json.dumps({**good, "run_id": "r5", "key": key, "models": "none"}) + "\n")
        f.write("\n")
    got = load_priors(_spec(), _at(60))
    assert set(got) == {"rtx_4080"}
    assert got["rtx_4080"].cps == pytest.approx(7e8)
    # r4 is a run of this workload that measured nothing usable: it is no evidence either way
    assert got["rtx_4080"].runs == 1


def test_a_truncated_last_line_does_not_swallow_the_next_record(memo: Path) -> None:
    """A writer killed mid-line leaves no newline: the next record starts on a line of its
    own, or both would read as one malformed line."""
    _record(memo, "20261217-120000-aaaaa1", _at(0), {"RTX 4080": 7e8})
    with memo.open("a") as f:
        f.write('{"v": 1, "key": "abc", "run_')
    _record(memo, "20261217-130000-aaaaa2", _at(60), {"RTX 4080": 9e8})
    assert load_priors(_spec(), _at(120))["rtx_4080"].runs == 2


def test_the_same_run_is_never_recorded_twice(memo: Path) -> None:
    """The loop's own end and a backfill of the same run directory both record it: once."""
    sp = _spec()
    st = _state(sp, [("m01", "RTX 4080", 7e8)])
    assert record_run(sp, st, _at(3600), path=memo) is True
    assert record_run(sp, st, _at(4000), path=memo) is False
    assert len(_lines(memo)) == 1
    # another workload's run of the same id is another record
    other = _spec(command="python experiments/other.py")
    assert record_run(other, _state(other, [("m01", "RTX 4080", 7e8)]), _at(3600), path=memo)
    assert len(_lines(memo)) == 2


def test_no_measured_machine_means_no_record(memo: Path) -> None:
    sp = _spec()
    assert record_run(sp, FleetState(spec_digest=sp.digest()), _at(60)) is False
    assert not memo.exists()


def test_provisional_only_machines_are_not_recorded(memo: Path) -> None:
    """A machine that never verified a task had at most an in-task (provisional) rate, which
    reads high: it is not a measurement and is never remembered."""
    sp = _spec()
    st = _state(sp, [("m01", "RTX 4080", None), ("m02", "RTX 3090", None)])
    assert record_run(sp, st, _at(3600)) is False
    assert not memo.exists()
    mixed = _state(sp, [("m01", "RTX 4080", None), ("m02", "RTX 3090", 4e8)])
    assert record_run(sp, mixed, _at(3600)) is True
    assert set(_lines(memo)[0]["models"]) == {"rtx_3090"}  # type: ignore[arg-type]


def test_an_unwritable_path_returns_false_and_never_raises(memo: Path, tmp_path: Path) -> None:
    sp = _spec()
    st = _state(sp, [("m01", "RTX 4080", 7e8)])
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    assert record_run(sp, st, _at(3600), path=blocker / "sub" / "rates.jsonl") is False
    assert record_run(sp, st, _at(3600), path=tmp_path) is False  # a directory
    # a broken state is no exception either
    assert record_run(sp, object(), _at(3600)) is False  # type: ignore[arg-type]
    # and loading what cannot be read is {}
    assert load_priors(sp, _at(3600), path=tmp_path) == {}
    assert load_priors(sp, _at(3600), path=blocker / "sub") == {}
    assert load_priors(object(), _at(3600)) == {}  # type: ignore[arg-type]


def test_record_creates_the_parent_directory(memo: Path) -> None:
    assert not memo.parent.exists()
    _record(memo, RUN, _at(0), {"RTX 4080": 7e8})
    assert memo.is_file()


def test_switched_off_in_both_directions(memo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _record(memo, RUN, _at(0), {"RTX 4080": 7e8})
    before = memo.read_text()
    monkeypatch.setenv(PRIORS_SWITCH_ENV, "0")
    assert load_priors(_spec(), _at(60)) == {}
    assert load_priors(_spec(), _at(60), path=memo) == {}
    sp = _spec(run_id="20261218-120000-dddddd")
    assert record_run(sp, _state(sp, [("m01", "RTX 4080", 7e8)]), _at(60), path=memo) is False
    assert memo.read_text() == before
    monkeypatch.setenv(PRIORS_SWITCH_ENV, " 0 ")
    assert load_priors(_spec(), _at(60)) == {}
    monkeypatch.setenv(PRIORS_SWITCH_ENV, "1")
    assert load_priors(_spec(), _at(60)) != {}


def test_record_run_says_why_it_did_not_write(memo: Path, monkeypatch: pytest.MonkeyPatch,
                                              tmp_path: Path) -> None:
    sp = _spec()
    st = _state(sp, [("m01", "RTX 4080", 7e8)])
    why: list[str] = []
    assert record_run(sp, FleetState(spec_digest=sp.digest()), _at(60), why=why) is False
    assert why and "no model" in why[-1]
    assert record_run(sp, st, _at(60), why=why) is True and "recorded" in why[-1]
    assert record_run(sp, st, _at(60), why=why) is False and "already" in why[-1]
    monkeypatch.setenv(PRIORS_SWITCH_ENV, "0")
    assert record_run(sp, st, _at(60), why=why) is False and PRIORS_SWITCH_ENV in why[-1]
    monkeypatch.setenv(PRIORS_SWITCH_ENV, "1")
    assert record_run(sp, st, _at(60), path=tmp_path, why=why) is False
    assert "could not" in why[-1]


# ---------------------------------------------------------------------------- the backfill


def _run_dir(root: Path, spec: FleetSpec, state: FleetState) -> Path:
    d = root / spec.run_id
    d.mkdir(parents=True)
    (d / SPEC_FILE).write_text(spec.model_dump_json())
    (d / STATE_FILE).write_text(state.model_dump_json())
    return d


def test_backfill_records_run_dirs(memo: Path, tmp_path: Path,
                                   capsys: pytest.CaptureFixture[str]) -> None:
    """``python -m lab.fleet.priors backfill DIR...``: each run's spec and state, recorded at
    the latest end of its machines (else the state's ``observed_at``); one JSON object out,
    exit 0 even when some dirs are skipped."""
    a = _spec(run_id="20261217-120000-aaaaa1")
    da = _run_dir(tmp_path / "runs", a, _state(a, [("m01", "RTX 4080", 7e8)], ended_s=5000))
    b = _spec(run_id="20261217-130000-aaaaa2")
    db = _run_dir(tmp_path / "runs", b, _state(b, [("m01", "RTX 3090", 4e8)]))
    c = _spec(run_id="20261217-140000-aaaaa3")
    dc = _run_dir(tmp_path / "runs", c, _state(c, [("m01", "RTX 3090", None)]))
    missing = tmp_path / "runs" / "nope"
    assert priors.main(["backfill", str(da), str(db), str(dc), str(missing)]) == 0
    out = json.loads(capsys.readouterr().out)
    rows = {Path(r["dir"]).name: r for r in out["dirs"]}
    assert rows[da.name]["status"] == "recorded" and rows[da.name]["run_id"] == a.run_id
    assert rows[da.name]["ended_at"] == _at(5000).isoformat()  # the machines' latest end
    assert rows[db.name]["status"] == "recorded"
    assert rows[db.name]["ended_at"] == _at(3000).isoformat()  # none ended: observed_at
    assert rows[dc.name]["status"] == "skipped" and "no model" in rows[dc.name]["why"]
    assert rows["nope"]["status"] == "skipped" and SPEC_FILE in rows["nope"]["why"]
    assert out["file"] == str(memo)
    assert [ln["run_id"] for ln in _lines(memo)] == [a.run_id, b.run_id]
    # again: nothing is counted twice
    assert priors.main(["backfill", str(da)]) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["dirs"][0]["status"] == "skipped" and "already" in again["dirs"][0]["why"]
    assert len(_lines(memo)) == 2


def test_backfill_bad_usage_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in ([], ["backfill"], ["frontfill", "x"]):
        assert priors.main(argv) == 2
        err = capsys.readouterr()
        assert err.out == "" and "usage" in err.err


def test_backfill_as_a_module(memo: Path, tmp_path: Path) -> None:
    """The real ``-m`` entry point, in a subprocess: exit 0, one JSON object on stdout."""
    a = _spec()
    d = _run_dir(tmp_path / "runs", a, _state(a, [("m01", "RTX 4080", 7e8)]))
    p = subprocess.run([sys.executable, "-m", "lab.fleet.priors", "backfill", str(d)],
                       capture_output=True, text=True, env=os.environ.copy(), timeout=120)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["dirs"][0]["status"] == "recorded"
    assert load_priors(a, _at(7200))["rtx_4080"].cps == pytest.approx(7e8)
    bad = subprocess.run([sys.executable, "-m", "lab.fleet.priors"], capture_output=True,
                         text=True, env=os.environ.copy(), timeout=120)
    assert bad.returncode == 2 and bad.stdout == ""


# ------------------------------------------------------------------------------ the module


def test_imports_only_the_standard_library_pydantic_and_the_fleet_model() -> None:
    tree = ast.parse((SRC / "lab" / "fleet" / "priors.py").read_text())
    allowed = {"lab.fleet.model", "lab.fleet.predict", "pydantic"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module]
        elif isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        else:
            continue
        for name in names:
            top = name.split(".")[0]
            assert (name in allowed or top == "__future__"
                    or top in sys.stdlib_module_names), name


def test_imports_without_the_fleet_extra() -> None:
    """No vastai, no boto3, no SkyPilot: the backfill runs anywhere the lab is installed."""
    code = ("import sys\n"
            "for m in ('vastai', 'vastai_sdk', 'boto3', 'botocore', 'sky'):\n"
            "    sys.modules[m] = None\n"
            "import lab.fleet.priors\n"
            "print('ok')\n")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       env=os.environ.copy(), timeout=120)
    assert p.returncode == 0 and p.stdout.strip() == "ok", p.stderr
