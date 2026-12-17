"""Optimise mode of the pure decision core (Task 8): opening spread, exploration allowance,
renting by predicted $ per cycle, releasing worst value, stopping near the end -- and a seeded
simulated market that compares it with a fixed fleet of the cheapest-per-hour GPU.

Nothing here touches Vast, R2 or a clock. The committed-budget property harness for optimise
mode lives beside the fixed-mode one in ``test_fleet_decide.py``.
"""

from __future__ import annotations

import importlib.util
import math
import random
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lab.fleet.decide import (
    Assign,
    Destroy,
    Extend,
    Observation,
    Release,
    Rent,
    StopAll,
    apply_action,
    apply_observation,
    decide,
    initial_state,
)
from lab.fleet.model import (
    Attempt,
    FleetMode,
    FleetSpec,
    FleetState,
    FleetTask,
    MachinePhase,
    MachineRecord,
    MachineStatus,
    ResultRecord,
    TaskRecord,
    TaskState,
    unseen_dph,
)
from lab.fleet.predict import DEFAULT_BOOT_S, median_boot_s
from lab.fleet.vast import Offer

REPO = Path(__file__).resolve().parents[1]
_eval_spec = importlib.util.spec_from_file_location("fleet_eval", REPO / "scripts/fleet_eval.py")
assert _eval_spec is not None and _eval_spec.loader is not None
fe = importlib.util.module_from_spec(_eval_spec)
sys.modules.setdefault("fleet_eval", fe)
_eval_spec.loader.exec_module(fe)

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
RUN = "20261217-120000-a1b2c3"


def _at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def _ospec(n_tasks: int = 10, cycles: float = 1e10, **kw: object) -> FleetSpec:
    base: dict[str, object] = dict(
        run_id=RUN, project="laboratory", command="python experiments/x.py",
        tasks=[FleetTask(task_id=f"t{i}", overrides=[f"seed={i}"], seed=i, cycles=cycles)
               for i in range(n_tasks)],
        budget_usd=50.0, mode=FleetMode.optimize, accelerators=None, machines=None,
        image="img",
    )
    base.update(kw)
    return FleetSpec(**base)  # type: ignore[arg-type]


def _offer(oid: int, dph: float, gpu: str = "RTX 4090", machine_id: int | None = None) -> Offer:
    return Offer(
        offer_id=oid, machine_id=machine_id if machine_id is not None else 10_000 + oid,
        gpu_name=gpu, num_gpus=1, dph_total=dph, reliability=0.99, cpu_cores=16.0,
        compute_cap=890, cuda_max_good=12.8, disk_gb=100.0, inet_down_cost_per_gb=0.001,
        geolocation="US", dlperf=50.0,
    )


def _of(actions: list, cls: type) -> list:  # type: ignore[type-arg]
    return [a for a in actions if isinstance(a, cls)]


def _status(key: str, phase: str, at: datetime, task: str | None = None,
            attempt: int | None = None, seq: int = 1) -> MachineStatus:
    return MachineStatus.model_validate(dict(
        machine_key=key, seq_seen=seq, phase=phase, task_id=task, attempt=attempt,
        cycles_done=None, rate_cps=None, last_log_line=None, heartbeat_at=at, error=None,
    ))


@dataclass
class _M:
    """A machine for a hand-built fleet: ready at ``ready_s``, it verified ``done`` tasks of
    ``spec`` cycles back to back at ``cps``; ``busy`` names a task it is running now."""

    key: str
    gpu: str
    dph: float
    cps: float
    done: int = 1
    ready_s: float = 300.0
    busy: str | None = None
    explore_usd: float = 0.0


def _fleet(sp: FleetSpec, ms: list[_M], now_s: float) -> tuple[FleetState, datetime]:
    """A state with ``ms`` live and measured, observed at ``now_s`` (listed, so billed at their
    offers as far as the loop knows; statuses fresh)."""
    cycles = {t.task_id: t.cycles for t in sp.tasks}
    st = initial_state(sp)
    tasks = dict(st.tasks)
    machines: dict[str, MachineRecord] = {}
    used = iter(t.task_id for t in sp.tasks)
    for i, m in enumerate(ms):
        t = m.ready_s
        for _ in range(m.done):
            tid = next(used)
            dur = cycles[tid] / m.cps
            tasks[tid] = TaskRecord(task_id=tid, state=TaskState.verified, attempts=[Attempt(
                n=1, machine_key=m.key, started_at=_at(t), ended_at=_at(t + dur), outcome="ok",
                cycles=cycles[tid])])
            t += dur
        assert t <= now_s, (m.key, t, now_s)
        if m.busy is not None:
            tasks[m.busy] = TaskRecord(task_id=m.busy, state=TaskState.assigned, attempts=[
                Attempt(n=1, machine_key=m.key, started_at=_at(now_s - 1), outcome="running")])
        machines[m.key] = MachineRecord(
            key=m.key, instance_id=5000 + i, offer_id=100 + i, vast_machine_id=9000 + i,
            gpu_name=m.gpu, offer_dph=m.dph, rented_at=T0, ready_at=_at(m.ready_s),
            slice_usd=m.dph * 2, deadline_at=_at(7200), explore_usd=m.explore_usd,
            phase=MachinePhase.running if m.busy else MachinePhase.idle,
        )
    st = st.model_copy(update={"machines": machines, "tasks": tasks,
                               "next_machine_index": len(ms) + 1})
    now = _at(now_s)
    statuses = {
        m.key: _status(m.key, "running" if m.busy else "idle", now, m.busy, 1 if m.busy else None)
        for m in ms
    }
    st = apply_observation(st, Observation(
        statuses=statuses, results={}, verified={},
        instances_alive={5000 + i for i in range(len(ms))},
        billed_dph={m.key: m.dph for m in ms}), sp, now)
    return st, now


EXPLOIT_KEYS = {"predicted_usd_per_cycle", "predicted_cps", "basis_code", "prediction_n",
                "projected_total_usd", "budget_usd", "remaining_cycles"}


def _eval_reads(numbers: dict[str, float]) -> tuple[list[str], list[str]]:
    """The keys ``scripts/fleet_eval.py`` reads as a finish prediction / a projected total."""
    return ([k for k in numbers if fe.FINISH_KEY_RE.search(k)],
            [k for k in numbers if fe.PROJECTED_KEY_RE.search(k)])


# --------------------------------------------------------------------------------------------
# The opening spread and exploration


SPREAD_OFFERS = [
    _offer(1, 0.06, "RTX 3060"), _offer(2, 0.05, "RTX 3060"),
    _offer(3, 0.07, "RTX 3070"),
    _offer(4, 0.15, "RTX 3090"), _offer(5, 0.12, "RTX 3090"),
    _offer(6, 0.30, "RTX 4090"),
    _offer(9, 0.80, "RTX A6000"),
    _offer(7, 1.80, "H100 SXM"),
    _offer(8, 0.09, "RTX 3060", machine_id=10_002),  # same host as offer 2: rented once
]


def _first_slice(dph: float, sp: FleetSpec) -> float:
    """A rent's first slice at an offer of ``dph``: priced as unseen (R39)."""
    return unseen_dph(dph) * (
        max(sp.slice_s, sp.boot_allowance_s + 2 * sp.tick_s) + sp.billing_tail_s) / 3600


def test_opening_spread_spans_price_range() -> None:
    """R31: the explore_models models of the opening spread span the hourly-price range of the
    filtered offers -- the cheapest model, the most expensive one whose first slice fits the
    per-model share (explore_frac x budget / (explore_models + 2)), and models evenly spaced
    between by their best offer's price -- one best-priced offer each, one per host."""
    # $66: share $1.10, a first slice of 1860 s (R37's 600 s tail) priced at the offer x 1.10
    # (R39) fits offers up to $1.94/h
    sp = _ospec(n_tasks=20, budget_usd=66.0)
    assert sp.explore_models == 4
    share = sp.explore_frac * sp.budget_usd / (sp.explore_models + 2)
    assert share >= _first_slice(1.80, sp)
    rents = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0), Rent)
    # $0.05 .. $1.80: targets $0.633 and $1.217 -> the A6000 ($0.80) and the 4090 ($0.30);
    # then the warm start (R34) takes the cheapest model's other host, offer 1
    assert [r.offer.offer_id for r in rents] == [2, 6, 9, 7, 1]
    assert "warm start" in rents[-1].reason and not rents[-1].explore
    base, *spread = rents[:-1]
    # R33: the cheapest model's best offer is the baseline's own choice -- a normal rent
    assert not base.explore and not fe.EXPLORE_RE.search(base.reason)
    assert "baseline" in base.reason and "regime_code" in base.numbers
    for r in spread:
        assert r.explore and fe.EXPLORE_RE.search(r.reason) and "opening spread" in r.reason
        assert r.numbers["basis_code"] == 0 and r.numbers["budget_usd"] == sp.budget_usd
        assert "predicted_usd_per_cycle" not in r.numbers  # unmeasured: no figure is invented
        assert r.slice_usd <= share + 1e-12
        assert r.numbers["spread_share_usd"] == pytest.approx(share)
        assert "regime_code" in r.numbers
    # The per-model share limits the top: at $30 (share $0.50, up to $0.88/h) the H100 is out
    # and the A6000 is the most expensive model; targets $0.30 and $0.55 -> 4090, 3090.
    sp30 = _ospec(n_tasks=20, budget_usd=30.0)
    assert _first_slice(1.80, sp30) > sp30.explore_frac * 30.0 / 6 >= _first_slice(0.80, sp30)
    assert [r.offer.offer_id for r in _of(decide(sp30, initial_state(sp30), SPREAD_OFFERS, T0),
                                          Rent)] == [2, 5, 6, 9, 1]
    # Fewer machines than models: the range is still spanned -- both ends first, then between.
    sp2 = _ospec(n_tasks=2, budget_usd=66.0)
    assert [r.offer.offer_id for r in _of(decide(sp2, initial_state(sp2), SPREAD_OFFERS, T0),
                                          Rent)] == [2, 7]
    sp3 = _ospec(n_tasks=20, max_machines=3, budget_usd=66.0)  # target $0.925 -> the A6000
    assert [r.offer.offer_id for r in _of(decide(sp3, initial_state(sp3), SPREAD_OFFERS, T0),
                                          Rent)] == [2, 9, 7]
    # restricted to the named models (the 3090's other offer is the warm start)
    spa = _ospec(n_tasks=20, accelerators=["RTX_3090", "H100 SXM"], budget_usd=66.0)
    assert [r.offer.offer_id for r in _of(decide(spa, initial_state(spa), SPREAD_OFFERS, T0),
                                          Rent)] == [5, 7, 4]
    # Nothing fits the share (a tiny budget): the cheapest model still opens the run (R33),
    # and a quarter of $0.25 pays two first slices of it (R34)
    tiny = _ospec(n_tasks=20, budget_usd=0.25)
    assert _first_slice(0.05, tiny) > tiny.explore_frac * 0.25 / 6
    assert math.floor(0.25 * 0.25 / _first_slice(0.05, tiny)) == 2
    r, w = _of(decide(tiny, initial_state(tiny), SPREAD_OFFERS, T0), Rent)
    assert r.offer.offer_id == 2 and "baseline" in r.reason and not r.explore
    assert w.offer.offer_id == 1 and "warm start" in w.reason and not w.explore


def test_cheapest_model_opens_spread_and_is_not_exploration() -> None:
    """R33: at any budget the run can afford at all, the cheapest-per-hour model's best offer
    opens the run as a normal rent -- the baseline's own choice, never charged to the
    exploration allowance -- even where the reserve would leave no room for it. While it
    boots, it is not "the model being explored": the next tick explores another model."""
    sp = _ospec(n_tasks=20, budget_usd=1.0)  # share $0.0167: no model fits it
    r, w = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0), Rent)  # w: warm start (R34)
    assert (r.offer.offer_id, w.offer.offer_id) == (2, 1) and not r.explore and not w.explore
    st = apply_action(sp, initial_state(sp), r, T0, instance_id=7001)
    st = apply_action(sp, st, w, T0, instance_id=7002)
    assert st.machines["m01"].explore_usd == st.machines["m02"].explore_usd == 0.0
    t1 = T0 + timedelta(seconds=30)
    st = apply_observation(st, Observation(statuses={"m01": None, "m02": None}, results={},
                                           verified={}, instances_alive={7001, 7002}), sp, t1)
    nxt = _of(decide(sp, st, SPREAD_OFFERS, t1), Rent)
    assert [(x.offer.gpu_name, x.explore) for x in nxt] == [("RTX 3070", True)]
    assert fe.EXPLORE_RE.search(nxt[0].reason)
    assert nxt[0].numbers["explore_usd"] == pytest.approx(nxt[0].slice_usd)  # 3060 not counted
    # affordable at all is enough: a budget the reserve would leave too small for its slice
    one = _first_slice(0.05, sp)
    small = _ospec(n_tasks=20, budget_usd=round(one * 1.05, 6))
    assert one > small.budget_usd * (1 - small.reserve_frac)
    (rs,) = _of(decide(small, initial_state(small), SPREAD_OFFERS, T0), Rent)
    assert rs.offer.offer_id == 2 and rs.slice_usd <= small.budget_usd
    # a budget that cannot pay a minimum useful slice rents nothing (R10)
    broke = _ospec(n_tasks=20, budget_usd=0.001)
    assert not _of(decide(broke, initial_state(broke), SPREAD_OFFERS, T0), Rent)


def test_spread_leaves_exploration_room() -> None:
    """The spread uses at most explore_frac x budget x E / (E + 2): two more unmeasured models
    can still be explored afterwards, one at a time, within the allowance."""
    for budget in (5.0, 12.0, 30.0, 50.0, 200.0):
        for e in (1, 2, 4, 6):
            sp = _ospec(n_tasks=20, budget_usd=budget, explore_models=e)
            cap = sp.explore_frac * budget
            rents = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0), Rent)
            assert rents and not rents[0].explore  # the baseline: not exploration (R33)
            spent = sum(r.slice_usd for r in rents if r.explore)
            assert spent <= cap * (e - 1) / (e + 2) + 1e-12, (budget, e, spent)
            assert cap - spent >= 3 * cap / (e + 2) - 1e-12
    # After the spread, the room left explores another model: the four spread models measured,
    # each carrying its first slice as exploration spend, and a fifth model on offer.
    sp = _ospec(n_tasks=40, cycles=1e10)
    spread = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0), Rent)
    fleet = [_M(f"m{i + 1:02d}", r.offer.gpu_name, r.offer.dph_total, 1e6 * (i + 1), done=0,
                explore_usd=r.slice_usd if r.explore else 0.0) for i, r in enumerate(spread)]
    st, now = _fleet(sp, fleet, 1500)
    for m in fleet:
        st = _with_rate(st, m.key, m.cps, now)
    extra = [_offer(40, 0.50, "RTX 5090"), _offer(41, 0.30, "RTX 4090")]
    explored = [r for r in _of(decide(sp, st, extra, now), Rent) if r.explore]
    assert [r.offer.offer_id for r in explored] == [40]
    assert explored[0].numbers["explore_usd"] <= sp.explore_frac * sp.budget_usd + 1e-12


def test_spread_rent_is_recorded_as_exploration_spend() -> None:
    sp = _ospec(n_tasks=4)
    base, r = _of(decide(sp, initial_state(sp), [_offer(1, 0.3), _offer(2, 0.5, "RTX 5090")],
                         T0), Rent)
    assert (base.explore, r.explore) == (False, True)
    st = apply_action(sp, initial_state(sp), base, T0, instance_id=7000)
    assert st.machines["m01"].explore_usd == 0.0  # the baseline's choice (R33)
    st = apply_action(sp, st, r, T0, instance_id=7001)
    assert st.machines["m02"].explore_usd == pytest.approx(r.slice_usd)
    # an unknown-outcome create keeps its slice, so its exploration spend is kept too
    st2 = apply_action(sp, initial_state(sp), r, T0, rent_unknown=True)
    assert st2.machines["m01"].explore_usd == pytest.approx(r.slice_usd)
    # refused by Vast: nothing was created, nothing was spent exploring
    assert apply_action(sp, initial_state(sp), r, T0).machines == {}


def test_exploration_capped_by_explore_frac() -> None:
    """After the spread, an unmeasured model is rented only within ``explore_frac x budget``
    (first slices of exploration rentals, the spread's included) and one at a time."""
    sp = _ospec(n_tasks=30, explore_frac=0.10, budget_usd=10.0)
    cap = sp.explore_frac * sp.budget_usd
    m = _M("m01", "RTX 3060", 0.05, 1e7, explore_usd=0.03)
    offers = [_offer(10, 0.05, "RTX 3060"), _offer(11, 0.20, "RTX 3090"),
              _offer(12, 0.40, "RTX 4090")]
    st, now = _fleet(sp, [m], 1500)
    rents = _of(decide(sp, st, offers, now), Rent)
    explored = [r for r in rents if r.explore]
    assert [r.offer.offer_id for r in explored] == [11]  # cheapest unmeasured model, one only
    (e,) = explored
    assert "exploration" in e.reason and e.numbers["explore_cap_usd"] == pytest.approx(cap)
    assert e.numbers["explore_usd"] == pytest.approx(0.03 + e.slice_usd)
    assert e.numbers["explore_usd"] <= cap
    assert all(not fe.EXPLORE_RE.search(r.reason) for r in rents if not r.explore)
    # one at a time: while that explorer is unmeasured, no other model is explored
    st2 = apply_action(sp, st, e, now, instance_id=7777)
    later = now + timedelta(seconds=30)
    st2 = apply_observation(st2, Observation(
        statuses={"m01": _status("m01", "idle", later, seq=2)}, results={}, verified={},
        instances_alive={5000, 7777}), sp, later)
    assert not [r for r in _of(decide(sp, st2, offers, later), Rent) if r.explore]
    # the allowance spent (an earlier explorer's first slice): no exploration at all
    spent = _M("m02", "A100 PCIE", 1.0, 1e7, done=0, explore_usd=cap - 0.03 - 0.001)
    st3, now3 = _fleet(sp, [m, spent], 1500)
    st3 = st3.model_copy(update={"machines": {
        **st3.machines, "m02": st3.machines["m02"].model_copy(update={
            "ended_at": _at(600), "phase": MachinePhase.ended})}})
    rents3 = _of(decide(sp, st3, offers, now3), Rent)
    assert not [r for r in rents3 if r.explore]
    assert rents3, "the measured model is still rented: the cap stops exploration only"


# --------------------------------------------------------------------------------------------
# Renting by value, near the end, releasing


def test_rents_best_value_not_cheapest_hourly() -> None:
    """A at $0.2/h doing 1 Mcycles/s vs B at $0.5/h doing 4: B is cheaper per cycle."""
    sp = _ospec(n_tasks=12, cycles=1e9)
    fleet = [_M("m01", "RTX 3060", 0.2, 1e6), _M("m02", "RTX 4090", 0.5, 4e6)]
    st, now = _fleet(sp, fleet, 1500)
    offers = [_offer(20, 0.2, "RTX 3060"), _offer(21, 0.5, "RTX 4090")]
    acts = decide(sp, st, offers, now)
    rents = _of(acts, Rent)
    assert rents and rents[0].offer.offer_id == 21
    r = rents[0]
    assert not r.explore and not fe.EXPLORE_RE.search(r.reason)
    assert EXPLOIT_KEYS <= set(r.numbers)
    assert r.numbers["predicted_usd_per_cycle"] == pytest.approx(0.5 / 3600 / 4e6)
    assert (r.numbers["basis_code"], r.numbers["prediction_n"]) == (2, 1)
    assert r.numbers["projected_total_usd"] <= sp.budget_usd * (1 - sp.reserve_frac)
    finish, projected = _eval_reads(r.numbers)
    assert finish == ["remaining_work_time_s"] and projected == ["projected_total_usd"]
    # cheaper per hour alone never wins: with a single slot (both busy, one task pending), B
    sp1 = _ospec(n_tasks=5, cycles=1e10)
    st1, now1 = _fleet(sp1, [_M("m01", "RTX 3060", 0.2, 1e6, busy="t2"),
                             _M("m02", "RTX 4090", 0.5, 4e6, busy="t3")], 11_000)
    (only,) = _of(decide(sp1, st1, offers, now1), Rent)
    assert only.offer.offer_id == 21


def test_no_rent_near_end() -> None:
    """Remaining work at the fleet's rate no longer than 2 x the *measured* median boot: renting
    stops. Both machines booted in 150 s, not the 300 s assumed before any boot is seen."""
    fleet = [_M("m01", "RTX 4090", 0.5, 4e6, done=1, busy="t1", ready_s=150.0),
             _M("m02", "RTX 4090", 0.5, 4e6, done=1, busy="t3", ready_s=150.0)]
    offers = [_offer(21, 0.5, "RTX 4090")]
    # 2 verified, 2 running, plus one pending, of 7e8 each: 2.1e9 cycles at 8e6/s = 262 s,
    # under 2 x 150 s
    sp = _ospec(n_tasks=5, cycles=7e8)
    st, now = _fleet(sp, fleet, 1500)
    assert median_boot_s(st) == 150.0 != DEFAULT_BOOT_S
    assert _of(decide(sp, st, offers, now), Rent) == []
    # 1e9 each: 3e9 cycles = 375 s -- over 2 x 150 s, so it rents (under 2 x 300 s, the default
    # boot would have stopped it)
    sp1 = _ospec(n_tasks=5, cycles=1e9)
    st1, now1 = _fleet(sp1, fleet, 1500)
    assert 2 * median_boot_s(st1) < 3e9 / 8e6 < 2 * DEFAULT_BOOT_S
    assert _of(decide(sp1, st1, offers, now1), Rent)


def test_releases_worst_value_when_projection_over_budget() -> None:
    """13 tasks of 1e10 cycles left. A at $0.2/h and C at $1.0/h each do 1e6 cycles/s, B at
    $0.5/h does 4e6: with all three the projection is ~$11.8 against a $7.5 budget, without C
    (the worst, $2.8e-10 a cycle) ~$6.6. C is released and nothing else."""
    sp = _ospec(n_tasks=14, cycles=1e10, budget_usd=7.5)
    fleet = [_M("m01", "RTX 3060", 0.2, 1e6, done=0), _M("m02", "RTX 4090", 0.5, 4e6, done=1),
             _M("m03", "H100 SXM", 1.0, 1e6, done=0)]
    st, now = _fleet(sp, fleet, 3000)
    st = _with_rate(_with_rate(st, "m01", 1e6, now), "m03", 1e6, now)
    acts = decide(sp, st, [], now)
    rel = _of(acts, Release)
    assert [r.machine_key for r in rel] == ["m03"]
    r = rel[0]
    assert "worst value" in r.reason
    assert r.numbers["projection_before_usd"] > sp.budget_usd >= r.numbers["projected_total_usd"]
    assert r.numbers["usd_per_cycle"] == pytest.approx(1.0 / 3600 / 1e6)
    assert r.numbers["budget_usd"] == sp.budget_usd and r.numbers["basis_code"] == 2
    _, projected = _eval_reads(dict(r.numbers))
    assert projected == ["projected_total_usd"]  # one projection per decision for fleet_eval
    assert {a.machine_key for a in _of(acts, Assign)} == {"m01", "m02"}
    assert not _of(acts, Destroy) and not [e for e in _of(acts, Extend) if e.machine_key == "m03"]
    # Busy, the worst finishes its task first (counted at its rate): it is not released, not
    # destroyed and not handed another task. That alone does not bring the projection under
    # the budget, so the next worst -- A, idle -- is released; B, the best, never.
    busy = [fleet[0], fleet[1], _M("m03", "H100 SXM", 1.0, 1e6, done=0, busy="t13")]
    st_b, now_b = _fleet(sp, busy, 3000)
    st_b = _with_rate(_with_rate(st_b, "m01", 1e6, now_b), "m03", 1e6, now_b)
    acts_b = decide(sp, st_b, [], now_b)
    assert [r.machine_key for r in _of(acts_b, Release)] == ["m01"]
    assert not _of(acts_b, Destroy)
    assert {a.machine_key for a in _of(acts_b, Assign)} == {"m02"}
    # within budget: nobody is released for value
    rich = _ospec(n_tasks=14, cycles=1e10, budget_usd=40.0)
    st_r, now_r = _fleet(rich, fleet, 3000)
    st_r = _with_rate(_with_rate(st_r, "m01", 1e6, now_r), "m03", 1e6, now_r)
    assert not _of(decide(rich, st_r, [], now_r), Release)


def test_value_release_never_releases_the_last_ready_machine() -> None:
    """Review fix 1: a booting machine is rated through its model, but it works only once it
    is ready (and may be a dead launch). The last *ready* machine with a rate is never released
    for value, whatever a booting one of a better model promises."""
    sp = _ospec(n_tasks=14, cycles=1e10, budget_usd=5.0)
    fleet = [_M("m01", "RTX 3060", 0.6, 1e6, done=0), _M("m02", "RTX 4090", 0.5, 4e6, done=1)]
    st, now = _fleet(sp, fleet, 3000)
    st = _with_rate(st, "m01", 1e6, now)
    # m02 ended (its model stays measured); m03, a 4090, still boots
    m2 = st.machines["m02"].model_copy(update={"ended_at": _at(2900),
                                               "phase": MachinePhase.ended})
    m3 = MachineRecord(key="m03", instance_id=5999, offer_id=999, vast_machine_id=9999,
                       gpu_name="RTX 4090", offer_dph=0.5, rented_at=_at(2950), slice_usd=0.5,
                       deadline_at=_at(2950 + 3000), phase=MachinePhase.booting)
    st = st.model_copy(update={"machines": {**st.machines, "m02": m2, "m03": m3},
                               "next_machine_index": 4})
    for offers in ([], [_offer(40, 0.5, "RTX 4090"), _offer(41, 0.6, "RTX 3060")]):
        acts = decide(sp, st, offers, now)
        assert not [r for r in _of(acts, Release) if r.machine_key == "m01"]
        assert [a.machine_key for a in _of(acts, Assign)] == ["m01"]
    # once m03 is ready, m01 is no longer the last ready machine: it goes for value
    ready = m3.model_copy(update={"ready_at": _at(2990), "phase": MachinePhase.running})
    st_r = st.model_copy(update={"machines": {**st.machines, "m03": ready}})
    assert [r.machine_key for r in _of(decide(sp, st_r, [], now), Release)] == ["m01"]


def _with_rate(st: FleetState, key: str, cps: float, now: datetime) -> FleetState:
    """Give ``key`` one small verified task (``cps`` x 100 s) ending 100 s after it was ready."""
    m = st.machines[key]
    assert m.ready_at is not None
    tid = f"rate-{key}"
    a = Attempt(n=1, machine_key=key, started_at=m.ready_at,
                ended_at=m.ready_at + timedelta(seconds=100), outcome="ok", cycles=cps * 100)
    tasks = {**st.tasks, tid: TaskRecord(task_id=tid, state=TaskState.verified, attempts=[a])}
    machines = {**st.machines, key: m.model_copy(update={
        "cycles_verified": m.cycles_verified + cps * 100})}
    assert m.ready_at + timedelta(seconds=100) <= now
    return st.model_copy(update={"tasks": tasks, "machines": machines})


def test_idle_machines_take_tasks_fastest_first() -> None:
    sp = _ospec(n_tasks=4, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 1e6), _M("m02", "RTX 4090", 0.5, 4e6),
                          _M("m03", "RTX 3090", 0.3, 2e6)], 1500)
    # three verified, one pending: the fastest machine takes it, the others are released
    (a,) = _of(decide(sp, st, [], now), Assign)
    assert a.machine_key == "m02"


def test_empty_fleet_never_stalls() -> None:
    """The projection says the work cannot be finished within the budget and the allowance is
    spent, but no machine is live and tasks are pending: one is still rented, so the run keeps
    working until the budget itself stops it (a fixed fleet never stalls either)."""
    sp = _ospec(n_tasks=20, cycles=1e12, budget_usd=2.0)
    m = _M("m01", "RTX 3060", 0.2, 1e6, done=0, explore_usd=1.0)
    st, now = _fleet(sp, [m], 1500)
    st = _with_rate(st, "m01", 1e6, now)
    st = st.model_copy(update={"machines": {"m01": st.machines["m01"].model_copy(update={
        "ended_at": _at(1500), "phase": MachinePhase.ended})}})
    (r,) = _of(decide(sp, st, [_offer(30, 0.2, "RTX 3060"), _offer(31, 0.1, "RTX 3070")], now),
               Rent)
    assert r.offer.offer_id == 30 and "fleet is empty" in r.reason


# --------------------------------------------------------------------------------------------
# R30: rank by the binding constraint; R32: dead launches priced


A_SLOW = ("RTX 3060", 0.2, 1e6)  # model, $/h, cycles/s
B_FAST = ("RTX 4090", 0.72, 3e6)  # 3x faster at 1.2x the $ per cycle


def _ab_fleet(sp: FleetSpec, *, a_busy: bool = True) -> tuple[FleetState, datetime]:
    """A measured on a live machine (busy on t0), B measured on one that has ended."""
    a, b = A_SLOW, B_FAST
    st, now = _fleet(sp, [_M("m01", a[0], a[1], a[2], done=0, busy="t0" if a_busy else None),
                          _M("m02", b[0], b[1], b[2], done=0)], 1500)
    st = _with_rate(_with_rate(st, "m01", a[2], now), "m02", b[2], now)
    m02 = st.machines["m02"].model_copy(update={"ended_at": _at(600), "phase": MachinePhase.ended})
    return st.model_copy(update={"machines": {**st.machines, "m02": m02}}), now


AB_OFFERS = [_offer(40, A_SLOW[1], A_SLOW[0]), _offer(41, B_FAST[1], B_FAST[0])]


def test_cap_bound_prefers_faster_machines() -> None:
    """max_machines 2 with one live: a single slot and plenty of budget -- the cap binds, so
    the faster B is rented although A is better value."""
    sp = _ospec(n_tasks=12, cycles=1e10, max_machines=2)
    st, now = _ab_fleet(sp)
    (r,) = _of(decide(sp, st, AB_OFFERS, now), Rent)
    assert r.offer.offer_id == 41 and "cap-bound" in r.reason
    assert r.numbers["regime_code"] == 1
    assert r.numbers["predicted_cps"] == pytest.approx(3e6)
    assert r.numbers["projected_total_usd"] <= sp.budget_usd * (1 - sp.reserve_frac)
    assert not fe.EXPLORE_RE.search(r.reason)


def test_budget_bound_prefers_value() -> None:
    """The same models, many slots, a budget that runs out before them: rank by $ per cycle --
    A, never B (1.2x A's $ per cycle is outside the 10% tie-break)."""
    rich = _ospec(n_tasks=12, cycles=1e10, max_machines=20)
    st, now = _ab_fleet(rich)
    offers = [_offer(40 + i, A_SLOW[1], A_SLOW[0]) for i in range(6)] + [
        _offer(50 + i, B_FAST[1], B_FAST[0]) for i in range(6)]
    # what the projection is with one, two and three A's: the totals do not depend on budget
    totals = [r.numbers["projected_total_usd"] for r in _of(decide(rich, st, offers[:3], now),
                                                             Rent)]
    assert len(totals) == 3 and totals == sorted(totals)
    # a budget whose limit falls between two and three A's
    budget = (totals[1] + totals[2]) / 2 / (1 - rich.reserve_frac)
    sp = _ospec(n_tasks=12, cycles=1e10, max_machines=20, budget_usd=budget)
    rents = _of(decide(sp, st, offers, now), Rent)
    assert [r.offer.gpu_name for r in rents] == ["RTX 3060", "RTX 3060"]
    for r in rents:
        assert "budget-bound" in r.reason and r.numbers["regime_code"] == 0
        assert r.numbers["projected_total_usd"] <= budget * (1 - sp.reserve_frac) + 1e-9
    # The same budget with a single slot: the slot runs out before the money, so it is
    # cap-bound -- B first, but only if it fits; one B projects over this limit, so A.
    (b_only,) = _of(decide(rich, st, offers[6:7], now), Rent)
    assert b_only.numbers["projected_total_usd"] > budget * (1 - rich.reserve_frac)
    sp1 = _ospec(n_tasks=12, cycles=1e10, max_machines=2, budget_usd=budget)
    (one,) = _of(decide(sp1, st, offers, now), Rent)
    assert one.numbers["regime_code"] == 1 and one.offer.gpu_name == "RTX 3060"


def test_value_tie_break_prefers_faster_within_ten_percent() -> None:
    """Budget-bound, an offer within 10% of the best $ per cycle and faster goes first: B's
    model priced to 1.05 x A's $ per cycle (3x faster) before the A's; a C at 2x A's $ per
    cycle is what the money cannot reach."""
    sp = _ospec(n_tasks=12, cycles=1e10, max_machines=20)
    st, now = _ab_fleet(sp)
    upc_a = A_SLOW[1] / A_SLOW[2]
    near = _offer(60, upc_a * B_FAST[2] * 1.05, B_FAST[0])
    a1, a2 = _offer(40, A_SLOW[1], A_SLOW[0]), _offer(41, A_SLOW[1], A_SLOW[0])
    far = _offer(61, upc_a * B_FAST[2] * 2.0, B_FAST[0])
    # plenty of money: the three in speed order, and what each step projects
    rich = _of(decide(sp, st, [a1, a2, near], now), Rent)
    assert [r.offer.offer_id for r in rich] == [60, 40, 41]
    limit = max(r.numbers["projected_total_usd"] for r in rich) + 0.005
    tight = _ospec(n_tasks=12, cycles=1e10, max_machines=20,
                   budget_usd=limit / (1 - sp.reserve_frac))
    rents = _of(decide(tight, st, [a1, a2, near, far], now), Rent)
    assert [r.offer.offer_id for r in rents] == [60, 40, 41]  # C is cut: money ran out first
    assert all(r.numbers["regime_code"] == 0 and "budget-bound" in r.reason for r in rents)


def test_upgrade_swaps_slowest_at_cap_with_headroom() -> None:
    """At the cap with headroom, the slowest machine (idle) is released for a candidate at least
    1.5x faster -- one swap at a time, never mid-task, never near the end."""
    sp = _ospec(n_tasks=20, cycles=1e9, max_machines=2)
    slow = _M("m01", "RTX 3060", 0.2, 1e6)
    fast = _M("m02", "RTX 4090", 0.5, 4e6, busy="t19")
    offers = [_offer(50, 0.5, "RTX 4090")]
    st, now = _fleet(sp, [slow, fast], 1500)
    acts = decide(sp, st, offers, now)
    (rel,) = _of(acts, Release)
    assert rel.machine_key == "m01" and "upgrade" in rel.reason and "cap-bound" in rel.reason
    n = rel.numbers
    assert n["regime_code"] == 1 and n["released_cps"] == pytest.approx(1e6)
    assert n["candidate_cps"] >= 1.5 * n["released_cps"]
    assert n["projected_total_usd"] <= sp.budget_usd * (1 - sp.reserve_frac)
    assert n["work_time_before_s"] > 2 * n["median_boot_s"] + n["candidate_task_s"]
    finish, _ = _eval_reads(dict(n))
    assert finish == ["remaining_work_time_s"]  # the one finish figure: after the swap
    _, projected = _eval_reads(dict(n))
    assert projected == ["projected_total_usd"]
    assert not _of(acts, Rent)  # the slot frees when m01 is gone: max_machines holds
    assert not [a for a in _of(acts, Assign) if a.machine_key == "m01"]
    assert not _of(acts, Destroy)
    # the next ticks: m01 is on its way out (destroyed by id; no second swap, no rent while
    # it is live), then gone -- and B takes the slot
    st2 = apply_action(sp, st, rel, now)
    t2, t3 = now + timedelta(seconds=30), now + timedelta(seconds=60)

    def seen(state: FleetState, at: datetime, seq: int) -> FleetState:
        return apply_observation(state, Observation(
            statuses={"m02": _status("m02", "running", at, "t19", 1, seq=seq)}, results={},
            verified={}, instances_alive={5001}), sp, at)

    st2 = seen(st2, t2, 2)
    acts2 = decide(sp, st2, offers, t2)
    assert [d.machine_key for d in _of(acts2, Destroy)] == ["m01"]
    assert not _of(acts2, Release) and not _of(acts2, Rent)
    for d in _of(acts2, Destroy):
        st2 = apply_action(sp, st2, d, t2, destroy_outcome="confirmed")
    st3 = seen(st2, t3, 3)
    assert st3.machines["m01"].ended_at is not None
    (r,) = _of(decide(sp, st3, offers, t3), Rent)
    assert r.offer.offer_id == 50 and r.numbers["regime_code"] == 1
    # never mid-task: the slowest is busy
    busy = [_M("m01", "RTX 3060", 0.2, 1e6, busy="t18"), fast]
    st_b, now_b = _fleet(sp, busy, 1500)
    assert not _of(decide(sp, st_b, offers, now_b), Release)
    # never near the end: 2 tasks left -- 2e9 cycles at 5e6/s is 400 s, under 2 x 300 s + 250
    sp_end = _ospec(n_tasks=4, cycles=1e9, max_machines=2)
    st_e, now_e = _fleet(sp_end, [slow, _M("m02", "RTX 4090", 0.5, 4e6, busy="t3")], 1500)
    acts_e = decide(sp_end, st_e, offers, now_e)
    assert not _of(acts_e, Release) and [a.machine_key for a in _of(acts_e, Assign)] == ["m01"]
    # not 1.5x faster: no swap
    sp_s = _ospec(n_tasks=20, cycles=1e9, max_machines=2)
    st_s, now_s = _fleet(sp_s, [slow, _M("m02", "RTX 4090", 0.5, 1.4e6, busy="t19")], 2200)
    assert not _of(decide(sp_s, st_s, offers, now_s), Release)
    # one swap at a time: of two slow idle machines only the slowest goes, and a machine still
    # booting (a swap's replacement, say) blocks the next one
    sp3 = _ospec(n_tasks=20, cycles=1e9, max_machines=3)
    two = [slow, _M("m03", "RTX 3060", 0.2, 1.1e6), fast]
    st3, now3 = _fleet(sp3, two, 1500)
    assert [r.machine_key for r in _of(decide(sp3, st3, offers, now3), Release)] == ["m01"]
    booting = st3.machines["m03"].model_copy(update={"ready_at": None,
                                                     "phase": MachinePhase.booting})
    st3b = st3.model_copy(update={"machines": {**st3.machines, "m03": booting}})
    assert not _of(decide(sp3, st3b, offers, now3), Release)


def test_dead_launch_rate_penalises_model() -> None:
    """R32: an addition costs its median boot plus p / (1 - p) boot windows at its price, p the
    model's dead-launch rate this run smoothed toward 0.42 (weight 2). X is 2% better value than Y, but its launches
    keep dying: where X's priced boot crosses the limit and Y's does not, Y is rented. Without
    those dead launches X would be."""
    sp = _ospec(n_tasks=12, cycles=1e10, max_machines=2)
    x, y = ("RTX 3090", 0.49), ("RTX 4090", 0.50)
    st, now = _fleet(sp, [_M("m01", y[0], y[1], 1e6, done=0, busy="t0"),
                          _M("m02", x[0], x[1], 1e6, done=0)], 1500)
    st = _with_rate(_with_rate(st, "m01", 1e6, now), "m02", 1e6, now)
    m02 = st.machines["m02"].model_copy(update={"ended_at": _at(600), "phase": MachinePhase.ended})
    clean = st.model_copy(update={"machines": {**st.machines, "m02": m02}})
    # 30 launches of X that never came up, each living to its boot allowance (priced at ~$0 so
    # the money they cost does not move the comparison)
    dead = {f"d{i:02d}": MachineRecord(
        key=f"d{i:02d}", instance_id=8000 + i, offer_id=800 + i, vast_machine_id=8800 + i,
        gpu_name=x[0], offer_dph=1e-9, rented_at=T0, ended_at=_at(sp.boot_allowance_s + 60),
        slice_usd=1e-9, deadline_at=_at(1300), phase=MachinePhase.ended) for i in range(30)}
    dying = clean.model_copy(update={"machines": {**clean.machines, **dead}})
    ox, oy = _offer(70, x[1], x[0]), _offer(71, y[1], y[0])

    def total(state: FleetState, o: Offer) -> float:
        (r,) = _of(decide(sp, state, [o], now), Rent)
        return float(r.numbers["projected_total_usd"])

    (rx,) = _of(decide(sp, dying, [ox], now), Rent)
    p = (30 + 2 * 0.42) / (31 + 2)
    assert rx.numbers["p_dead"] == pytest.approx(p)
    # R32 amended: a dead launch bills its whole boot window (allowance + destroy lead), so an
    # addition costs its median boot plus p / (1 - p) windows, at its price
    window = sp.boot_allowance_s + 2 * sp.tick_s
    assert rx.numbers["boot_usd"] == pytest.approx(
        x[1] * (rx.numbers["median_boot_s"] + p / (1 - p) * window) / 3600)
    tx, ty = total(dying, ox), total(dying, oy)
    assert tx > ty  # X's boot, priced for its dead launches, outweighs its 2% better value
    budget = (tx + ty) / 2 / (1 - sp.reserve_frac)
    tight = _ospec(n_tasks=12, cycles=1e10, max_machines=2, budget_usd=budget)
    (r,) = _of(decide(tight, dying, [ox, oy], now), Rent)
    assert r.offer.offer_id == 71 and r.numbers["p_dead"] < 0.42
    # the same budget without the dead launches: X, the better value, fits and is rented
    assert total(clean, ox) < ty
    (r0,) = _of(decide(tight, clean, [ox, oy], now), Rent)
    assert r0.offer.offer_id == 70
    # at equal value and speed, the model whose launches live is preferred
    (r_eq,) = _of(decide(sp, dying, [_offer(72, 0.5, x[0]), oy], now), Rent)
    assert r_eq.offer.offer_id == 71


# --------------------------------------------------------------------------------------------
# Phase 1d: R34 warm start, R35 discounted provisional rates, R36 diversify until evidence


WARM_OFFERS = [_offer(100 + i, 0.05 + 0.001 * i, "RTX 3060") for i in range(14)] + [
    _offer(3, 0.07, "RTX 3070"), _offer(6, 0.30, "RTX 4090"), _offer(9, 0.80, "RTX A6000")]


def _opening(sp: FleetSpec) -> tuple[list[Rent], list[Rent]]:
    rents = _of(decide(sp, initial_state(sp), WARM_OFFERS, T0), Rent)
    return rents, [r for r in rents if r.offer.gpu_name == "RTX 3060"]


def test_warm_start_rents_cheapest_model_up_to_open_n() -> None:
    """R34: optimise never opens slower than the fixed fleet it is compared with. Besides the
    spread, the cheapest model is rented up to open_n = min(max_machines // 2, floor(0.25 x
    budget / the first slice of its best offer)) machines in all, the baseline counted -- normal
    rents, cheapest first, never exploration."""
    sp = _ospec(n_tasks=40)  # $50, 20 slots: half the slots binds
    rents, cheap = _opening(sp)
    assert len(cheap) == 10 == sp.max_machines // 2
    assert [r.offer.offer_id for r in cheap] == list(range(100, 110))
    for r in cheap:
        assert not r.explore and not fe.EXPLORE_RE.search(r.reason)
        assert "regime_code" in r.numbers
    assert "baseline" in cheap[0].reason
    assert all("warm start" in r.reason for r in cheap[1:])
    assert cheap[1].numbers["warm_start_n"] == 10
    # the spread keeps its other three models
    assert sorted(r.offer.gpu_name for r in rents if r.explore) == [
        "RTX 3070", "RTX 4090", "RTX A6000"]
    # the money binds: floor(0.25 x $0.50 / $0.0284) = 4 (first slices at the unseen price)
    sp_b = _ospec(n_tasks=40, budget_usd=0.5)
    assert math.floor(0.25 * 0.5 / _first_slice(0.05, sp_b)) == 4
    assert len(_opening(sp_b)[1]) == 4
    # a quarter of the budget pays one first slice: the baseline alone
    rents_1, cheap_1 = _opening(_ospec(n_tasks=40, budget_usd=0.15))
    assert len(rents_1) == len(cheap_1) == 1 and "baseline" in cheap_1[0].reason
    # the slots bind: max_machines 6 gives 3; five tasks leave one slot after the spread's 4
    assert len(_opening(_ospec(n_tasks=40, max_machines=6))[1]) == 3
    rents5, cheap5 = _opening(_ospec(n_tasks=5))
    assert len(rents5) == 5 and len(cheap5) == 2


def test_provisional_rate_discounted_in_ranking_and_projection() -> None:
    """R35: a model rated only by in-task readings is planned at 0.8 x that rate -- in the $ per
    cycle it is ranked by and in the projection -- until its first verified task."""
    sp = _ospec(n_tasks=20, cycles=1e10)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, done=0, busy="t0")], 1500)
    offer = _offer(21, 0.5, "RTX 4090")
    (r,) = _of(decide(sp, st, [offer], now, in_task_rates={"m01": 4e6}), Rent)
    assert r.numbers["basis_code"] == 1
    assert r.numbers["predicted_cps"] == pytest.approx(0.8 * 4e6)
    assert r.numbers["predicted_usd_per_cycle"] == pytest.approx(0.5 / 3600 / (0.8 * 4e6))
    assert r.numbers["fleet_cps"] == pytest.approx(2 * 0.8 * 4e6)
    # its first verified task: the measured rate, undiscounted
    st2 = _with_rate(st, "m01", 4e6, now)
    (r2,) = _of(decide(sp, st2, [offer], now, in_task_rates={"m01": 4e6}), Rent)
    assert r2.numbers["basis_code"] == 2
    assert r2.numbers["predicted_cps"] == pytest.approx(4e6)


def _booting(key: str, gpu: str, dph: float, i: int, sp: FleetSpec, rented_s: float = 0.0,
             explore: bool = False) -> MachineRecord:
    """A machine rented at ``rented_s`` that has not been ready yet."""
    s = _first_slice(dph, sp)
    return MachineRecord(
        key=key, instance_id=6000 + i, offer_id=600 + i, vast_machine_id=9600 + i,
        gpu_name=gpu, offer_dph=dph, rented_at=_at(rented_s), slice_usd=s,
        deadline_at=_at(rented_s + s / dph * 3600 - sp.billing_tail_s),
        explore_usd=s if explore else 0.0, phase=MachinePhase.booting)


def test_diversify_until_two_models_are_verified() -> None:
    """R36: while fewer than two models have a verified rate and a machine of the opening is
    still inside its boot window, no model takes more than half of the free slots -- those the
    opening left, whether still free or rented since -- so the rest wait for a second model's
    evidence. It lapses when the opening's machines are ready or dead, or two models are
    verified."""
    sp = _ospec(n_tasks=40, cycles=1e10, max_machines=12)
    a = [_offer(200 + i, 0.2, "RTX 3060") for i in range(12)]
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 1e6, done=0, busy="t0")], 600)
    st = _with_rate(st, "m01", 1e6, now)
    b = _booting("m02", "RTX 4090", 0.5, 2, sp, explore=True)  # the spread's, booting
    st_b = st.model_copy(update={"machines": {**st.machines, "m02": b}})
    rents = _of(decide(sp, st_b, a, now), Rent)  # 10 free slots: 5 to the one verified model
    assert len(rents) == 5 and all(r.offer.gpu_name == "RTX 3060" for r in rents)
    # Next tick, those five booting: half of the free slots is spent on the model already
    later = {f"m{3 + i:02d}": _booting(f"m{3 + i:02d}", "RTX 3060", 0.2, 3 + i, sp,
                                       rented_s=600) for i in range(5)}
    st_c = st_b.model_copy(update={"machines": {**st_b.machines, **later}})
    assert not _of(decide(sp, st_c, a[5:], now + timedelta(seconds=30)), Rent)
    # lapses: the spread's machine ready, ...
    ready = b.model_copy(update={"ready_at": _at(500), "phase": MachinePhase.idle})
    st_r = st.model_copy(update={"machines": {**st.machines, "m02": ready}})
    assert len(_of(decide(sp, st_r, a, now), Rent)) == 10
    # ... gone, ...
    gone = b.model_copy(update={"ended_at": _at(550), "phase": MachinePhase.ended})
    st_g = st.model_copy(update={"machines": {**st.machines, "m02": gone}})
    assert len(_of(decide(sp, st_g, a, now), Rent)) == 11  # its slot is free too
    # ... past its boot window (dead), ...
    st_d, now_d = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 1e6, done=0, busy="t0")],
                         sp.boot_allowance_s + 2 * sp.tick_s + 30)
    st_d = _with_rate(st_d, "m01", 1e6, now_d)
    long = b.model_copy(update={"slice_usd": 2.0, "deadline_at": _at(9000)})
    st_d = st_d.model_copy(update={"machines": {**st_d.machines, "m02": long}})
    assert len([r for r in _of(decide(sp, st_d, a, now_d), Rent)
                if r.offer.gpu_name == "RTX 3060"]) == 10
    # ... or a second model verified while it boots
    st2, now2 = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 1e6, done=0, busy="t0"),
                            _M("m03", "RTX 3070", 0.25, 1.3e6, done=0, busy="t1")], 600)
    st2 = _with_rate(_with_rate(st2, "m01", 1e6, now2), "m03", 1.3e6, now2)
    st2 = st2.model_copy(update={"machines": {**st2.machines, "m02": b}})
    c = [_offer(300 + i, 0.25, "RTX 3070") for i in range(12)]
    assert len(_of(decide(sp, st2, a + c, now2), Rent)) == 9


# --------------------------------------------------------------------------------------------
# A seeded simulated market


CATALOG = [  # model, base $/h, base cycles/s
    ("RTX 3060", 0.07, 0.6e9), ("RTX 3070", 0.09, 0.9e9), ("RTX 4070", 0.14, 1.3e9),
    ("RTX 3090", 0.18, 1.6e9), ("RTX 4090", 0.35, 3.5e9), ("RTX 5090", 0.60, 5.5e9),
    ("A100 PCIE", 0.80, 4.5e9), ("H100 SXM", 1.90, 8.0e9),
]


FAST_MODEL = "RTX PRO 6000"


@dataclass(frozen=True)
class _Host:
    offer_id: int
    machine_id: int
    gpu: str
    base_dph: float
    cps: float  # its true rate: the model's +-20%
    dead: bool  # never comes up when rented
    boot_s: float
    billed_ratio: float  # Vast bills a little above the offer
    on_s: float  # listed from
    off_s: float  # listed until (someone else rents it)
    phase: float  # price drift


@dataclass
class _Market:
    hosts: list[_Host]
    tasks: int
    cycles: float
    budget: float
    cheapest_model: str

    def offers(self, t_s: float, taken: set[int]) -> list[Offer]:
        """What a search at ``t_s`` returns (refreshed every 120 s): prices drift +-5%."""
        q = 120 * math.floor(t_s / 120)
        out = []
        for h in self.hosts:
            if h.offer_id in taken or not (h.on_s <= q < h.off_s):
                continue
            dph = h.base_dph * (1 + 0.05 * math.sin(q / 1800 + h.phase))
            out.append(_offer(h.offer_id, round(dph, 4), h.gpu, machine_id=h.machine_id))
        return out


def _market(seed: int) -> _Market:
    rng = random.Random(seed)
    hosts: list[_Host] = []
    for name, price, cps in CATALOG:
        p_m, r_m, dead_p = price * rng.uniform(0.7, 1.3), cps * rng.uniform(0.6, 1.4), \
            rng.uniform(0.0, 0.3)
        for _ in range(rng.randint(4, 9)):
            oid = len(hosts) + 1
            late = rng.random() < 0.2
            hosts.append(_Host(
                offer_id=oid, machine_id=50_000 + oid, gpu=name,
                base_dph=p_m * rng.uniform(0.9, 1.15), cps=r_m * rng.uniform(0.8, 1.2),
                dead=rng.random() < dead_p, boot_s=rng.uniform(60, 600),
                billed_ratio=rng.uniform(1.0, 1.04),
                on_s=rng.uniform(600, 6000) if late else 0.0,
                off_s=rng.uniform(1800, 20_000) if rng.random() < 0.3 else math.inf,
                phase=rng.uniform(0, 2 * math.pi),
            ))
    tasks, cycles = rng.randint(40, 80), 4e11
    now0 = [h for h in hosts if h.on_s == 0]
    cheap = min(now0, key=lambda h: h.base_dph)
    model = [h for h in now0 if h.gpu == cheap.gpu]
    rate = sum(h.cps for h in model) / len(model)
    est = tasks * cycles / rate * cheap.base_dph / 3600 + 6 * cheap.base_dph * 1200 / 3600
    factor = rng.uniform(1.3, 3.0)
    if seed % 2:
        # A fast-expensive market (drawn from its own stream, so the even seeds are the phase-1
        # markets unchanged): a model 6-9x the cheapest's speed at 1.1-1.4x its $ per cycle,
        # longer work, and a budget generous enough that the six machines -- not the money --
        # limit the fleet. Long enough that the spread's per-model share fits that model.
        frng = random.Random(10_000 + seed)
        speed, worse = frng.uniform(6.0, 9.0), frng.uniform(1.1, 1.4)
        dead_p = frng.uniform(0.0, 0.3)
        for _ in range(frng.randint(4, 8)):
            oid = len(hosts) + 1
            hosts.append(_Host(
                offer_id=oid, machine_id=50_000 + oid, gpu=FAST_MODEL,
                base_dph=cheap.base_dph * speed * worse * frng.uniform(0.95, 1.1),
                cps=rate * speed * frng.uniform(0.85, 1.15), dead=frng.random() < dead_p,
                boot_s=frng.uniform(60, 600), billed_ratio=frng.uniform(1.0, 1.04), on_s=0.0,
                off_s=math.inf, phase=frng.uniform(0, 2 * math.pi),
            ))
        tasks, cycles = frng.randint(24, 40), 3.6e12
        est = tasks * cycles / rate * cheap.base_dph / 3600 + 6 * cheap.base_dph * 1200 / 3600
        factor = frng.uniform(4.0, 8.0)
    return _Market(hosts, tasks, cycles, round(est * factor, 4), cheap.gpu)


@dataclass
class _Box:
    key: str
    host: _Host
    instance_id: int
    rented_at: float
    billed: float
    told_deadline: float
    gone_at: float | None = None
    release_at: float | None = None
    job: tuple[str, int, float] | None = None  # task, attempt, done at
    seq: int = 0


@dataclass
class _Run:
    finish_s: float | None
    bill: float
    max_committed: float
    models: dict[str, int] = field(default_factory=dict)


def _run_market(mk: _Market, mode: FleetMode, machines: int = 6) -> _Run:
    tick = 30
    sp = FleetSpec(
        run_id=RUN, project="laboratory", command="python x.py",
        tasks=[FleetTask(task_id=f"t{i:03d}", overrides=[], seed=i, cycles=mk.cycles)
               for i in range(mk.tasks)],
        budget_usd=mk.budget, mode=mode, image="img", tick_s=tick,
        accelerators=[mk.cheapest_model] if mode is FleetMode.fixed else None,
        machines=machines if mode is FleetMode.fixed else None, max_machines=machines,
    )
    tail = sp.billing_tail_s
    hosts = {h.offer_id: h for h in mk.hosts}
    st = initial_state(sp)
    boxes: dict[str, _Box] = {}
    results: dict[tuple[str, int], ResultRecord] = {}
    taken: set[int] = set()
    max_committed = 0.0
    finish: float | None = None
    for k in range(4000):
        t = k * tick
        now = _at(t)
        for b in boxes.values():  # the world moves on
            if b.gone_at is None:
                ends = [b.told_deadline] if not b.host.dead else []  # no worker, no watchdog
                if b.release_at is not None:
                    ends.append(b.release_at)
                if ends and min(ends) <= t:
                    b.gone_at = min(ends)
            if b.job is not None:
                task, n, done = b.job
                if done <= (b.gone_at if b.gone_at is not None else t):
                    results[(task, n)] = ResultRecord(
                        task_id=task, attempt=n, machine_key=b.key, exit_code=0,
                        cycles=mk.cycles, started_at=_at(done - 1), ended_at=_at(done), files={},
                        self_check="none")
                    b.job = None
                elif b.gone_at is not None:
                    b.job = None
        statuses: dict[str, MachineStatus | None] = {}
        rates: dict[str, float] = {}
        for b in boxes.values():
            if b.gone_at is not None or b.host.dead:
                continue
            b.seq += 1
            up = t >= b.rented_at + b.host.boot_s
            phase = ("running" if b.job else "idle") if up else "booting"
            statuses[b.key] = MachineStatus.model_validate(dict(
                machine_key=b.key, seq_seen=b.seq, phase=phase,
                task_id=b.job[0] if b.job else None, attempt=b.job[1] if b.job else None,
                cycles_done=None, rate_cps=b.host.cps * 1.05 if b.job else None,
                last_log_line=None, heartbeat_at=now, error=None))
            if b.job:
                rates[b.key] = b.host.cps * 1.05  # the in-task rate leaves out start-up
        alive = {b.instance_id for b in boxes.values() if b.gone_at is None}
        st = apply_observation(st, Observation(
            statuses=statuses, results=dict(results), verified={rk: True for rk in results},
            instances_alive=alive,
            billed_dph={b.key: b.billed for b in boxes.values() if b.gone_at is None},
        ), sp, now)
        acts = decide(sp, st, mk.offers(t, taken), now, in_task_rates=rates)
        for a in acts:
            if isinstance(a, Rent):
                h = hosts[a.offer.offer_id]
                taken.add(h.offer_id)
                key = f"m{st.next_machine_index:02d}"
                iid = 70_000 + st.next_machine_index
                st = apply_action(sp, st, a, now, instance_id=iid)
                boxes[key] = _Box(key, h, iid, t, a.offer.dph_total * h.billed_ratio,
                                  told_deadline=0.0)
            elif isinstance(a, Assign):
                b = boxes[a.machine_key]
                assert b.job is None
                b.job = (a.task_id, a.attempt, t + 20 + mk.cycles / b.host.cps)
                st = apply_action(sp, st, a, now)
            elif isinstance(a, Release):
                boxes[a.machine_key].release_at = t + 10
                st = apply_action(sp, st, a, now)
            elif isinstance(a, Destroy):
                b = boxes[a.machine_key]
                if b.gone_at is None:
                    b.gone_at = t
                st = apply_action(sp, st, a, now, destroy_outcome="confirmed")
            else:
                st = apply_action(sp, st, a, now)
            c = st.committed_usd(now, billing_tail_s=tail)
            max_committed = max(max_committed, c)
            if isinstance(a, StopAll) and a.reason.startswith("all") and not [
                    x for x in st.tasks.values() if x.state is not TaskState.verified]:
                finish = t
        for b in boxes.values():
            b.told_deadline = (st.machines[b.key].deadline_at - T0).total_seconds()
        if st.stopped_reason and all(m.ended_at is not None for m in st.machines.values()):
            break
    else:
        raise AssertionError("the simulated run never ended")
    bill = sum(b.billed * ((b.gone_at if b.gone_at is not None else t) - b.rented_at + tail)
               / 3600 for b in boxes.values())
    models: dict[str, int] = {}
    for b in boxes.values():
        models[b.host.gpu] = models.get(b.host.gpu, 0) + 1
    return _Run(finish, bill, max_committed, models)


def test_simulated_market_finishes_within_budget() -> None:
    """20 seeded markets: 8 GPU models with hidden true rates (each host +-20%), a dead-launch
    probability per model, hosts listed late or taken by others, prices drifting +-5% and
    billed up to 4% over the offer. The odd seeds add a fast-expensive model (6-9x the
    cheapest's speed at 1.1-1.4x its $ per cycle), longer work and a budget 4-8x the fixed
    fleet's cost, so the six machines -- not the money -- limit the fleet (R30's cap-bound
    regime and upgrades); the even seeds are the phase-1 markets. The same tasks and budget
    run in optimise mode (``max_machines`` 6) and as a fixed fleet of 6 of the cheapest-per-hour
    model.

    Never over budget, either way -- the world's own bill, billing tails included. Optimise
    finishes no later than the fixed fleet in at least 7 of the 10 ordinary (even) markets and
    9 of the 10 built for it to win (odd), each half asserted on its own so a strong half
    cannot hide a weak one: a regression guard against an optimiser that does worse than not
    optimising, not a claim about how much better it is."""
    wins = {0: 0, 1: 0}
    rows = []
    for seed in range(20):
        mk = _market(seed)
        opt = _run_market(mk, FleetMode.optimize)
        fix = _run_market(mk, FleetMode.fixed)
        for r in (opt, fix):
            assert r.bill <= mk.budget + 1e-9, (seed, r.bill, mk.budget)
            assert r.max_committed <= mk.budget + 1e-9, (seed, r.max_committed, mk.budget)
        o = opt.finish_s if opt.finish_s is not None else math.inf
        f = fix.finish_s if fix.finish_s is not None else math.inf
        wins[seed % 2] += o <= f
        rows.append((seed, o, f, round(opt.bill, 3), round(fix.bill, 3), mk.budget, opt.models))
    assert wins[0] >= 7, ("ordinary markets", wins, rows)
    assert wins[1] >= 9, ("built-to-win markets", wins, rows)
