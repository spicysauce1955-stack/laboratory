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
import statistics
import sys
import zlib
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import lab.fleet.decide as decide_mod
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
    slice_deadline,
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
from lab.fleet.predict import DEFAULT_BOOT_S, gpu_key, median_boot_s
from lab.fleet.priors import Prior
from lab.fleet.vast import Offer

from fleet_pin import canon_actions, digest, load_optimize_pin, load_pin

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
    assert apply_action(sp, initial_state(sp), r, T0, offer_refused=True).machines == {}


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
    assert median_boot_s(st, now) == 150.0 != DEFAULT_BOOT_S
    assert _of(decide(sp, st, offers, now), Rent) == []
    # 1e9 each: 3e9 cycles = 375 s -- over 2 x 150 s, so it rents (under 2 x 300 s, the default
    # boot would have stopped it)
    sp1 = _ospec(n_tasks=5, cycles=1e9)
    st1, now1 = _fleet(sp1, fleet, 1500)
    assert 2 * median_boot_s(st1, now1) < 3e9 / 8e6 < 2 * DEFAULT_BOOT_S
    assert _of(decide(sp1, st1, offers, now1), Rent)


def test_rents_count_machines_still_booting_in_the_boot_estimate() -> None:
    """Task 14, item 3, in the decisions: two machines booted in 150 s, three more have been
    booting for 600-800 s. A rent's priced boot (R32), its near-end test and R30's work-left
    test use the median of [150, 150, 600, 700, 800] = 600 s, not the 150 s finished boots
    alone read."""
    sp = _ospec(n_tasks=40, cycles=1e10, max_machines=20)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, done=0, ready_s=150.0, busy="t0"),
                          _M("m02", "RTX 4090", 0.5, 4e6, done=0, ready_s=150.0, busy="t1")],
                     1500)
    st = _with_rate(_with_rate(st, "m01", 4e6, now), "m02", 4e6, now)
    boots = {f"m{3 + i:02d}": _booting(f"m{3 + i:02d}", "RTX 4090", 0.5, 3 + i, sp,
                                       rented_s=1500 - age)
             for i, age in enumerate((600, 700, 800))}
    st = st.model_copy(update={"machines": {**st.machines, **boots}, "next_machine_index": 6})
    assert median_boot_s(st, now) == pytest.approx(600)
    rents = _of(decide(sp, st, [_offer(21, 0.5, "RTX 4090")], now), Rent)
    assert rents and rents[0].numbers["median_boot_s"] == pytest.approx(600)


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
    assert not [r for r in _of(acts_e, Release) if r.reason.startswith("upgrade")]
    # (Task 13: the last task is held for m02, which ends it at +499 s against m01's +1000 s)
    assert [(r.machine_key, r.numbers["held_tasks"]) for r in _of(acts_e, Release)] == [
        ("m01", 1.0)]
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


def test_dead_launch_rate_penalises_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """R32: an addition costs its median boot plus p / (1 - p) boot windows at its price, p the
    model's dead-launch rate this run smoothed toward 0.42 (weight 2). X is 2% better value than Y, but its launches
    keep dying: where X's priced boot crosses the limit and Y's does not, Y is rented. Without
    those dead launches X would be. (The per-model price guard is off: the dead launches are
    recorded at ~$0 so their money does not move the comparison, which would make X's offer
    an outlier of its own model.)"""
    monkeypatch.setattr(decide_mod, "MODEL_PRICE_MULT", math.inf)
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
# Task 13: the end of a run -- hand-out by predicted end, backups, supersede, R30 on idle


def _ago(st: FleetState, tid: str, n: int, at: datetime) -> FleetState:
    """``tid`` attempt ``n`` started at ``at`` instead (``_fleet`` starts a busy one 1 s ago)."""
    task = st.tasks[tid]
    atts = [a.model_copy(update={"started_at": at, "heard_at": None}) if a.n == n else a
            for a in task.attempts]
    return st.model_copy(update={"tasks": {**st.tasks, tid: task.model_copy(
        update={"attempts": atts})}})


def _seen(st: FleetState, sp: FleetSpec, at: datetime,
          statuses: dict[str, MachineStatus | None],
          results: dict[tuple[str, int], ResultRecord] | None = None,
          verified: dict[tuple[str, int], bool] | None = None) -> FleetState:
    """One observation of the ``_fleet`` machines (all listed, billed at their offers)."""
    return apply_observation(st, Observation(
        statuses=statuses, results=dict(results or {}), verified=dict(verified or {}),
        instances_alive={m.instance_id for m in st.machines.values()
                         if m.instance_id is not None and m.ended_at is None},
        billed_dph={k: m.offer_dph for k, m in st.machines.items()}), sp, at)


def _res(tid: str, n: int, key: str, at: datetime, *, exit_code: int = 0,
         self_check: str = "none", cycles: float = 1e9,
         start: datetime | None = None) -> ResultRecord:
    """A result ended at ``at`` and started at ``start`` (default: 10 s before). The loop times
    an attempt by the box's own duration from its own start (``ended_at - started_at``), so a
    test that checks when an attempt ended passes the attempt's real start."""
    return ResultRecord(task_id=tid, attempt=n, machine_key=key, exit_code=exit_code,
                        cycles=cycles, started_at=start or at - timedelta(seconds=10),
                        ended_at=at, files={}, self_check=self_check)  # type: ignore[arg-type]


def test_tail_holds_last_task_for_much_faster_busy_machine() -> None:
    """The last pending task, an idle machine 4x slower than a busy one that frees in ~250 s:
    the slow one would end it at +1000 s, the fast one at +499 s -- sooner by more than the
    hold margin (max(25% of 1000 s, 2 ticks) = 250 s). It waits for the fast one; the slow
    one is released, its reason naming the task and the machine it waits for, the predicted
    times in its numbers. When the fast one is idle, it takes the task."""
    sp = _ospec(n_tasks=4, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, busy="t2"),
                          _M("m02", "RTX 3060", 0.2, 1e6)], 3000)
    acts = decide(sp, st, [], now)
    assert not _of(acts, Assign), acts
    (rel,) = _of(acts, Release)
    assert rel.machine_key == "m02" and not rel.strike
    assert "t3" in rel.reason and "m01" in rel.reason
    n = rel.numbers
    assert n["held_tasks"] == 1 and n["regime_code"] in (0.0, 1.0)
    assert n["own_end_s"] == pytest.approx(1000.0)
    assert n["held_end_s"] == pytest.approx(499.0)
    assert n["hold_margin_s"] == pytest.approx(250.0)
    finish, projected = _eval_reads(dict(n))
    assert finish == [] and projected == []  # fleet_eval reads no run finish or total here
    # the fast one delivers and goes idle: it takes the held task
    later = now + timedelta(seconds=250)
    st2 = _seen(st, sp, later, {"m01": _status("m01", "idle", later, seq=2),
                                "m02": _status("m02", "idle", later, seq=2)},
                {("t2", 1): _res("t2", 1, "m01", later)}, {("t2", 1): True})
    st2 = apply_action(sp, st2, rel, later)  # m02 is on its way out
    assert [(a.machine_key, a.task_id) for a in _of(decide(sp, st2, [], later), Assign)] == [
        ("m01", "t3")]


def test_tail_idle_slow_machine_takes_task_when_margin_not_met() -> None:
    """Sooner elsewhere, but not by the margin: the idle machine takes the task."""
    sp = _ospec(n_tasks=4, cycles=1e9)
    # m01 (1.6e6/s, 625 s a task) started t2 400 s ago: free at +225 s, t3 there ends +850 s;
    # m02 ends it at +1000 s; the margin is 250 s, so +850 s is not soon enough to wait for
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 1.6e6, busy="t2"),
                          _M("m02", "RTX 3060", 0.2, 1e6)], 3000)
    st = _ago(st, "t2", 1, now - timedelta(seconds=400))
    acts = decide(sp, st, [], now)
    assert [(a.machine_key, a.task_id) for a in _of(acts, Assign)] == [("m02", "t3")]
    assert not _of(acts, Release)
    # 2 ticks is the floor of the margin: a 200 s task here (25% = 50 s), m01 (100 s a task)
    # free at +45 s ends it at +145 s -- 55 s sooner: enough for 25%, not for 2 x 30 s
    sp2 = _ospec(n_tasks=4, cycles=2e8)
    st2, now2 = _fleet(sp2, [_M("m01", "RTX 4090", 0.5, 2e6, busy="t2"),
                             _M("m02", "RTX 3060", 0.2, 1e6)], 3000)
    st2 = _ago(st2, "t2", 1, now2 - timedelta(seconds=55))
    assert [(a.machine_key, a.task_id) for a in _of(decide(sp2, st2, [], now2), Assign)] == [
        ("m02", "t3")]
    # ... and 65 s sooner is enough
    st3 = _ago(st2, "t2", 1, now2 - timedelta(seconds=65))
    acts3 = decide(sp2, st3, [], now2)
    assert not _of(acts3, Assign) and [r.machine_key for r in _of(acts3, Release)] == ["m02"]


def test_unmeasured_idle_machine_still_takes_a_task() -> None:
    """A machine with no rate at all (an unmeasured model, never ran a task) takes a pending
    task as before, whatever a busy measured machine is predicted to do: it must be measured."""
    sp = _ospec(n_tasks=3, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, busy="t1"),
                          _M("m02", "RTX 5090", 0.6, 1e6, done=0)], 3000)
    acts = decide(sp, st, [], now)
    assert [(a.machine_key, a.task_id) for a in _of(acts, Assign)] == [("m02", "t2")]
    assert not _of(acts, Release)


def test_tail_never_releases_last_ready_machine_with_a_rate() -> None:
    """Holding waits only for a ready machine that is working: never for one still booting
    (it works only once ready and may be a dead launch), nor for a busy one that has gone
    silent. The idle slow machine -- the last ready one with a rate -- takes the task."""
    sp = _ospec(n_tasks=4, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 1e6), _M("m02", "RTX 4090", 0.5, 4e6)],
                     3000)
    # m02 (the 4090 that measured its model) ended; m03, a 4090, still boots
    m2 = st.machines["m02"].model_copy(update={"ended_at": _at(2900),
                                               "phase": MachinePhase.ended})
    m3 = MachineRecord(key="m03", instance_id=5999, offer_id=999, vast_machine_id=9999,
                       gpu_name="RTX 4090", offer_dph=0.5, rented_at=_at(2950), slice_usd=0.5,
                       deadline_at=_at(2950 + 3000), phase=MachinePhase.booting)
    boot = st.model_copy(update={"machines": {**st.machines, "m02": m2, "m03": m3},
                                 "next_machine_index": 4})
    acts = decide(sp, boot, [], now)
    assert [(a.machine_key, a.task_id) for a in _of(acts, Assign)] == [("m01", "t2")]
    assert not [r for r in _of(acts, Release) if r.machine_key == "m01"]
    # a busy 4090 that has gone silent while no status is readable (stalled, not destroyed)
    st2, now2 = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 1e6),
                            _M("m02", "RTX 4090", 0.5, 4e6, busy="t2")], 3000)
    quiet = now2 - timedelta(seconds=sp.lease_s + 30)
    ms = {k: m.model_copy(update={"status_read_at": now2 - timedelta(seconds=2 * sp.tick_s)})
          for k, m in st2.machines.items()}
    ms["m02"] = ms["m02"].model_copy(update={"heard_at": quiet})
    st2 = st2.model_copy(update={"machines": ms})
    acts2 = decide(sp, st2, [], now2)
    assert not _of(acts2, Destroy)  # no status readable anywhere: its slice ends it
    assert [(a.machine_key, a.task_id) for a in _of(acts2, Assign)] == [("m01", "t3")]


def test_tail_never_waits_for_an_attempt_past_its_predicted_end() -> None:
    """A busy machine whose attempt has run past its predicted end is slower than its rate
    says, by an unknown amount: its end is unknown. A task is never held for it (the idle
    machine takes it, as before Task 13) -- else the run waits on it with every idle machine
    released and no rent able to beat a machine that looks free now, for as long as the
    straggler takes (no task timeout by default). With nothing pending, it is the first
    attempt an idle machine backs up -- one whose own task time is below the straggler's
    predicted one (the numbers name how late it is, and no ``running_end_s``)."""
    sp = _ospec(n_tasks=4, cycles=1e9)
    # m01 (4e6/s: 250 s a task) started t2 400 s ago: 150 s past its predicted end
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, busy="t2"),
                          _M("m02", "RTX 3060", 0.2, 1e6)], 3000)
    st = _ago(st, "t2", 1, now - timedelta(seconds=400))
    acts = decide(sp, st, [], now)
    assert [(a.machine_key, a.task_id, a.backup) for a in _of(acts, Assign)] == [
        ("m02", "t3", False)]
    assert not _of(acts, Release)
    # nothing pending: m01 (1000 s a task) overdue on t3, m03 on t4 with 600 s to go: the idle
    # m02 (250 s a task) would beat either, and backs up the overdue t3 first
    sp2 = _ospec(n_tasks=5, cycles=1e9)
    st2, now2 = _fleet(sp2, [_M("m01", "RTX 3060", 0.2, 1e6, busy="t3"),
                             _M("m02", "RTX 4090", 0.5, 4e6),
                             _M("m03", "RTX 3060", 0.2, 1e6, busy="t4")], 4000)
    st2 = _ago(st2, "t3", 1, now2 - timedelta(seconds=1150))
    st2 = _ago(st2, "t4", 1, now2 - timedelta(seconds=400))
    (b,) = _of(decide(sp2, st2, [], now2), Assign)
    assert (b.machine_key, b.task_id, b.backup) == ("m02", "t3", True)
    assert b.reason.startswith("backup of t3 attempt 1 on m01: ")
    assert "150s past its predicted end" in b.reason, b.reason
    assert "running_end_s" not in b.numbers
    assert b.numbers["overdue_s"] == pytest.approx(150.0)
    assert b.numbers["backup_end_s"] == pytest.approx(250.0)
    finish, projected = _eval_reads(dict(b.numbers))
    assert finish == [] and projected == []


def test_overdue_attempt_is_backed_up_only_by_a_machine_faster_than_its_task_time() -> None:
    """An attempt 1 s past its predicted end has an unknown end, but not an unknown speed: its
    machine's predicted task time is still known. An idle machine slower than that would end
    the task later than the straggler was ever expected to -- the backup is no bet on the
    straggler being slow, only money spent: it is not taken, and the idle machine is
    released."""
    sp = _ospec(n_tasks=5, cycles=1e9)
    # m01 (4e6/s: 250 s a task) started t3 251 s ago; the idle m02 takes 752 s a task
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, busy="t3"),
                          _M("m02", "RTX 3070", 0.3, 1.33e6),
                          _M("m03", "RTX 3060", 0.2, 1e6, busy="t4")], 4000)
    st = _ago(st, "t3", 1, now - timedelta(seconds=251))
    st = _ago(st, "t4", 1, now - timedelta(seconds=400))  # 600 s to go: m02 does not beat it
    acts = decide(sp, st, [], now)
    assert not _of(acts, Assign)
    assert [(r.machine_key, r.reason) for r in _of(acts, Release)] == [
        ("m02", "m02 is idle and no task is pending")]
    # a machine faster than m01's rate does take it
    st2, now2 = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, busy="t3"),
                            _M("m02", "RTX 5090", 0.6, 5e6),
                            _M("m03", "RTX 3060", 0.2, 1e6, busy="t4")], 4000)
    st2 = _ago(st2, "t3", 1, now2 - timedelta(seconds=251))
    st2 = _ago(st2, "t4", 1, now2 - timedelta(seconds=400))
    (b,) = _of(decide(sp, st2, [], now2), Assign)
    assert (b.machine_key, b.task_id, b.backup) == ("m02", "t3", True)
    assert b.numbers["overdue_s"] == pytest.approx(1.0)


def test_hold_for_a_machine_whose_paid_life_ends_first_counts_its_extend() -> None:
    """Review probe ``deadline``: the last pending task t3 would end at +499 s on the busy 4090
    m01 and at +1000 s on the idle m02 -- a hold by time alone. But m01's paid life (its
    deadline less the destroy lead) ends at +340 s: it must be extended to take t3. A hold may
    count on that extend when this tick's Extend covers it, or when the extend it needs, at its
    price, fits the projection's headroom (``budget x (1 - reserve_frac)`` less the projected
    total: money the plan does not need). Here the budget is all committed, but m02's slice
    paid an hour more than the plan needs, so the headroom pays m01's $0.0221 -- and releasing
    m02 frees it (stepped to the end, m01 is extended a tick after m02 is gone and ends t3 at
    +520 s). The numbers name what was counted and the headroom it came from."""
    sp = _ospec(n_tasks=4, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, busy="t2"),
                          _M("m02", "RTX 3060", 0.2, 1e6)], 6200)
    ms = dict(st.machines)
    ms["m02"] = ms["m02"].model_copy(update={"slice_usd": 0.2 * 3})  # paid an hour longer
    st = st.model_copy(update={"machines": ms})
    assert slice_deadline(st.machines["m01"], sp.billing_tail_s) == now + timedelta(seconds=400)
    spent = sp.model_copy(update={"budget_usd": st.committed_usd(
        now, billing_tail_s=sp.billing_tail_s)})
    acts = decide(spent, st, [], now)
    assert not _of(acts, Extend) and not _of(acts, Assign)
    (r,) = _of(acts, Release)
    need = (499 - 340) * 0.5 / 3600
    assert r.machine_key == "m02" and (
        "t3 for m01 (+499s; its extend, $0.0221, counted on the projection's headroom)"
        in r.reason), r.reason
    assert r.numbers["held_extend_usd"] == pytest.approx(need)
    assert r.numbers["headroom_usd"] >= need
    # money to extend m01 this tick: its extend covers it, and nothing is counted
    acts = decide(sp, st, [], now)
    assert [e.machine_key for e in _of(acts, Extend)] == ["m01"]
    assert not _of(acts, Assign)
    (r,) = _of(acts, Release)
    assert r.machine_key == "m02" and "t3 for m01 (+499s)" in r.reason, r.reason
    assert "held_extend_usd" not in r.numbers and "headroom_usd" not in r.numbers


def test_hold_needs_the_projection_headroom_for_its_targets_extend() -> None:
    """m01 (a 4090, 1000 s a task) ends t3 at +1999 s, the idle m02 at +4000 s: a hold by
    time. m01's paid life ends at +640 s and it is not due an extend this tick (700 s of slice
    left), so the hold needs (1999 - 640) s of m01 at $0.50/h from the projection's headroom.
    Just short of it, no hold: m02 takes t3. Just enough, t3 is held for m01 and m02 is
    released. Raw unspent budget never counts: only the headroom under the limit rents and
    backups are held to."""
    sp = _ospec(n_tasks=4, cycles=4e9)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, busy="t2"),
                          _M("m02", "RTX 3060", 0.2, 1e6)], 5000)
    tail = sp.billing_tail_s
    ms = dict(st.machines)
    ms["m01"] = ms["m01"].model_copy(update={"slice_usd": 0.5 * (5000 + 700 + tail) / 3600})
    st = st.model_copy(update={"machines": ms})
    assert slice_deadline(st.machines["m01"], tail) == now + timedelta(seconds=700)
    need = (1999 - 640) * 0.5 / 3600
    # the projected total does not depend on the budget: read it off a generous one
    (r,) = _of(decide(sp.model_copy(update={"budget_usd": 5.0}), st, [], now), Release)
    assert r.numbers["held_extend_usd"] == pytest.approx(need)
    total = 5.0 * (1 - sp.reserve_frac) - r.numbers["headroom_usd"]
    committed = st.committed_usd(now, billing_tail_s=tail)
    for frac, held in ((0.999, False), (1.001, True)):
        budget = (total + need * frac) / (1 - sp.reserve_frac)
        assert budget > committed + need  # the unspent budget would pay it either way
        acts = decide(sp.model_copy(update={"budget_usd": budget}), st, [], now)
        assert not _of(acts, Extend)
        if held:
            assert not _of(acts, Assign)
            (r,) = _of(acts, Release)
            assert r.machine_key == "m02" and r.numbers["held_extend_usd"] == pytest.approx(
                need), r.reason
            assert r.numbers["headroom_usd"] == pytest.approx(need * frac)
        else:
            assert not _of(acts, Release)
            assert [(a.machine_key, a.task_id) for a in _of(acts, Assign)] == [("m02", "t3")]


def _tried_world(reserve_frac: float) -> tuple[FleetSpec, FleetState, datetime]:
    """Final review I-A: t2 failed once on m01, which is idle with 7,340 s of paid life; the
    only other rated machine, m02, is busy (t3, 100 s in) with 140 s of paid life past its
    destroy lead. Budget $1.80, all of it committed."""
    sp = _ospec(n_tasks=4, budget_usd=1.8, reserve_frac=reserve_frac)
    st = initial_state(sp)
    tasks = dict(st.tasks)
    tasks["t0"] = TaskRecord(task_id="t0", state=TaskState.verified, attempts=[Attempt(
        n=1, machine_key="m01", started_at=_at(300), ended_at=_at(1300), outcome="ok",
        cycles=1e10)])
    tasks["t1"] = TaskRecord(task_id="t1", state=TaskState.verified, attempts=[Attempt(
        n=1, machine_key="m02", started_at=_at(300), ended_at=_at(1300), outcome="ok",
        cycles=1e10)])
    tasks["t2"] = TaskRecord(task_id="t2", state=TaskState.pending, attempts=[Attempt(
        n=1, machine_key="m01", started_at=_at(1300), ended_at=_at(1400), outcome="failed",
        exit_code=1)])
    tasks["t3"] = TaskRecord(task_id="t3", state=TaskState.assigned, attempts=[Attempt(
        n=1, machine_key="m02", started_at=_at(6300), outcome="running")])
    ms = {
        k: MachineRecord(
            key=k, instance_id=5000 + i, offer_id=100 + i, vast_machine_id=9000 + i,
            gpu_name="RTX 4090", offer_dph=0.3, rented_at=T0, ready_at=_at(300),
            slice_usd=slice_usd, deadline_at=_at(6600),
            phase=MachinePhase.running if busy else MachinePhase.idle)
        for i, (k, busy, slice_usd) in enumerate([("m01", False, 1.2), ("m02", True, 0.6)])
    }
    st = st.model_copy(update={"machines": ms, "tasks": tasks, "next_machine_index": 3})
    now = _at(6400)
    st = apply_observation(st, Observation(
        statuses={"m01": _status("m01", "idle", now), "m02": _status("m02", "running", now,
                                                                     "t3", 1)},
        results={}, verified={}, instances_alive={5000, 5001},
        billed_dph={"m01": 0.3, "m02": 0.3}), sp, now)
    return sp, st, now


def test_hand_out_never_releases_the_only_machine_that_lives_to_take_a_task() -> None:
    """Final review I-A. The hand-out left out the machines a task failed or was lost on
    *before* asking which machines live long enough to take it. With m01 left out (t2 failed
    there) and m02's paid life too short for t2 and its extend over the headroom (a 50%
    reserve puts the projection over its limit), t2 was neither handed out nor held -- and the
    last ``else`` released m01 "as idle and no task is pending", with t2 pending and m01 the
    one machine with life to run it. The preference for an untried machine is applied after
    the life filter now: m01 retries t2. With headroom for m02's extend (no reserve), the
    preference holds as before: t2 is held for m02 and m01 is released, saying that t2 failed
    on it."""
    sp, st, now = _tried_world(reserve_frac=0.5)
    acts = decide(sp, st, [], now)
    assert not _of(acts, Release), acts
    assert [(a.machine_key, a.task_id, a.attempt) for a in _of(acts, Assign)] == [
        ("m01", "t2", 2)]
    sp, st, now = _tried_world(reserve_frac=0.0)
    acts = decide(sp, st, [], now)
    assert not _of(acts, Assign), acts
    (r,) = _of(acts, Release)
    assert r.machine_key == "m01" and "t2 for m02" in r.reason, r.reason
    assert "t2 failed or was lost on m01" in r.reason, r.reason


def _near_death(remaining_s: float) -> tuple[FleetSpec, FleetState, datetime]:
    """Review probe ``neardeath``: t2 runs on the 4090 m01 (40 s to go), t3 is pending, the
    3060 m02 is idle and paid 2 h more than the plan needs; the budget is all committed, so
    m01 can be extended only with money a release frees. m01's slice ends ``remaining_s``
    from now."""
    sp = _ospec(n_tasks=4, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, busy="t2"),
                          _M("m02", "RTX 3060", 0.2, 1e6)], 6200)
    tail = sp.billing_tail_s
    ms = dict(st.machines)
    ms["m01"] = ms["m01"].model_copy(update={
        "slice_usd": 0.5 * (6200 + remaining_s + tail) / 3600})
    ms["m02"] = ms["m02"].model_copy(update={"slice_usd": 0.2 * 4})
    st = _ago(st.model_copy(update={"machines": ms}), "t2", 1, now - timedelta(seconds=210))
    return sp.model_copy(update={"budget_usd": st.committed_usd(
        now, billing_tail_s=tail)}), st, now


def test_hold_counting_an_extend_needs_two_ticks_of_paid_life() -> None:
    """A hold that counts on its target's extend waits for money a release frees: the release
    this tick, its destroy confirmed the next, the extend the tick after. With m01's paid life
    only 15 s past its destroy lead, m02 was released, m01 destroyed at +30 s -- and the fleet
    was empty (with no offer the run stalled, with one it paid another boot). The target must
    have more than two ticks of paid life past its destroy lead: at exactly two (120 s of
    slice, a 60 s lead), m02 takes t3; at 121 s, t3 is held for m01 and the extend lands."""
    sp, st, now = _near_death(120)
    acts = decide(sp, st, [], now)
    assert not _of(acts, Release) and not _of(acts, Extend)
    assert [(a.machine_key, a.task_id) for a in _of(acts, Assign)] == [("m02", "t3")]
    sp, st, now = _near_death(121)
    acts = decide(sp, st, [], now)
    assert not _of(acts, Assign)
    (r,) = _of(acts, Release)
    assert r.machine_key == "m02" and r.numbers["held_extend_usd"] > 0, r.reason
    # stepped to the end, both ways: every task verifies and the run stops
    for remaining, t3_on in ((75, "m02"), (121, "m01")):
        sp, st, now = _near_death(remaining)
        end = _step_world(sp, st, now, {"m01": 4e6, "m02": 1e6},
                          {"m01": ("t2", 1, now + timedelta(seconds=40))})
        assert all(t.state is TaskState.verified for t in end.tasks.values()), end.tasks
        assert [a.machine_key for a in end.tasks["t3"].attempts] == [t3_on], remaining


def test_backup_never_takes_the_money_a_running_attempt_needs() -> None:
    """Review probe ``crowd4``: the last two tasks run on slow machines (t3 4000 s on m02, t4
    3333 s on m03, 1 s in) and the budget leaves $0.30 or $0.50 over what is committed. The idle
    4090 m01 would end t3 1500 s sooner, but a backup costs $0.43 with its billing tail -- and
    when one was granted on time alone, m01 (first by key) took the extend money m02 and m03
    needed, and both tasks were lost. The optimiser before Task 13 released m01 and verified
    all five; so does this one: the backup is refused for money (the release says so) and the
    run verifies everything within the budget. With money to spare, the backup runs."""
    for spare, backed in ((0.3, False), (0.5, False), (2.0, True)):
        sp = _ospec(n_tasks=5, cycles=4e9)
        st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 1.6e6),
                              _M("m02", "RTX 3060", 0.2, 1e6, busy="t3"),
                              _M("m03", "RTX 3070", 0.3, 1.2e6, busy="t4")], 5400)
        sp = sp.model_copy(update={"budget_usd": st.committed_usd(
            now, billing_tail_s=sp.billing_tail_s) + spare})
        first = decide(sp, st, [], now)
        if not backed:
            (r,) = _of(first, Release)
            assert r.machine_key == "m01" and "a backup of t3 (+$0.4306) would take the " \
                "projected total to $" in r.reason, r.reason
        end = _step_world(sp, st, now, {"m01": 1.6e6, "m02": 1e6, "m03": 1.2e6}, {
            "m02": ("t3", 1, now - timedelta(seconds=1) + timedelta(seconds=4e9 / 1e6)),
            "m03": ("t4", 1, now - timedelta(seconds=1) + timedelta(seconds=4e9 / 1.2e6))})
        assert all(t.state is TaskState.verified for t in end.tasks.values()), (spare, end.tasks)
        assert end.stopped_reason is not None and end.stopped_reason.startswith(
            "all 5 tasks terminal"), end.stopped_reason
        assert any(a.backup for a in end.tasks["t3"].attempts) is backed, spare


def test_machine_running_a_backup_is_extended_after_every_other() -> None:
    """Extends share one running total, by machine key. A backup is an extra the run can do
    without: the machine running one is extended last, so its extend can never take the money
    an attempt the run depends on needs. Here the backup runs on m01, the money left covers
    m02's slice and $0.02 more: m02 gets its whole slice, m01 the rest."""
    sp = _ospec(n_tasks=3, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6),
                          _M("m02", "RTX 3060", 0.2, 1e6, busy="t2")], 3000)
    tail = sp.billing_tail_s
    ms = {k: m.model_copy(update={"slice_usd": m.dph * (3000 + 700 + tail) / 3600})
          for k, m in st.machines.items()}  # both slices run out 700 s from now
    st = st.model_copy(update={"machines": ms})
    (b,) = _of(decide(sp, st, [], now), Assign)
    assert (b.machine_key, b.task_id, b.backup) == ("m01", "t2", True)
    st = apply_action(sp, st, b, now)
    t = now + timedelta(seconds=120)  # 580 s left on each: both are due an extend
    st = _seen(st, sp, t, {"m01": _status("m01", "running", t, "t2", 2, seq=2),
                           "m02": _status("m02", "running", t, "t2", 1, seq=2)})
    slice_m02 = 0.2 * sp.slice_s / 3600
    sp2 = sp.model_copy(update={"budget_usd": st.committed_usd(
        t, billing_tail_s=tail) + slice_m02 + 0.02})
    ext = _of(decide(sp2, st, [], t), Extend)
    assert [(e.machine_key, round(e.add_usd, 6)) for e in ext] == [
        ("m02", round(slice_m02, 6)), ("m01", 0.02)], ext


def test_backup_whose_first_attempt_ended_is_extended_in_key_order() -> None:
    """A backup is extended last only while another attempt of its task is in flight. Here m01
    backs up t3; then t3's first attempt, on m02, fails. m01's attempt is now the only one t3
    has -- the run depends on it -- so it is extended in key order, before m03's."""
    sp = _ospec(n_tasks=5, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6),
                          _M("m02", "RTX 3060", 0.2, 1e6, busy="t3"),
                          _M("m03", "RTX 3060", 0.2, 1e6, busy="t4")], 6000)
    tail = sp.billing_tail_s
    ms = {k: m.model_copy(update={"slice_usd": m.dph * (6000 + 700 + tail) / 3600})
          for k, m in st.machines.items()}  # every slice runs out 700 s from now
    st = st.model_copy(update={"machines": ms})
    (b,) = _of(decide(sp, st, [], now), Assign)
    assert (b.machine_key, b.task_id, b.backup) == ("m01", "t3", True)
    st = apply_action(sp, st, b, now)
    t = now + timedelta(seconds=120)  # 580 s left on each: all are due an extend
    st = _seen(st, sp, t, {"m01": _status("m01", "running", t, "t3", 2, seq=2),
                           "m02": _status("m02", "idle", t, seq=2),
                           "m03": _status("m03", "running", t, "t4", 1, seq=2)},
               results={("t3", 1): _res("t3", 1, "m02", t, exit_code=1)})
    assert [a.outcome for a in st.tasks["t3"].attempts] == ["failed", "running"]
    slice_m01 = 0.5 * sp.slice_s / 3600
    sp2 = sp.model_copy(update={"budget_usd": st.committed_usd(
        t, billing_tail_s=tail) + slice_m01 + 0.02})
    ext = _of(decide(sp2, st, [], t), Extend)
    assert [(e.machine_key, round(e.add_usd, 6)) for e in ext] == [
        ("m01", round(slice_m01, 6)), ("m03", 0.02)], ext


def _step_world(sp: FleetSpec, st: FleetState, now: datetime, cps: dict[str, float],
                jobs: dict[str, tuple[str, int, datetime]], ticks: int = 400) -> FleetState:
    """A small deterministic world run from a hand-built state until the run stops: every 30 s
    each machine reports running (its job not yet ended) or idle, every result is verified, a
    machine past its deadline is gone, and an assigned task takes its cycles at the machine's
    ``cps``. ``jobs``: machine -> (task, attempt, when it ends)."""
    cycles = {t.task_id: t.cycles for t in sp.tasks}
    gone: set[str] = set()
    results: dict[tuple[str, int], ResultRecord] = {}
    job = dict(jobs)
    for i in range(ticks):
        t = now + timedelta(seconds=30 * i)
        for k, (tid, n, end) in list(job.items()):
            if k in gone:
                del job[k]
            elif end <= t:
                start = next(x.started_at for x in st.tasks[tid].attempts if x.n == n)
                results[(tid, n)] = _res(tid, n, k, end, cycles=cycles[tid], start=start)
                del job[k]
        gone |= {k for k, m in st.machines.items() if m.ended_at is None and m.deadline_at <= t}
        st = apply_observation(st, Observation(
            statuses={k: _status(k, "running" if k in job else "idle", t,
                                 *(job[k][:2] if k in job else (None, None)), seq=10 + i)
                      for k in st.machines if k not in gone},
            results=dict(results), verified={r: True for r in results},
            instances_alive={m.instance_id for k, m in st.machines.items()
                             if k not in gone and m.instance_id is not None},
            billed_dph={k: m.offer_dph for k, m in st.machines.items()}), sp, t)
        for a in decide(sp, st, [], t):
            if isinstance(a, (Release, Destroy)):
                gone.add(a.machine_key)
            if isinstance(a, Assign):
                job[a.machine_key] = (a.task_id, a.attempt,
                                      t + timedelta(seconds=cycles[a.task_id] / cps[a.machine_key]))
            st = (apply_action(sp, st, a, t, destroy_outcome="confirmed")
                  if isinstance(a, Destroy) else apply_action(sp, st, a, t))
        assert st.spent_usd(t, billing_tail_s=sp.billing_tail_s) <= sp.budget_usd + 1e-9
        if st.stopped_reason:
            return st
    raise AssertionError("the run did not stop")


def _backup_world(slow_cps: float = 1e6) -> tuple[FleetSpec, FleetState, datetime]:
    """The last task, t2, runs on m01 (started 1 s ago); m02, a 4x faster 4090, is idle."""
    sp = _ospec(n_tasks=3, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.2, slow_cps, busy="t2"),
                          _M("m02", "RTX 4090", 0.5, 4e6)], 3000)
    return sp, st, now


def test_backup_attempt_on_idle_fast_machine_when_nothing_pending() -> None:
    """Nothing pending; the idle 4090 would end t2 at +250 s, m01 at +999 s: 749 s sooner,
    more than the margin (max(25% of 250 s, 2 ticks) = 62.5 s). m02 takes a backup attempt
    instead of being released; the Assign says so and carries both predicted ends."""
    sp, st, now = _backup_world()
    acts = decide(sp, st, [], now)
    assert not _of(acts, Release)
    (a,) = _of(acts, Assign)
    assert (a.machine_key, a.task_id, a.attempt, a.backup) == ("m02", "t2", 2, True)
    assert "backup of t2 attempt 1 on m01" in a.reason
    assert a.numbers["backup"] == 1.0
    assert a.numbers["backup_end_s"] == pytest.approx(250.0)
    assert a.numbers["running_end_s"] == pytest.approx(999.0)
    assert a.numbers["hold_margin_s"] == pytest.approx(62.5)
    assert _eval_reads(dict(a.numbers)) == ([], [])
    st2 = apply_action(sp, st, a, now)
    t2 = st2.tasks["t2"]
    assert t2.state is TaskState.assigned
    assert [(x.n, x.machine_key, x.outcome, x.backup) for x in t2.attempts] == [
        (1, "m01", "running", False), (2, "m02", "running", True)]
    # not soon enough: m01 started 900 s ago, so it ends t2 at +99 s -- no backup, m02 goes
    late = _ago(st, "t2", 1, now - timedelta(seconds=900))
    acts2 = decide(sp, late, [], now)
    assert not _of(acts2, Assign)
    assert [r.machine_key for r in _of(acts2, Release)] == ["m02"]


def test_at_most_one_backup_per_task_and_within_max_attempts() -> None:
    sp, st, now = _backup_world()
    (a,) = _of(decide(sp, st, [], now), Assign)
    st2 = apply_action(sp, st, a, now)
    # a third, idle, fast machine: t2 has its backup already (two attempts in flight)
    m3 = st2.machines["m02"].model_copy(update={
        "key": "m03", "instance_id": 5002, "offer_id": 102, "vast_machine_id": 9002,
        "phase": MachinePhase.idle})
    st3 = st2.model_copy(update={"machines": {**st2.machines, "m03": m3}})
    acts3 = decide(sp, st3, [], now)
    assert not _of(acts3, Assign) and [r.machine_key for r in _of(acts3, Release)] == ["m03"]
    # one backup in all: it failed on m02 (its own fault), m01's attempt still runs -- no
    # second backup, and the failed backup does not count against max_attempts
    t2 = st2.tasks["t2"]
    failed = [x.model_copy(update={"outcome": "failed", "ended_at": now, "exit_code": 1})
              if x.n == 2 else x for x in t2.attempts]
    st4 = st3.model_copy(update={"tasks": {**st3.tasks, "t2": t2.model_copy(
        update={"attempts": failed})}})
    acts4 = decide(sp, st4, [], now)
    assert not _of(acts4, Assign)
    # m01's attempt is then lost too (its worker stopped naming it for a lease): with
    # max_attempts 2, only the one attempt of its own counts
    sp2 = _ospec(n_tasks=3, cycles=1e9, max_attempts=2)
    st5 = st4
    for i in range(1, sp2.lease_s // sp2.tick_s + 3):  # a tick at a time: no loop gap
        at = now + timedelta(seconds=i * sp2.tick_s)
        st5 = _seen(st5, sp2, at, {k: _status(k, "idle", at, seq=9 + i) for k in st4.machines})
    assert [x.outcome for x in st5.tasks["t2"].attempts] == ["lost", "failed"]
    assert st5.tasks["t2"].state is TaskState.pending  # not failed: the backup was extra
    at5 = now + timedelta(seconds=(sp2.lease_s // sp2.tick_s + 2) * sp2.tick_s)
    (again,) = [x for x in _of(decide(sp2, st5, [], at5), Assign) if x.task_id == "t2"]
    assert again.attempt == 3 and not again.backup  # its reason does not read "3 of at most 2"
    assert "t2 attempt 3 of at most 3 (its backup not counted)" in again.reason, again.reason
    # within max_attempts: t2's first attempt failed elsewhere and its second runs on m01;
    # a backup would be attempt 3 of at most 2
    t2b = st.tasks["t2"]
    first = Attempt(n=1, machine_key="m09", started_at=_at(500), ended_at=_at(600),
                    outcome="failed", exit_code=1)
    second = t2b.attempts[0].model_copy(update={"n": 2})
    st6 = st.model_copy(update={"tasks": {**st.tasks, "t2": t2b.model_copy(
        update={"attempts": [first, second]})}})
    assert not _of(decide(sp2, st6, [], now), Assign)
    assert _of(decide(sp, st6, [], now), Assign)  # max_attempts 3: attempt 3 is allowed
    # two slow tasks, two idle fast machines: the fastest backs up the latest-ending one
    sp3 = _ospec(n_tasks=6, cycles=1e9)
    st7, now7 = _fleet(sp3, [_M("m01", "RTX 3060", 0.2, 1e6, busy="t4"),
                             _M("m02", "RTX 3070", 0.25, 1.2e6, busy="t5"),
                             _M("m03", "RTX 4090", 0.5, 4e6), _M("m04", "RTX 3090", 0.4, 3e6)],
                       6000)
    got = {(x.machine_key, x.task_id, x.backup) for x in _of(decide(sp3, st7, [], now7), Assign)}
    assert got == {("m03", "t4", True), ("m04", "t5", True)}


def test_first_ok_supersedes_other_attempt_no_strike_no_failure() -> None:
    """The backup verifies first: m01's attempt is superseded (ended now; never a failure, a
    loss, a strike, a rate sample or verified cycles), the task is verified, and m01 is idle
    whatever its worker still reports -- a later status naming the superseded attempt does
    not revive it, nor make the machine busy, silent or struck."""
    sp, st, now = _backup_world()
    s1 = st.tasks["t2"].attempts[0].started_at  # the box's own start of attempt 1
    # m01 failed one task before (not elsewhere): one more failure or loss would release it
    st = st.model_copy(update={"tasks": {**st.tasks, "t9": TaskRecord(
        task_id="t9", state=TaskState.pending, attempts=[Attempt(
            n=1, machine_key="m01", started_at=_at(2000), ended_at=_at(2100),
            outcome="failed", exit_code=1)])}})
    st = _seen(st, sp, now + timedelta(seconds=1),
               {"m01": _status("m01", "running", now, "t2", 1, seq=2),
                "m02": _status("m02", "idle", now, seq=2)})
    assert st.machines["m01"].consecutive_task_failures == 1
    (a,) = _of(decide(sp, st, [], now), Assign)
    st = apply_action(sp, st, a, now)
    before = st.machines["m01"].cycles_verified
    t1 = now + timedelta(seconds=260)
    st = _seen(st, sp, t1, {"m01": _status("m01", "running", t1, "t2", 1, seq=3),
                            "m02": _status("m02", "idle", t1, seq=3)},
               {("t2", 2): _res("t2", 2, "m02", t1, start=now)}, {("t2", 2): True})
    t2 = st.tasks["t2"]
    assert t2.state is TaskState.verified
    assert [(x.n, x.outcome) for x in t2.attempts] == [(1, "superseded"), (2, "ok")]
    assert t2.attempts[0].ended_at == t1
    m1 = st.machines["m01"]
    assert m1.phase is MachinePhase.idle and m1.consecutive_task_failures == 1
    assert m1.cycles_verified == before
    assert st.verified_cycles() == pytest.approx(3e9)  # t0, t1, t2 once
    acts = decide(sp, st, [], t1)  # every task is verified: the run stops, nobody is struck
    assert isinstance(acts[0], StopAll) and "3 verified, 0 failed" in acts[0].reason
    assert all(not getattr(x, "strike", False) for x in acts)
    # its worker still says it runs t2/1: not revived, not busy, not silent
    t3 = t1 + timedelta(seconds=30)
    st2 = _seen(st, sp, t3, {"m01": _status("m01", "running", t3, "t2", 1, seq=4),
                             "m02": _status("m02", "idle", t3, seq=4)},
                {("t2", 1): _res("t2", 1, "m01", t3, start=s1)}, {("t2", 1): True})
    assert [x.outcome for x in st2.tasks["t2"].attempts] == ["superseded", "ok"]
    assert st2.machines["m01"].phase is MachinePhase.idle
    assert st2.machines["m01"].heard_at == t3 and st2.machines["m01"].cycles_verified == before
    # the other way round: the original verifies first and the backup is superseded
    st3 = _seen(apply_action(sp, _backup_world()[1], a, now), sp, t1,
                {"m01": _status("m01", "idle", t1, seq=3),
                 "m02": _status("m02", "running", t1, "t2", 2, seq=3)},
                {("t2", 1): _res("t2", 1, "m01", t1, start=s1)}, {("t2", 1): True})
    assert [(x.n, x.outcome) for x in st3.tasks["t2"].attempts] == [(1, "ok"), (2, "superseded")]
    assert st3.machines["m02"].phase is MachinePhase.idle
    # both verified in one observation: one is the task's, the other superseded
    st4 = _seen(apply_action(sp, _backup_world()[1], a, now), sp, t1,
                {"m01": _status("m01", "idle", t1, seq=3),
                 "m02": _status("m02", "idle", t1, seq=3)},
                {("t2", 1): _res("t2", 1, "m01", t1, start=s1),
                 ("t2", 2): _res("t2", 2, "m02", t1, start=now)},
                {("t2", 1): True, ("t2", 2): True})
    assert sorted(x.outcome or "" for x in st4.tasks["t2"].attempts) == ["ok", "superseded"]
    assert st4.verified_cycles() == pytest.approx(3e9)
    # the original's result landed but is still being checked when the backup verifies: it is
    # superseded too, ended now (the brief's ``ended_at = now``), its check's verdict unread
    up = now + timedelta(seconds=200)
    st5 = _seen(apply_action(sp, _backup_world()[1], a, now), sp, up,
                {"m01": _status("m01", "idle", up, seq=3),
                 "m02": _status("m02", "running", up, "t2", 2, seq=3)},
                {("t2", 1): _res("t2", 1, "m01", up, start=s1)}, {})
    assert [(x.outcome, x.ended_at) for x in st5.tasks["t2"].attempts] == [
        ("running", up), ("running", None)]
    st5 = _seen(st5, sp, t1, {"m01": _status("m01", "idle", t1, seq=4),
                              "m02": _status("m02", "idle", t1, seq=4)},
                {("t2", 2): _res("t2", 2, "m02", t1, start=now)}, {("t2", 2): True})
    assert [(x.outcome, x.ended_at) for x in st5.tasks["t2"].attempts] == [
        ("superseded", t1), ("ok", t1)]


def test_superseded_machine_is_idle_and_gets_new_assignment() -> None:
    """m01 (2e6/s) runs t2; the backup on m02 (4e6/s) verifies first while two tasks wait.
    m01 is idle at once -- its worker still reports t2/1 -- and is handed the next task (a
    new assignment, which is what makes its worker drop the superseded run)."""
    sp = _ospec(n_tasks=5, cycles=1e9)
    # (now 800 s: m02 has been idle only since 550 s -- a measured rate counts idle time too)
    st, now = _fleet(sp, [_M("m01", "RTX 3070", 0.3, 2e6, busy="t2"),
                          _M("m02", "RTX 4090", 0.5, 4e6)], 800)
    # t3 and t4 are held back as if handed out later: backups come only with nothing pending
    st = st.model_copy(update={"tasks": {k: v for k, v in st.tasks.items()
                                         if k not in ("t3", "t4")}})
    (a,) = _of(decide(sp.model_copy(update={"tasks": sp.tasks[:3]}), st, [], now), Assign)
    assert a.backup
    st = apply_action(sp, st, a, now)
    t1 = now + timedelta(seconds=260)
    st = _seen(st, sp, t1, {"m01": _status("m01", "running", t1, "t2", 1, seq=2),
                            "m02": _status("m02", "idle", t1, seq=2)},
               {("t2", 2): _res("t2", 2, "m02", t1)}, {("t2", 2): True})
    assert st.machines["m01"].phase is MachinePhase.idle
    got = sorted((x.machine_key, x.task_id) for x in _of(decide(sp, st, [], t1), Assign))
    assert got == [("m01", "t4"), ("m02", "t3")]


def test_wrong_first_result_leaves_backup_running() -> None:
    """The original's result comes first and is wrong (or failed): its machine is dealt with
    as ever, and the backup simply runs on."""
    for kind in ("wrong", "failed"):
        sp, st, now = _backup_world()
        (a,) = _of(decide(sp, st, [], now), Assign)
        st = apply_action(sp, st, a, now)
        t1 = now + timedelta(seconds=100)
        r = _res("t2", 1, "m01", t1, exit_code=1 if kind == "failed" else 0,
                 self_check="failed" if kind == "wrong" else "none")
        st = _seen(st, sp, t1, {"m01": _status("m01", "idle", t1, seq=2),
                                "m02": _status("m02", "running", t1, "t2", 2, seq=2)},
                   {("t2", 1): r}, {})
        t2 = st.tasks["t2"]
        assert [(x.n, x.outcome) for x in t2.attempts] == [(1, kind), (2, "running")]
        assert t2.state is TaskState.assigned
        acts = decide(sp, st, [], t1)
        assert not [x for x in _of(acts, Assign) if x.machine_key == "m02"]
        if kind == "wrong":
            assert [(d.machine_key, d.strike) for d in _of(acts, Destroy)] == [("m01", True)]


def test_upgrade_weighs_slowest_idle_machine() -> None:
    """R30 on the slowest *idle* measured machine: the slowest of all (m01) is busy, so the
    next slowest, m02 -- idle and 4x slower than the candidate -- is released for the swap."""
    sp = _ospec(n_tasks=20, cycles=1e9, max_machines=3)
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 0.8e6, busy="t19"),
                          _M("m02", "RTX 3060", 0.2, 1e6),
                          _M("m03", "RTX 4090", 0.5, 4e6, busy="t18")], 1600)
    acts = decide(sp, st, [_offer(50, 0.5, "RTX 4090")], now)
    (rel,) = _of(acts, Release)
    assert rel.machine_key == "m02" and rel.reason.startswith("upgrade")
    assert rel.numbers["released_cps"] == pytest.approx(1e6)
    assert rel.numbers["speedup"] == pytest.approx(4.0)
    assert not [x for x in _of(acts, Assign) if x.machine_key == "m02"]
    # the rest of R30 holds: not 1.5x faster than that machine -> no swap
    st2, now2 = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 0.8e6, busy="t19"),
                            _M("m02", "RTX 3060", 0.2, 3e6),
                            _M("m03", "RTX 4090", 0.5, 4e6, busy="t18")], 1600)
    assert not _of(decide(sp, st2, [_offer(50, 0.5, "RTX 4090")], now2), Release)


def test_old_state_without_superseded_loads() -> None:
    """A state saved before Task 13 (no ``backup`` field, no superseded outcome) loads, and a
    new one round-trips."""
    old = {
        "spec_digest": "x", "next_machine_index": 2,
        "machines": {}, "tasks": {"t0": {"task_id": "t0", "state": "verified", "attempts": [
            {"n": 1, "machine_key": "m01", "started_at": "2026-12-17T12:00:00Z",
             "ended_at": "2026-12-17T12:05:00Z", "outcome": "ok", "cycles": 1e9,
             "exit_code": 0, "heard_at": None}]}},
    }
    st = FleetState.model_validate(old)
    assert st.tasks["t0"].attempts[0].backup is False
    new = st.model_copy(update={"tasks": {"t0": st.tasks["t0"].model_copy(update={"attempts": [
        *st.tasks["t0"].attempts,
        Attempt(n=2, machine_key="m02", started_at=T0, ended_at=_at(60), outcome="superseded",
                backup=True)]})}})
    again = FleetState.model_validate_json(new.model_dump_json())
    assert [(a.outcome, a.backup) for a in again.tasks["t0"].attempts] == [
        ("ok", False), ("superseded", True)]


# --------------------------------------------------------------------------------------------
# Task 14: never overpay for speed (the cap-bound value ceiling), backups by earliest finish


L3060 = ("RTX 3060 Laptop GPU", 0.12, 1.89e8)  # model, $/h, cycles/s (Task 13-live, run 2)
S1660 = ("GTX 1660 SUPER", 0.064, 1.057e8)


def _skips(actions: list) -> list:  # type: ignore[type-arg]
    """The tick's ``Skip`` decisions (Task 14): a choice the decision core did not make."""
    return [a for a in actions if type(a).__name__ == "Skip"]


def _upc(dph: float, cps: float) -> float:
    return dph / 3600 / cps


def _run2_fleet(sp: FleetSpec, s1660_dph: float = S1660[1]) -> tuple[FleetState, datetime]:
    """Run 2 of Task 13-live at 06:09:46, in small: a 3060 laptop and a 1660 S measured, both
    busy, the fleet's average about $1.7e-4 per 1e9 cycles."""
    st, now = _fleet(sp, [_M("m01", *L3060, done=0, busy="t0"),
                          _M("m02", S1660[0], s1660_dph, S1660[2], done=0, busy="t1")], 1500)
    return _with_rate(_with_rate(st, "m01", L3060[2], now), "m02", S1660[2], now), now


RUN2_REF = (L3060[1] + S1660[1]) / 3600 / (L3060[2] + S1660[2])


def test_cap_bound_skips_offer_over_value_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run 2's shape: cap-bound with three free slots, the faster model with no offer left, and
    three offers of the measured 1660 S at $0.064, $0.175 and $1.478/h -- one model, one
    predicted speed. Ranked by speed alone they were taken cheapest first with no upper limit,
    the last at 23x the first's $ per cycle. With the value ceiling (3 x the planned fleet's
    $ per cycle) the $1.478 offer is not rented, and the tick's decisions say so once. (The per-model price guard, which keeps
    that offer out before any ranking -- pre-review fix --, is switched off here to test the
    ceiling on its own; test_model_price_guard_excludes_run2_outlier has the two together.)"""
    monkeypatch.setattr(decide_mod, "MODEL_PRICE_MULT", math.inf)
    sp = _ospec(n_tasks=40, cycles=1e11, max_machines=5)
    st, now = _run2_fleet(sp)
    assert RUN2_REF * 1e9 == pytest.approx(1.734e-4, rel=1e-3)
    offers = [_offer(60, 0.064, S1660[0]), _offer(61, 0.175, S1660[0]),
              _offer(62, 1.478, S1660[0])]
    acts = decide(sp, st, offers, now)
    rents = _of(acts, Rent)
    assert [r.offer.offer_id for r in rents] == [60, 61]
    for r in rents:
        assert r.reason.startswith("cap-bound, fastest predicted") and r.numbers["regime_code"] == 1
        assert r.numbers["cap_value_ref_upc"] == pytest.approx(RUN2_REF)
        assert r.numbers["cap_value_mult"] == 3.0
        assert r.numbers["predicted_usd_per_cycle"] <= 3.0 * RUN2_REF
    (sk,) = _skips(acts)
    n = sk.numbers
    assert n["cap_value_skipped"] == 1
    assert n["cap_value_skipped_upc"] == pytest.approx(_upc(1.478, S1660[2]))
    assert n["cap_value_ref_upc"] == pytest.approx(RUN2_REF)
    assert n["cap_value_mult"] == 3.0 and n["regime_code"] == 1
    assert "offer 62" in sk.reason and "value ceiling" in sk.reason, sk.reason
    assert _eval_reads(dict(n)) == ([], [])
    assert acts[-1] is sk  # one line per tick, after the rents
    # without the ceiling (c421f8b), the $1.478 offer is the third rent
    monkeypatch.setattr(decide_mod, "CAP_VALUE_MULT", math.inf)
    free = decide(sp, st, offers, now)
    assert [r.offer.offer_id for r in _of(free, Rent)] == [60, 61, 62]
    assert not _skips(free)


def test_cap_bound_rents_cheap_slow_offer_under_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ceiling bounds $ per cycle, not speed: with the faster model's only offer at 10x its
    usual price (over the ceiling), the free slot goes to the slower model's cheap offer, well
    within it. An empty slot is the answer only when nothing under the ceiling is left. (The
    per-model price guard is off: it would drop the 10x offer first.)"""
    monkeypatch.setattr(decide_mod, "MODEL_PRICE_MULT", math.inf)
    sp = _ospec(n_tasks=40, cycles=1e11, max_machines=3)
    st, now = _run2_fleet(sp)
    dear = _offer(70, 1.2, L3060[0])  # 10x the 3060 laptop's $0.12
    cheap = _offer(71, 0.07, S1660[0])
    acts = decide(sp, st, [dear, cheap], now)
    (r,) = _of(acts, Rent)
    assert r.offer.offer_id == 71 and r.numbers["regime_code"] == 1
    (sk,) = _skips(acts)
    assert sk.numbers["cap_value_skipped"] == 1
    assert sk.numbers["cap_value_skipped_upc"] == pytest.approx(_upc(1.2, L3060[2]))
    # nothing under the ceiling: the slot stays empty this tick, and the log says why
    acts2 = decide(sp, st, [dear], now)
    assert not _of(acts2, Rent)
    assert [s.numbers["cap_value_skipped"] for s in _skips(acts2)] == [1]
    # without the ceiling the dear, fast offer is taken
    monkeypatch.setattr(decide_mod, "CAP_VALUE_MULT", math.inf)
    assert [x.offer.offer_id for x in _of(decide(sp, st, [dear, cheap], now), Rent)] == [70]


def test_value_ceiling_reference_without_fleet_rate_is_best_candidate() -> None:
    """No planned machine has a rate (the only live one is an unmeasured model still booting),
    but two models were measured on machines that have ended: the reference is the best $ per
    cycle among the tick's candidates. The 4090 at 5x the 3060's $ per cycle is over 3x it; at
    2.5x it is not, and is rented first (cap-bound: the faster)."""
    sp = _ospec(n_tasks=40, cycles=1e10, max_machines=2)
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.05, 1e6, done=0),
                          _M("m02", "RTX 4090", 1.0, 4e6, done=0)], 1500)
    st = _with_rate(_with_rate(st, "m01", 1e6, now), "m02", 4e6, now)
    ended = {k: m.model_copy(update={"ended_at": _at(1400), "phase": MachinePhase.ended})
             for k, m in st.machines.items()}
    boot = _booting("m03", "RTX 5090", 0.6, 3, sp, rented_s=1400)
    st = st.model_copy(update={"machines": {**ended, "m03": boot}, "next_machine_index": 4})
    best = _upc(0.05, 1e6)
    a, b5, b25 = (_offer(80, 0.05, "RTX 3060"), _offer(81, 0.05 * 5 * 4, "RTX 4090"),
                  _offer(82, 0.05 * 2.5 * 4, "RTX 4090"))
    acts = decide(sp, st, [a, b5], now)
    (r,) = _of(acts, Rent)
    assert r.offer.offer_id == 80 and r.numbers["regime_code"] == 1
    assert r.numbers["cap_value_ref_upc"] == pytest.approx(best)
    (sk,) = _skips(acts)
    assert sk.numbers["cap_value_ref_upc"] == pytest.approx(best)
    assert sk.numbers["cap_value_skipped_upc"] == pytest.approx(5 * best)
    assert "no planned machine has a rate" in sk.reason, sk.reason
    (r2,) = _of(decide(sp, st, [a, b25], now), Rent)
    assert r2.offer.offer_id == 82


def test_upgrade_refuses_offer_over_value_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    """R30's upgrade at the cap: the fastest candidate (a measured 5090 at $4/h, 3.6x the
    fleet's $ per cycle) is over the ceiling, so the swap is to the 4090 at $0.50 instead; with
    the 5090 alone no swap is made, and the log says what the ceiling skipped. (The per-model
    price guard is off: the 5090 measured here was rented at $0.60.)"""
    monkeypatch.setattr(decide_mod, "MODEL_PRICE_MULT", math.inf)
    sp = _ospec(n_tasks=20, cycles=1e9, max_machines=2)
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 1e6),
                          _M("m02", "RTX 4090", 0.5, 4e6, busy="t19"),
                          _M("m03", "RTX 5090", 0.6, 8e6)], 1500)
    m03 = st.machines["m03"].model_copy(update={"ended_at": _at(1450),
                                                "phase": MachinePhase.ended})
    st = st.model_copy(update={"machines": {**st.machines, "m03": m03}})
    ref = (0.2 + 0.5) / 3600 / (1e6 + 4e6)
    dear, ok = _offer(50, 4.0, "RTX 5090"), _offer(51, 0.5, "RTX 4090")
    assert _upc(4.0, 8e6) > 3 * ref > _upc(0.5, 4e6)
    acts = decide(sp, st, [dear, ok], now)
    (rel,) = _of(acts, Release)
    assert rel.machine_key == "m01" and rel.reason.startswith("upgrade")
    assert rel.numbers["candidate_offer_id"] == 51
    (sk,) = _skips(acts)
    assert sk.numbers["cap_value_skipped"] == 1
    assert sk.numbers["cap_value_skipped_upc"] == pytest.approx(_upc(4.0, 8e6))
    assert sk.numbers["cap_value_ref_upc"] == pytest.approx(ref)
    assert "offer 50" in sk.reason and "upgrade" in sk.reason, sk.reason
    # the 5090 alone: no swap
    acts2 = decide(sp, st, [dear], now)
    assert not _of(acts2, Release) and len(_skips(acts2)) == 1
    # without the ceiling (c421f8b) the swap is to the 5090
    monkeypatch.setattr(decide_mod, "CAP_VALUE_MULT", math.inf)
    (rel3,) = _of(decide(sp, st, [dear, ok], now), Release)
    assert rel3.numbers["candidate_offer_id"] == 50


def test_budget_bound_ranking_unchanged_by_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Budget-bound, the tick ranks by $ per cycle already: the ceiling is not applied. An
    offer at 4.5x the fleet's $ per cycle is still rented when the money reaches it, and the
    tick's actions are exactly those with no ceiling at all. (The per-model price guard is
    off: the offers are one model at up to 15x its cheapest.)"""
    monkeypatch.setattr(decide_mod, "MODEL_PRICE_MULT", math.inf)
    rich = _ospec(n_tasks=12, cycles=1e10, max_machines=20)
    st, now = _ab_fleet(rich)
    ref = _upc(A_SLOW[1], A_SLOW[2])  # the one live machine, m01
    offers = [_offer(90, 0.2, A_SLOW[0]), _offer(91, 0.25, A_SLOW[0]),
              _offer(92, 0.9, A_SLOW[0]), _offer(93, 3.0, A_SLOW[0])]
    assert _upc(0.9, A_SLOW[2]) > 3 * ref
    monkeypatch.setattr(decide_mod, "CAP_VALUE_MULT", math.inf)
    totals = [r.numbers["projected_total_usd"] for r in _of(decide(rich, st, offers, now), Rent)]
    assert len(totals) == 4
    budget = (totals[2] + totals[3]) / 2 / (1 - rich.reserve_frac)
    sp = _ospec(n_tasks=12, cycles=1e10, max_machines=20, budget_usd=budget)
    free = decide(sp, st, offers, now)
    monkeypatch.setattr(decide_mod, "CAP_VALUE_MULT", 3.0)
    acts = decide(sp, st, offers, now)
    assert acts == free
    rents = _of(acts, Rent)
    assert [r.offer.offer_id for r in rents] == [90, 91, 92]
    assert all(r.numbers["regime_code"] == 0 and "cap_value_ref_upc" not in r.numbers
               for r in rents)
    assert not _skips(acts)


def _model_skips(actions: list) -> list:  # type: ignore[type-arg]
    return [a for a in _skips(actions) if "model_price_skipped" in a.numbers]


RUN2_OFFERS = [_offer(60, 0.064, S1660[0]), _offer(61, 0.175, S1660[0]),
               _offer(62, 1.478, S1660[0])]


def test_model_price_guard_excludes_run2_outlier(monkeypatch: pytest.MonkeyPatch) -> None:
    """Task 14 pre-review: in optimise mode an offer priced over MODEL_PRICE_MULT (3) x its
    model's reference price -- the lowest dph_total among the model's offers in the tick's
    listing the run may still rent and the run's live machines of the model -- is never
    eligible, whatever path weighs it. Run 2's three GTX 1660 S offers: the $1.478 one (23x)
    is out, from the warm start and when cap-bound alike (there, with the run's $0.062 1660 S
    live and the $0.064 and $0.175 offers listed); the $0.175 one (2.7x) stays in. One skip
    line says so. The value ceiling is untouched: the two compose (without this guard the
    ceiling caught the $1.478 one when cap-bound, and nothing caught it in the warm start)."""
    # the warm start: nothing rented yet, one model listed
    sp = _ospec(n_tasks=40, cycles=1e11, max_machines=10)
    st0 = initial_state(sp)
    acts = decide(sp, st0, RUN2_OFFERS, T0)
    assert [r.offer.offer_id for r in _of(acts, Rent)] == [60, 61]
    (sk,) = _skips(acts)
    n = sk.numbers
    assert n["model_price_skipped"] == 1 and n["model_price_mult"] == 3.0
    assert n["model_price_skipped_ratio"] == pytest.approx(1.478 / 0.064)
    assert "offer 62" in sk.reason and "GTX 1660 SUPER" in sk.reason, sk.reason
    assert _eval_reads(dict(n)) == ([], [])
    # cap-bound, run 2's fleet with its 1660 S live at $0.062: the same two, and only this
    # guard's line (the $0.175 offer is within the value ceiling too)
    sp2 = _ospec(n_tasks=40, cycles=1e11, max_machines=5)
    st, now = _run2_fleet(sp2, s1660_dph=0.062)
    acts2 = decide(sp2, st, RUN2_OFFERS, now)
    assert [r.offer.offer_id for r in _of(acts2, Rent)] == [60, 61]
    assert all(r.numbers["regime_code"] == 1 for r in _of(acts2, Rent))
    (sk2,) = _skips(acts2)
    assert sk2.numbers["model_price_skipped"] == 1
    assert sk2.numbers["model_price_skipped_ratio"] == pytest.approx(1.478 / 0.062)
    # without the guard: the warm start takes the $1.478 offer (as at c421f8b), and cap-bound
    # only the value ceiling keeps it out
    monkeypatch.setattr(decide_mod, "MODEL_PRICE_MULT", math.inf)
    assert [r.offer.offer_id for r in _of(decide(sp, st0, RUN2_OFFERS, T0), Rent)] == [
        60, 61, 62]
    free = decide(sp2, st, RUN2_OFFERS, now)
    assert [r.offer.offer_id for r in _of(free, Rent)] == [60, 61]
    assert [s.numbers.get("cap_value_skipped") for s in _skips(free)] == [1]


def test_model_price_reference_counts_the_runs_live_machines_only(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The reference counts this run's *live* machines of the model at their recorded offer
    price: once the cheap 1660 S offers are rented, the $1.478 one left alone in the listing is
    still 23x the $0.064 the run rented one at, and still out while that machine lives -- in
    every regime, the value ceiling off. Once it has ended, it anchors nothing (pre-review round
    2: the guard must never be what shuts a run out): the $1.478 offer passes the guard, and
    cap-bound the value ceiling is what keeps it out."""
    monkeypatch.setattr(decide_mod, "CAP_VALUE_MULT", math.inf)
    for max_machines in (5, 40):  # cap-bound, then every slot free
        sp = _ospec(n_tasks=40, cycles=1e11, max_machines=max_machines)
        st, now = _run2_fleet(sp)
        acts = decide(sp, st, [RUN2_OFFERS[2]], now)
        assert not _of(acts, Rent), acts
        (sk,) = _model_skips(acts)
        assert sk.numbers["model_price_skipped"] == 1
        assert sk.numbers["model_price_skipped_ratio"] == pytest.approx(1.478 / 0.064)
    # m02 ended: its price no longer anchors the reference
    sp = _ospec(n_tasks=40, cycles=1e11, max_machines=5)
    st, now = _run2_fleet(sp)
    m02 = st.machines["m02"].model_copy(update={"ended_at": _at(1400),
                                                "phase": MachinePhase.ended})
    st = st.model_copy(update={"machines": {**st.machines, "m02": m02}})
    acts = decide(sp, st, [RUN2_OFFERS[2]], now)
    assert [r.offer.offer_id for r in _of(acts, Rent)] == [62]
    assert not _model_skips(acts)
    # ... and with the value ceiling on, cap-bound, that is what keeps it out
    monkeypatch.setattr(decide_mod, "CAP_VALUE_MULT", 3.0)
    acts = decide(sp, st, [RUN2_OFFERS[2]], now)
    assert not _of(acts, Rent) and not _model_skips(acts)
    assert [s.numbers.get("cap_value_skipped") for s in _skips(acts)] == [1]


def test_single_model_run_rents_after_its_market_moves_up() -> None:
    """Pre-review round 2: a run allowed one model whose market moves to 5x the price it first
    paid is not shut out by the guard once its cheap machine has ended -- the reference is the
    listing (and live machines), so the cheapest offer it may rent always passes. While the
    $0.30 machine lives, the $1.50 offers are 5x it and out."""
    sp = _ospec(n_tasks=8, cycles=1e10, max_machines=3, accelerators=["RTX_4090"])
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.30, 1e8, done=1)], 1500)
    up = [_offer(80, 1.50), _offer(81, 1.55)]
    live = decide(sp, st, up, now)
    assert not _of(live, Rent)
    (sk,) = _model_skips(live)
    assert sk.numbers["model_price_skipped"] == 2
    assert sk.numbers["model_price_skipped_ratio"] == pytest.approx(1.55 / 0.30)
    m01 = st.machines["m01"].model_copy(update={"ended_at": _at(1400),
                                                "phase": MachinePhase.ended})
    ended = st.model_copy(update={"machines": {"m01": m01}})
    acts = decide(sp, ended, up, now)
    assert 80 in [r.offer.offer_id for r in _of(acts, Rent)], acts
    assert not _model_skips(acts)


def test_model_price_reference_leaves_out_offers_the_run_cannot_rent() -> None:
    """Pre-review round 2: an offer the run may not rent anchors nothing -- Vast's refused
    offers (the memo), and offers on a host this run already rented, which Vast lists again at
    its old price once the rental ends (an ended machine's price, by the back door). Either
    left in, the $0.90 offer would be 4.5x a price the run cannot get, and nothing rentable."""
    sp = _ospec(n_tasks=8, cycles=1e10, max_machines=3, accelerators=["RTX_4090"])
    st0 = initial_state(sp)
    cheap, dear = _offer(1, 0.20, machine_id=501), _offer(2, 0.90, machine_id=502)
    # listed and rentable, the cheap one anchors: the dear one is out
    acts = decide(sp, st0, [cheap, dear], T0)
    assert [r.offer.offer_id for r in _of(acts, Rent)] == [1]
    assert [s.numbers.get("model_price_skipped") for s in _skips(acts)] == [1]
    # refused (410) and still listed: it anchors nothing
    refused = st0.model_copy(update={"refused_offer_ids": [1]})
    acts = decide(sp, refused, [cheap, dear], T0)
    assert [r.offer.offer_id for r in _of(acts, Rent)] == [2]
    assert not _model_skips(acts)
    # its host was this run's (the rental ended) and lists it again: it anchors nothing
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.20, 1e8, done=1)], 1500)
    m01 = st.machines["m01"].model_copy(update={"ended_at": _at(1400), "vast_machine_id": 501,
                                                "phase": MachinePhase.ended})
    st = st.model_copy(update={"machines": {"m01": m01}})
    relisted = _offer(3, 0.20, machine_id=501)
    acts = decide(sp, st, [relisted, dear], now)
    assert 2 in [r.offer.offer_id for r in _of(acts, Rent)], acts
    assert not _model_skips(acts)


def _wait_world(fast_cps: float, fast_started_ago: float,
                ) -> tuple[FleetSpec, FleetState, datetime]:
    """Nothing pending. t4 runs on the slow m03 (1000 s a task, 1 s in); m02, a 3070 (752 s a
    task), is idle; m01, a 4090, is busy on t3, ``fast_started_ago`` into it, and was ready just
    before its first task (a machine's rate counts from ready to its latest verified end)."""
    sp = _ospec(n_tasks=5, cycles=1e9)
    ready = 3000 - fast_started_ago - 1e9 / fast_cps
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, fast_cps, busy="t3", ready_s=ready),
                          _M("m02", "RTX 3070", 0.3, 1.33e6),
                          _M("m03", "RTX 3060", 0.2, 1e6, busy="t4")], 3000)
    st = _ago(st, "t3", 1, now - timedelta(seconds=fast_started_ago))
    return sp, st, now


def test_backup_waits_for_much_faster_busy_machine() -> None:
    """Task 13-live, finding 2: s31's one backup went to the first idle machine that qualified
    (a 1660 S), 40 s before a faster 3060 laptop went idle. Placed by the hand-out's own rule,
    the backup of t4 waits for the 4090 m01 -- free in 100 s, it ends t4 at +350 s against the
    idle 3070's +752 s, sooner by more than the 188 s hold margin. No backup starts now, and the
    idle m02 is released (its reason names the wait). When m01 is idle, it takes the backup."""
    sp, st, now = _wait_world(4e6, 150)
    acts = decide(sp, st, [], now)
    assert not _of(acts, Assign), acts
    (rel,) = _of(acts, Release)
    assert rel.machine_key == "m02" and not rel.strike
    assert "backup of t4 waits for m01" in rel.reason, rel.reason
    assert rel.numbers["backup_wait_end_s"] == pytest.approx(350.0)
    assert rel.numbers["own_end_s"] == pytest.approx(1e9 / 1.33e6)
    assert rel.numbers["hold_margin_s"] == pytest.approx(0.25 * 1e9 / 1.33e6)
    assert "held_tasks" not in rel.numbers
    assert _eval_reads(dict(rel.numbers)) == ([], [])
    # m01 delivers t3 and is idle: it backs t4 up
    later = now + timedelta(seconds=100)
    st2 = apply_action(sp, st, rel, now)
    st2 = _seen(st2, sp, later, {"m01": _status("m01", "idle", later, seq=2),
                                 "m03": _status("m03", "running", later, "t4", 1, seq=2)},
                {("t3", 1): _res("t3", 1, "m01", later)}, {("t3", 1): True})
    (b,) = _of(decide(sp, st2, [], later), Assign)
    assert (b.machine_key, b.task_id, b.backup) == ("m01", "t4", True)


def test_backup_starts_on_idle_machine_when_margin_not_met() -> None:
    """The busy 4090 (500 s a task here) frees in 150 s and would end t4 at +650 s, against the
    idle 3070's +752 s: sooner, but by less than the 188 s margin. The backup starts now on
    the idle machine, and its reason says by how much the busy one would have been sooner."""
    sp, st, now = _wait_world(2e6, 350)
    (b,) = _of(decide(sp, st, [], now), Assign)
    assert (b.machine_key, b.task_id, b.backup) == ("m02", "t4", True)
    assert "m01 would end it at +650s against its +752s, sooner by less than the 188s hold " \
        "margin" in b.reason, b.reason
    # the idle machine sooner than any busy one: it starts at once, with no such note
    sp2, st2, now2 = _wait_world(2e6, 100)  # m01 ends t4 at +900 s
    (b2,) = _of(decide(sp2, st2, [], now2), Assign)
    assert (b2.machine_key, b2.backup) == ("m02", True) and "would end it" not in b2.reason


def test_backup_on_hand_off_tick_follows_same_rule() -> None:
    """A hand-off tick (R38) decides backups by the same rule: m02 delivers its last task and
    goes idle on a hand-off tick -- an observation with no listing, no offers -- while the
    4090 m01 frees in ~100 s. No backup starts on m02, which is released; on the next
    hand-off, m01 delivers t3 and takes the backup of t4."""
    sp = _ospec(n_tasks=6, cycles=1e9)
    st, now = _fleet(sp, [_M("m01", "RTX 4090", 0.5, 4e6, busy="t3", ready_s=2601),
                          _M("m02", "RTX 3070", 0.3, 1.33e6, busy="t5", ready_s=1497),
                          _M("m03", "RTX 3060", 0.2, 1e6, busy="t4")], 3000)
    st = _ago(st, "t3", 1, now - timedelta(seconds=149))
    st = _ago(st, "t4", 1, now)
    st = _ago(st, "t5", 1, now - timedelta(seconds=751))

    def handoff(state: FleetState, at: datetime, key: str, tid: str) -> FleetState:
        """As ``FleetLoop._handoff_tick`` folds it: the delivering machine's status and its
        result, no listing (``instances_alive=None``), and the scheduled tick's clocks kept."""
        last = state.observed_at
        out = apply_observation(state, Observation(
            statuses={key: _status(key, "idle", at, seq=7)},
            results={(tid, 1): _res(tid, 1, key, at,
                                    start=state.tasks[tid].attempts[0].started_at)},
            verified={(tid, 1): True},
            instances_alive=None), sp, at)
        return out.model_copy(update={"observed_at": last})

    h1 = now + timedelta(seconds=1)
    st1 = handoff(st, h1, "m02", "t5")
    assert st1.tasks["t5"].state is TaskState.verified
    acts = decide(sp, st1, None, h1)
    assert not _of(acts, Assign), acts
    assert [(r.machine_key, "backup of t4 waits for m01" in r.reason)
            for r in _of(acts, Release)] == [("m02", True)]
    for r in _of(acts, Release):
        st1 = apply_action(sp, st1, r, h1)
    h2 = now + timedelta(seconds=101)
    st2 = handoff(st1, h2, "m01", "t3")
    (b,) = _of(decide(sp, st2, None, h2), Assign)
    assert (b.machine_key, b.task_id, b.backup) == ("m01", "t4", True)


def test_fixed_mode_market_decisions_unchanged() -> None:
    """Fixed mode is the evaluation's baseline: on the 20 simulated markets its decisions are
    exactly those of the decision core before Task 13 (``fleet_pin``)."""
    pin = load_pin()["market_fixed"]
    got = {}
    for seed in range(20):
        rec: list[str] = []
        _run_market(_market(seed), FleetMode.fixed, record=rec)
        got[str(seed)] = digest(rec)
    assert got == pin


# --------------------------------------------------------------------------------------------
# A seeded simulated market


#: Hosts of one model differ in speed by up to this factor (host clocks and power limits): five
#: GTX 1080 Tis at one price ran at 0.068-0.103 Gmodmult/s in Task 9 (smoke-optimize.md).
HOST_SPREAD = 1.5
_SPREAD_LO, _SPREAD_HI = 2 / (1 + HOST_SPREAD), 2 * HOST_SPREAD / (1 + HOST_SPREAD)  # 0.8, 1.2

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
    cps: float  # its true rate: the model's x 0.8-1.2 (HOST_SPREAD apart at most)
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
    outliers: frozenset[int] = frozenset()  # offer ids listed far above their model's price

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


#: Price outliers (Task 14): some offers of a model listed at this many times its usual price --
#: run 2 of Task 13-live rented a GTX 1660 S at 23x that model's cheapest offer.
OUTLIER_FACTOR = (3.0, 25.0)


def _market(seed: int, *, outliers: bool = False) -> _Market:
    """Seed ``seed``'s market. ``outliers`` adds, from a stream of its own (so every other
    draw, the budget included, is the clean market's), 1-3 offers at ``OUTLIER_FACTOR`` x
    their model's usual price to about half the models -- otherwise ordinary hosts of that
    model, listed from the start."""
    mk = _clean_market(seed)
    if not outliers:
        return mk
    orng = random.Random(30_000 + seed)
    hosts = list(mk.hosts)
    extra: set[int] = set()
    for model in sorted({h.gpu for h in mk.hosts}):
        if orng.random() >= 0.5:
            continue
        same = [h for h in mk.hosts if h.gpu == model]
        usual = statistics.median(h.base_dph for h in same)
        rate = statistics.median(h.cps for h in same)
        for _ in range(orng.randint(1, 3)):
            oid = len(hosts) + 1
            hosts.append(_Host(
                offer_id=oid, machine_id=50_000 + oid, gpu=model,
                base_dph=usual * orng.uniform(*OUTLIER_FACTOR),
                cps=rate * orng.uniform(_SPREAD_LO, _SPREAD_HI),
                dead=orng.random() < 0.1, boot_s=orng.uniform(60, 600),
                billed_ratio=orng.uniform(1.0, 1.04), on_s=0.0, off_s=math.inf,
                phase=orng.uniform(0, 2 * math.pi),
            ))
            extra.add(oid)
    return replace(mk, hosts=hosts, outliers=frozenset(extra))


def _clean_market(seed: int) -> _Market:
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
                base_dph=p_m * rng.uniform(0.9, 1.15),
                cps=r_m * rng.uniform(_SPREAD_LO, _SPREAD_HI),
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
                cps=rate * speed * frng.uniform(_SPREAD_LO, _SPREAD_HI),
                dead=frng.random() < dead_p,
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
    # task, attempt, done at, started at (its assignment: the box's clock agrees with the
    # loop's here, and the loop times an attempt by the box's own duration from its own start)
    job: tuple[str, int, float, float] | None = None
    seq: int = 0


@dataclass
class _Run:
    finish_s: float | None
    bill: float
    max_committed: float
    models: dict[str, int] = field(default_factory=dict)
    # From the moment the last task was first handed out to the last verified task.
    tail_s: float | None = None
    unused: int = 0  # machines that came up and were never handed a task
    backups: int = 0  # backup attempts handed out (Task 13)
    superseded: int = 0  # attempts ended because another attempt of their task verified first
    held_releases: int = 0  # idle machines released because their tasks wait for faster ones
    rents_by_regime: dict[int, int] = field(default_factory=dict)  # regime_code -> rents
    # Task 14: the numbers of every cap-bound rent ranked by speed, the ticks whose value
    # ceiling skipped an offer, the ticks whose per-model price guard did (pre-review fix),
    # and the rents of a market's price outliers.
    cap_rents: list[dict[str, float]] = field(default_factory=list)
    ceiling_skips: int = 0
    model_price_skips: int = 0
    outlier_rents: int = 0
    # Task 15: rents a prior chose (reason "(prior)"), by model
    prior_rents: dict[str, int] = field(default_factory=dict)


def _task_noise(lo: float, hi: float, tid: str, n: int, key: str) -> float:
    """A task's time on a machine off its rate by a factor in [lo, hi]: deterministic per
    (task, attempt, machine), with no rng draw, so the market's own stream is untouched."""
    return lo + (hi - lo) * zlib.crc32(f"{tid}/{n}/{key}".encode()) / 2**32


def _run_market(mk: _Market, mode: FleetMode, machines: int = 6,
                record: list[str] | None = None,
                noise: tuple[float, float] | None = None,
                priors: dict[str, Prior] | None = None) -> _Run:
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
    first_assign: dict[str, float] = {}
    handed: set[str] = set()
    backups = held = skips = model_skips = outlier_rents = 0
    prior_rents: dict[str, int] = {}
    regimes: dict[int, int] = {}
    cap_rents: list[dict[str, float]] = []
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
                task, n, done, start = b.job
                if done <= (b.gone_at if b.gone_at is not None else t):
                    results[(task, n)] = ResultRecord(
                        task_id=task, attempt=n, machine_key=b.key, exit_code=0,
                        cycles=mk.cycles, started_at=_at(start), ended_at=_at(done), files={},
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
        acts = decide(sp, st, mk.offers(t, taken), now, in_task_rates=rates, priors=priors)
        if record is not None:
            record.append(canon_actions(acts))
        # attempts superseded in the state: the worker drops one when its next assignment names
        # anything else (lab.fleet.worker's ``preempted``)
        dropped = {(tid, x.n) for tid, task in st.tasks.items() for x in task.attempts
                   if x.outcome == "superseded"}
        skips += any("cap_value_skipped" in getattr(a, "numbers", {}) for a in acts)
        model_skips += any("model_price_skipped" in getattr(a, "numbers", {}) for a in acts)
        for a in acts:
            if isinstance(a, Rent):
                regimes[int(a.numbers.get("regime_code", -1))] = regimes.get(
                    int(a.numbers.get("regime_code", -1)), 0) + 1
                if a.reason.startswith("cap-bound, fastest predicted"):
                    cap_rents.append(dict(a.numbers))
                outlier_rents += a.offer.offer_id in mk.outliers
                if "(prior)" in a.reason:
                    prior_rents[a.offer.gpu_name] = prior_rents.get(a.offer.gpu_name, 0) + 1
                h = hosts[a.offer.offer_id]
                taken.add(h.offer_id)
                key = f"m{st.next_machine_index:02d}"
                iid = 70_000 + st.next_machine_index
                st = apply_action(sp, st, a, now, instance_id=iid)
                boxes[key] = _Box(key, h, iid, t, a.offer.dph_total * h.billed_ratio,
                                  told_deadline=0.0)
            elif isinstance(a, Assign):
                b = boxes[a.machine_key]
                assert b.job is None or b.job[:2] in dropped, (a, b.job)
                took = mk.cycles / b.host.cps
                if noise is not None:  # this task on this host takes a little more or less
                    took *= _task_noise(*noise, a.task_id, a.attempt, b.key)
                b.job = (a.task_id, a.attempt, t + 20 + took, t)
                first_assign.setdefault(a.task_id, t)
                handed.add(b.key)
                backups += bool(getattr(a, "backup", False))
                st = apply_action(sp, st, a, now)
            elif isinstance(a, Release):
                boxes[a.machine_key].release_at = t + 10
                held += "held_tasks" in a.numbers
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
    came_up = [b for b in boxes.values() if not b.host.dead
               and (b.gone_at is None or b.gone_at >= b.rented_at + b.host.boot_s)]
    return _Run(
        finish, bill, max_committed, models,
        tail_s=finish - max(first_assign.values()) if finish is not None else None,
        unused=sum(b.key not in handed for b in came_up), backups=backups,
        superseded=sum(x.outcome == "superseded" for task in st.tasks.values()
                       for x in task.attempts),
        held_releases=held, rents_by_regime=regimes, cap_rents=cap_rents,
        ceiling_skips=skips, model_price_skips=model_skips, outlier_rents=outlier_rents,
        prior_rents=prior_rents,
    )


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


#: The optimiser before Task 13 on the same 20 markets (``_run_market``, b134762's decide):
#: when the last task verified, and how long after the last task was first handed out.
BEFORE_FINISH_S = {0: 3930, 1: 8820, 2: 4920, 3: 18690, 4: 11640, 5: 11820, 6: 6510, 7: 16740,
                   8: 6600, 9: 10620, 10: 5160, 11: 9300, 12: 7200, 13: 9570, 14: 11160,
                   15: 12390, 16: 5280, 17: 10080, 18: 3780, 19: 9960}
BEFORE_TAIL_S = {0: 330, 1: 1290, 2: 360, 3: 3270, 4: 1140, 5: 4020, 6: 540, 7: 2970, 8: 420,
                 9: 960, 10: 360, 11: 870, 12: 750, 13: 1590, 14: 660, 15: 2940, 16: 420,
                 17: 1620, 18: 270, 19: 3090}
#: The same, on the noisy variant: each task's time off its host's rate by a factor in
#: ``NOISE`` (``_task_noise``, per task, attempt and machine).
NOISE = (0.7, 1.3)
BEFORE_NOISY_FINISH_S = {0: 4260, 1: 8370, 2: 4980, 3: 20340, 4: 11550, 5: 13320, 6: 6330,
                         7: 18240, 8: 6840, 9: 16410, 10: 5220, 11: 10080, 12: 6990, 13: 9030,
                         14: 10920, 15: 10590, 16: 4920, 17: 11640, 18: 3840, 19: 13440}


def test_simulated_market_tail_is_shorter() -> None:
    """Task 13's evidence, on the same 20 markets (hosts of one model up to ``HOST_SPREAD``
    apart): handing tasks out by predicted end, backing up the last ones and superseding the
    loser end the run sooner than the optimiser before it.

    * the median finish over the markets is no later (the brief's pin), and no later in the
      cap-bound (odd) half, where the tail lived; the ordinary (even) half moves by noise from
      R30's new choice of machine (a swap one tick earlier or later) and stays within 5%;
    * the median tail is shorter;
    * no machine is rented and never handed a task: a task held for a faster machine does not
      rent one that would only be released again (``_rents_for_held``);
    * never over budget: the world's bill and the committed money, billing tails included."""
    after_f, after_t = {}, {}
    for seed in range(20):
        mk = _market(seed)
        r = _run_market(mk, FleetMode.optimize)
        assert r.bill <= mk.budget + 1e-9 and r.max_committed <= mk.budget + 1e-9, (seed, r)
        assert r.finish_s is not None and r.tail_s is not None, (seed, r)
        assert r.unused == 0, (seed, r)
        after_f[seed], after_t[seed] = r.finish_s, r.tail_s

    def med(d: dict[int, float], half: int | None = None) -> float:
        return statistics.median(v for k, v in d.items() if half is None or k % 2 == half)

    assert med(after_f) <= med(BEFORE_FINISH_S), after_f
    assert med(after_f, 1) <= med(BEFORE_FINISH_S, 1), after_f
    assert med(after_f, 0) <= 1.05 * med(BEFORE_FINISH_S, 0), after_f
    assert med(after_t) < med(BEFORE_TAIL_S), after_t


def test_simulated_market_with_task_time_noise() -> None:
    """The same 20 markets with each task's time off its host's rate by up to 30% either way
    (``NOISE``): rates measured from whole tasks mispredict single ones, so holds and backups
    bet on predictions that miss. Never over budget, no machine rented and never handed a task,
    and the median finish no later than the optimiser's before Task 13 on the same noise."""
    after = {}
    for seed in range(20):
        mk = _market(seed)
        r = _run_market(mk, FleetMode.optimize, noise=NOISE)
        assert r.bill <= mk.budget + 1e-9 and r.max_committed <= mk.budget + 1e-9, (seed, r)
        assert r.finish_s is not None, (seed, r)
        assert r.unused == 0, (seed, r)
        after[seed] = r.finish_s
    assert statistics.median(after.values()) <= statistics.median(
        BEFORE_NOISY_FINISH_S.values()), after


#: c421f8b (Task 13 merged, before Task 14) on the 40 clean markets (seeds 0-39): when the last
#: task verified.
C421_FINISH_S = {
    0: 4140, 1: 8550, 2: 4920, 3: 17970, 4: 11310, 5: 8520, 6: 6510, 7: 15780, 8: 6600,
    9: 10620, 10: 5160, 11: 9300, 12: 7050, 13: 9570, 14: 11160, 15: 10680, 16: 5460, 17: 10080,
    18: 3660, 19: 7770, 20: 5640, 21: 7920, 22: 4860, 23: 4920, 24: 4200, 25: 9720, 26: 7170,
    27: 10680, 28: 6270, 29: 9330, 30: 9240, 31: 11490, 32: 11430, 33: 8310, 34: 9360,
    35: 14640, 36: 6720, 37: 6210, 38: 5940, 39: 18120}
#: c421f8b on the same 40 markets with price outliers (``_market(seed, outliers=True)``): the
#: world's bill. Seed 14 ran out of budget there with 2 of 59 tasks unfinished: its $0.73
#: budget's warm start (R34, which the value ceiling does not cover) took the cheapest model's
#: offers in price order and reached an outlier at 12x the model's usual price.
C421_OUTLIER_BILL = {
    0: 0.799, 1: 3.24, 2: 0.92, 3: 3.364, 4: 1.435, 5: 7.551, 6: 1.055, 7: 5.536, 8: 0.832,
    9: 6.763, 10: 0.666, 11: 3.656, 12: 0.92, 13: 3.334, 14: 0.716, 15: 7.364, 16: 0.939,
    17: 2.416, 18: 0.811, 19: 5.991, 20: 1.211, 21: 3.712, 22: 0.948, 23: 5.981, 24: 0.83,
    25: 14.124, 26: 1.315, 27: 3.009, 28: 0.779, 29: 6.149, 30: 1.084, 31: 4.465, 32: 1.398,
    33: 3.159, 34: 1.304, 35: 6.846, 36: 1.139, 37: 3.337, 38: 1.027, 39: 3.742}


def test_simulated_market_with_price_outliers() -> None:
    """Task 14's evidence on the 40 markets with price outliers (some offers of about half the
    models listed at 3-25x the model's usual price, as run 2's $1.478 GTX 1660 S was). With the
    per-model price guard (pre-review fix) no outlier is ever rented -- the warm start's
    included, which rented seed 14's 12x RTX 3060 at c421f8b and after the value ceiling alike,
    so that market never finished -- and every market finishes exactly when its clean market
    (the same market without the outliers) did at c421f8b (``C421_FINISH_S``): the outliers
    are invisible. No cap-bound rent ranked by speed is over the value ceiling it was checked
    against (here the guard has already removed every offer the ceiling would skip), the
    median bill is lower than c421f8b's on the same markets, and no run exceeds its budget
    (the world's bill and the committed money)."""
    bills: dict[int, float] = {}
    guarded = checked = 0
    for seed in range(40):
        mk = _market(seed, outliers=True)
        assert mk.outliers, seed
        r = _run_market(mk, FleetMode.optimize)
        assert r.bill <= mk.budget + 1e-9 and r.max_committed <= mk.budget + 1e-9, (seed, r)
        assert r.outlier_rents == 0, (seed, r)
        assert r.finish_s == C421_FINISH_S[seed], (seed, r)
        for n in r.cap_rents:
            assert n["predicted_usd_per_cycle"] <= (
                n["cap_value_mult"] * n["cap_value_ref_upc"] * (1 + 1e-9)), (seed, n)
            checked += 1
        guarded += r.model_price_skips > 0
        bills[seed] = r.bill
    assert checked > 0 and guarded > 0, (checked, guarded)

    def med(d: dict[int, float], half: int | None = None) -> float:
        return statistics.median(v for k, v in d.items() if half is None or k % 2 == half)

    # over all 40, and in the cap-bound (odd) half (measured: 1.925 -> 1.907 and 4.103 ->
    # 3.727, the clean markets' own; 802feee, the value ceiling alone: 1.923 and 3.727)
    assert med(bills) < med(C421_OUTLIER_BILL), bills
    assert med(bills, 1) < 0.95 * med(C421_OUTLIER_BILL, 1), bills


def test_simulated_market_value_ceiling_keeps_clean_finish() -> None:
    """On the 40 clean markets, Task 14 (the value ceiling, backups by earliest finish, the
    boot estimate counting machines still booting) makes the median finish no more than 2%
    later than c421f8b's, and no run exceeds its budget."""
    after: dict[int, float] = {}
    for seed in range(40):
        mk = _market(seed)
        r = _run_market(mk, FleetMode.optimize)
        assert r.bill <= mk.budget + 1e-9 and r.max_committed <= mk.budget + 1e-9, (seed, r)
        assert r.finish_s is not None, (seed, r)
        after[seed] = r.finish_s
    assert statistics.median(after.values()) <= 1.02 * statistics.median(
        C421_FINISH_S.values()), after


# --------------------------------------------------------------------------------------------
# Task 15: this workload's earlier runs choose which models to try first -- and nothing else


def _prior(cps: float, runs: int = 3) -> Prior:
    return Prior(cps=cps, runs=runs, newest=T0 - timedelta(days=1))


#: A prior for a model none of these tests' listings carries: it has nothing to choose.
UNLISTED = {"b200": _prior(5e10)}


def _identity_scenarios() -> dict[str, tuple[FleetSpec, FleetState, list[Offer], datetime]]:
    """One optimise tick each: the opening (spread, and warm start), exploration mid-run, a
    cap-bound and a budget-bound tick (each with an unmeasured model on offer too). Their
    actions before Task 15 are pinned in ``data/fleet_optimize_mode_pin.json``."""
    out: dict[str, tuple[FleetSpec, FleetState, list[Offer], datetime]] = {}
    sp = _ospec(n_tasks=20, budget_usd=66.0)
    out["opening_spread"] = (sp, initial_state(sp), SPREAD_OFFERS, T0)
    sp = _ospec(n_tasks=40)
    out["opening_warm"] = (sp, initial_state(sp), WARM_OFFERS, T0)
    sp = _ospec(n_tasks=30, explore_frac=0.10, budget_usd=10.0)
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.05, 1e7, explore_usd=0.03)], 1500)
    out["explore_mid_run"] = (sp, st, [_offer(10, 0.05, "RTX 3060"),
                                       _offer(11, 0.20, "RTX 3090"),
                                       _offer(12, 0.40, "RTX 4090")], now)
    sp = _ospec(n_tasks=12, cycles=1e10, max_machines=2)
    st, now = _ab_fleet(sp)
    out["cap_bound"] = (sp, st, [*AB_OFFERS, _offer(42, 0.15, "RTX 3070")], now)
    rich = _ospec(n_tasks=12, cycles=1e10, max_machines=20)
    st, now = _ab_fleet(rich)
    offers = [_offer(40 + i, A_SLOW[1], A_SLOW[0]) for i in range(6)] + [
        _offer(50 + i, B_FAST[1], B_FAST[0]) for i in range(6)]
    totals = [r.numbers["projected_total_usd"]
              for r in _of(decide(rich, st, offers[:3], now), Rent)]
    budget = (totals[1] + totals[2]) / 2 / (1 - rich.reserve_frac)
    sp = _ospec(n_tasks=12, cycles=1e10, max_machines=20, budget_usd=budget)
    out["budget_bound"] = (sp, st, [*offers, _offer(60, 0.15, "RTX 3070")], now)
    return out


def test_no_prior_to_use_leaves_every_optimise_decision_as_it_was() -> None:
    """The identity pin: with priors None, empty, or naming no model on offer, each scenario's
    actions are exactly those of the decision core before Task 15 (c8d79b6)."""
    pin = load_optimize_pin()["scenarios"]
    scenarios = _identity_scenarios()
    assert set(scenarios) == set(pin)
    for name, (sp, st, offers, now) in scenarios.items():
        for priors in (None, {}, UNLISTED):
            got = digest([canon_actions(decide(sp, st, offers, now, priors=priors))])
            assert got == pin[name], (name, priors)
        assert digest([canon_actions(decide(sp, st, offers, now))]) == pin[name], name


def test_no_prior_to_use_leaves_the_simulated_markets_as_they_were() -> None:
    """Every action of every tick of the 20 simulated optimise markets, with priors empty or
    naming no model of the market's catalog, is what it was before Task 15."""
    pin = load_optimize_pin()["market_optimize"]
    for priors in ({}, UNLISTED):
        got = {}
        for seed in range(20):
            rec: list[str] = []
            _run_market(_market(seed), FleetMode.optimize, record=rec, priors=priors)
            got[str(seed)] = digest(rec)
        assert got == pin, priors


def test_fixed_mode_ignores_priors() -> None:
    """Fixed mode never reads a prior: the 20 simulated fixed fleets, given priors for every
    model of the catalog (the cheapest made to look worst), decide exactly as before Task 13."""
    priors = {"rtx_3060": _prior(1.0), **{
        m.lower().replace(" ", "_"): _prior(1e12) for m, _, _ in CATALOG[1:]}}
    pin = load_pin()["market_fixed"]
    got = {}
    for seed in range(20):
        rec: list[str] = []
        _run_market(_market(seed), FleetMode.fixed, record=rec, priors=priors)
        got[str(seed)] = digest(rec)
    assert got == pin


def _spread(rents: list[Rent]) -> list[Rent]:
    """The opening's exploration rents (the floor and the warm start are normal rents)."""
    return [r for r in rents if r.explore]


def test_opening_picks_the_best_prior_value_model_the_spread_would_skip() -> None:
    """Pair 3's failure, in small: by price position the spread over $0.05-$1.80 takes the
    4090, the A6000 and the H100 and never tries the 3090. Earlier runs measured the 3090 as
    the best value: with that prior it is picked (as exploration, unmeasured in this run), the
    floor is still the cheapest model, and there are explore_models picks in all -- the price
    spread fills the rest, anchored at the floor as before."""
    sp = _ospec(n_tasks=20, budget_usd=66.0)
    before = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0), Rent)
    assert [r.offer.offer_id for r in before] == [2, 6, 9, 7, 1]  # no 3090 (offers 4, 5)
    priors = {"rtx_3090": _prior(2e9, runs=3)}
    rents = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0, priors=priors), Rent)
    assert [r.offer.offer_id for r in rents] == [2, 5, 9, 7, 1]
    base, prior, *rest = rents
    assert base.offer.gpu_name == "RTX 3060" and "baseline" in base.reason and not base.explore
    assert prior.offer.offer_id == 5 and prior.explore  # the 3090's best offer
    assert prior.reason.startswith("opening spread (prior):") and fe.EXPLORE_RE.search(prior.reason)
    assert "3 run" in prior.reason and "2e+09 cycles/s" in prior.reason
    upc = 0.12 / 3600 / 2e9
    assert f"${upc * 1e9:.4g} per 1e9 cycles" in prior.reason
    share = sp.explore_frac * sp.budget_usd / (sp.explore_models + 2)
    assert prior.numbers["prior_cps"] == 2e9 and prior.numbers["prior_runs"] == 3
    assert prior.numbers["spread_share_usd"] == pytest.approx(share)
    assert prior.numbers["spread_cap_usd"] == pytest.approx(share * sp.explore_models)
    assert prior.numbers["basis_code"] == 0  # unmeasured in this run: no prediction invented
    assert "predicted_usd_per_cycle" not in prior.numbers and "predicted_cps" not in prior.numbers
    assert prior.slice_usd <= share + 1e-12
    assert len(_spread(rents)) == sp.explore_models - 1  # explore_models picks with the floor
    assert [r.reason.startswith("opening spread:") for r in rest] == [True, True, False]
    assert "warm start" in rest[-1].reason
    # the allowance the spread leaves is as before: prior picks spend from the same share
    cap = sp.explore_frac * sp.budget_usd
    assert sum(r.slice_usd for r in _spread(rents)) <= cap * 3 / 6 + 1e-12


def test_opening_never_forces_a_prior_model_whose_first_slice_does_not_fit_the_share() -> None:
    """At $30 the share is $0.50 and the H100's first slice does not fit it: the best prior
    value is not picked (the spread is as without priors). A fitting prior model is."""
    sp = _ospec(n_tasks=20, budget_usd=30.0)
    before = [r.offer.offer_id for r in _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0),
                                            Rent)]
    h100 = {"h100_sxm": _prior(1e13)}
    rents = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0, priors=h100), Rent)
    assert [r.offer.offer_id for r in rents] == before == [2, 5, 6, 9, 1]
    both = {**h100, "rtx_3070": _prior(1e9, runs=1)}
    rents = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0, priors=both), Rent)
    assert 7 not in [r.offer.offer_id for r in rents]
    assert [r.offer.offer_id for r in rents if "(prior)" in r.reason] == [3]
    # a budget too small to share at all: no prior pick, the floor and warm start as before
    tiny = _ospec(n_tasks=20, budget_usd=0.25)
    assert ([r.offer.offer_id for r in _of(decide(tiny, initial_state(tiny), SPREAD_OFFERS, T0,
                                                  priors={"rtx_3070": _prior(1e12)}), Rent)]
            == [2, 1])


def test_opening_takes_at_most_explore_models_minus_two_prior_picks() -> None:
    """With four models on prior, K = 4: the floor, the two best prior values (3090 then 3070),
    and one price-spread pick among the models no prior names -- here the A6000, the only one
    that fits; the H100 is dearer but named by a prior, so it is not the discovery pick. K = 6:
    four prior picks and one spread pick, again the A6000."""
    sp = _ospec(n_tasks=20, budget_usd=66.0)
    priors = {"rtx_3070": _prior(1e9), "rtx_3090": _prior(2e9), "rtx_4090": _prior(4e9),
              "h100_sxm": _prior(1e10)}
    rents = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0, priors=priors), Rent)
    assert [r.offer.offer_id for r in rents] == [2, 5, 3, 9, 1]
    picked = [r for r in rents if "(prior)" in r.reason]
    assert len(picked) == sp.explore_models - 2 == 2
    assert [r.offer.gpu_name for r in picked] == ["RTX 3090", "RTX 3070"]  # best value first
    spread = [r for r in rents if r.reason.startswith("opening spread:")]
    assert [r.offer.gpu_name for r in spread] == ["RTX A6000"]
    sp6 = _ospec(n_tasks=20, budget_usd=200.0, explore_models=6)
    rents6 = _of(decide(sp6, initial_state(sp6), SPREAD_OFFERS, T0, priors=priors), Rent)
    assert len([r for r in rents6 if "(prior)" in r.reason]) == 4
    assert [r.offer.gpu_name for r in rents6
            if r.reason.startswith("opening spread:")] == ["RTX A6000"]
    # fewer slots than models: still the floor and one discovery pick before any prior pick
    sp3 = _ospec(n_tasks=20, budget_usd=66.0, max_machines=3)
    rents3 = _of(decide(sp3, initial_state(sp3), SPREAD_OFFERS, T0, priors=priors), Rent)
    assert [r.offer.offer_id for r in rents3] == [2, 5, 9]


def test_opening_spread_falls_back_when_every_fitting_model_has_a_prior() -> None:
    """When every model that fits the share is named by a prior, there is no model to discover:
    the price-spread pick falls back to the fitting models not already picked -- the dearest of
    them, the H100 here -- rather than leaving its slot empty."""
    sp = _ospec(n_tasks=20, budget_usd=66.0)
    priors = {"rtx_3070": _prior(1e9), "rtx_3090": _prior(2e9), "rtx_4090": _prior(4e9),
              "rtx_a6000": _prior(5e9), "h100_sxm": _prior(1e10)}
    rents = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0, priors=priors), Rent)
    assert [r.offer.offer_id for r in rents] == [2, 5, 3, 7, 1]
    assert [r.offer.gpu_name for r in rents if "(prior)" in r.reason] == ["RTX 3090", "RTX 3070"]
    spread = [r for r in rents if r.reason.startswith("opening spread:")]
    assert [r.offer.gpu_name for r in spread] == ["H100 SXM"]
    # the floor's model may have a prior too: it is the floor all the same, never a prior pick
    with_floor = {**priors, "rtx_3060": _prior(1e8)}
    rents = _of(decide(sp, initial_state(sp), SPREAD_OFFERS, T0, priors=with_floor), Rent)
    assert [r.offer.offer_id for r in rents] == [2, 5, 3, 7, 1]
    assert rents[0].reason.startswith("baseline:")


def test_opening_prior_ties_go_to_the_cheaper_offer_then_the_model() -> None:
    sp = _ospec(n_tasks=20, explore_models=3)  # one prior slot
    floor = _offer(1, 0.05, "RTX 3060")
    a, b = _offer(2, 0.10, "RTX 3080"), _offer(3, 0.20, "RTX 4080")
    same = {"rtx_3080": _prior(1e9), "rtx_4080": _prior(2e9)}  # equal $ per cycle
    assert 0.10 / 3600 / 1e9 == 0.20 / 3600 / 2e9
    rents = _of(decide(sp, initial_state(sp), [floor, a, b], T0, priors=same), Rent)
    assert [r.offer.offer_id for r in rents if "(prior)" in r.reason] == [2]  # the cheaper
    c, d = _offer(4, 0.10, "RTX 3080 Ti"), _offer(5, 0.10, "RTX 3070 Ti")
    even = {"rtx_3080_ti": _prior(1e9), "rtx_3070_ti": _prior(1e9)}
    rents = _of(decide(sp, initial_state(sp), [floor, c, d], T0, priors=even), Rent)
    assert [r.offer.offer_id for r in rents if "(prior)" in r.reason] == [5]  # by gpu_key


def test_exploration_tries_the_best_prior_value_first() -> None:
    """Mid-run, two unmeasured models on offer: the 3090 at $0.20/h and the 4090 at $0.40/h.
    Without priors the cheaper per hour is explored, as before; with earlier runs measuring the
    4090 at 4x the 3090, the 4090 -- the better prior value -- is. Still one at a time, still
    exploration within the allowance."""
    sp = _ospec(n_tasks=30, explore_frac=0.10, budget_usd=10.0)
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.05, 1e7, explore_usd=0.03)], 1500)
    offers = [_offer(10, 0.05, "RTX 3060"), _offer(11, 0.20, "RTX 3090"),
              _offer(12, 0.40, "RTX 4090")]
    (plain,) = [r for r in _of(decide(sp, st, offers, now), Rent) if r.explore]
    assert plain.offer.offer_id == 11 and "cheapest unmeasured per hour" in plain.reason
    assert "prior_cps" not in plain.numbers
    priors = {"rtx_3090": _prior(1e9, runs=2), "rtx_4090": _prior(4e9, runs=4)}
    acts = decide(sp, st, offers, now, priors=priors)
    (e,) = [r for r in _of(acts, Rent) if r.explore]
    assert e.offer.offer_id == 12
    assert "exploration" in e.reason and "prior" in e.reason and fe.EXPLORE_RE.search(e.reason)
    assert "4 run" in e.reason and "4e+09 cycles/s" in e.reason
    assert e.numbers["prior_cps"] == 4e9 and e.numbers["prior_runs"] == 4
    assert "predicted_usd_per_cycle" not in e.numbers  # unmeasured in this run
    assert e.numbers["explore_usd"] <= sp.explore_frac * sp.budget_usd
    # everything else this tick is as without priors
    assert ([canon_actions([a]) for a in acts if not (isinstance(a, Rent) and a.explore)]
            == [canon_actions([a]) for a in decide(sp, st, offers, now)
                if not (isinstance(a, Rent) and a.explore)])
    # a model with a prior that does not fit the allowance is passed over for the next one
    poor = _ospec(n_tasks=30, explore_frac=0.10, budget_usd=2.0)
    st_p, now_p = _fleet(poor, [_M("m01", "RTX 3060", 0.05, 1e7, explore_usd=0.03)], 1500)
    (p,) = [r for r in _of(decide(poor, st_p, offers, now_p, priors=priors), Rent) if r.explore]
    assert p.offer.offer_id == 11 and p.numbers["prior_cps"] == 1e9


def test_priors_never_reach_rents_releases_or_upgrades_of_a_measured_fleet() -> None:
    """With every model on offer measured in this run, priors -- even ones that contradict the
    run's own measurements (the slow model 1e6x faster, the fast one 1e6x slower) -- change
    nothing: R30's rents in either regime, the worst-value release and the upgrade."""
    lies = {"rtx_3060": _prior(1e12), "rtx_4090": _prior(1.0), "h100_sxm": _prior(1e15)}
    worlds = []
    sp = _ospec(n_tasks=12, cycles=1e10, max_machines=2)  # cap-bound rent
    st, now = _ab_fleet(sp)
    worlds.append((sp, st, AB_OFFERS, now, Rent))
    sp = _identity_scenarios()["budget_bound"][0]  # budget-bound rents
    st, now = _ab_fleet(sp)
    worlds.append((sp, st, [_offer(40 + i, A_SLOW[1], A_SLOW[0]) for i in range(6)]
                   + [_offer(50 + i, B_FAST[1], B_FAST[0]) for i in range(6)], now, Rent))
    sp = _ospec(n_tasks=14, cycles=1e10, budget_usd=7.5)  # the worst-value release
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 1e6, done=0),
                          _M("m02", "RTX 4090", 0.5, 4e6, done=1),
                          _M("m03", "H100 SXM", 1.0, 1e6, done=0)], 3000)
    st = _with_rate(_with_rate(st, "m01", 1e6, now), "m03", 1e6, now)
    worlds.append((sp, st, [_offer(70, 0.2, "RTX 3060"), _offer(71, 1.0, "H100 SXM")], now,
                   Release))
    sp = _ospec(n_tasks=20, cycles=1e9, max_machines=2)  # the upgrade
    st, now = _fleet(sp, [_M("m01", "RTX 3060", 0.2, 1e6),
                          _M("m02", "RTX 4090", 0.5, 4e6, busy="t19")], 1500)
    worlds.append((sp, st, [_offer(50, 0.5, "RTX 4090")], now, Release))
    for sp, st, offers, now, kind in worlds:
        plain = decide(sp, st, offers, now)
        assert _of(plain, kind), kind  # the world does what it is here for
        assert canon_actions(decide(sp, st, offers, now, priors=lies)) == canon_actions(plain)


def _misleading_priors(mk: _Market, *, name_every_model: bool) -> tuple[dict[str, Prior], str]:
    """Priors that lie about ``mk``'s true rates (the median of each model's hosts): the slowest
    model other than the floor's, and the dearest per hour, named 10x as fast as the true
    fastest; the true fastest named at a tenth of the true slowest. ``name_every_model`` gives
    every other model its true rate, so no model is unnamed (the spread's fallback). Returns
    the priors and the slow model named fastest."""
    rates: dict[str, list[float]] = {}
    prices: dict[str, list[float]] = {}
    for h in mk.hosts:
        rates.setdefault(h.gpu, []).append(h.cps)
        prices.setdefault(h.gpu, []).append(h.base_dph)
    med = {g: statistics.median(v) for g, v in rates.items()}
    others = [g for g in med if g != mk.cheapest_model]
    slow = min(others, key=lambda g: (med[g], g))
    dear = max(others, key=lambda g: (min(prices[g]), g))
    fast = max(med, key=lambda g: (med[g], g))
    when = T0 - timedelta(days=1)
    priors = {gpu_key(slow): Prior(cps=10 * med[fast], runs=5, newest=when),
              gpu_key(dear): Prior(cps=10 * med[fast], runs=5, newest=when)}
    priors.setdefault(gpu_key(fast), Prior(cps=0.1 * min(med.values()), runs=5, newest=when))
    if name_every_model:
        for g, cps in med.items():
            priors.setdefault(gpu_key(g), Prior(cps=cps, runs=2, newest=when))
    return priors, slow


def test_simulated_markets_with_misleading_priors_stay_within_budget() -> None:
    """Fix round 1 (finding 5): the 20 simulated markets in optimise mode, with priors naming
    listed models -- and lying: a slow model and the dearest one named 10x as fast as the true
    fastest, the true fastest named slow. The even seeds leave models unnamed (the spread's
    discovery pick); the odd ones name every model (its fallback). The hard cap and the
    committed-budget invariant hold on this path too -- the world's own bill and the most ever
    committed, billing tails included, never above the budget -- and every run still ends with
    every task verified. A lie can cost time, never the budget: a prior picks only which
    unmeasured model is rented first, as exploration, under the same share and limits."""
    rows = []
    slow_rented = 0
    for seed in range(20):
        mk = _market(seed)
        priors, slow = _misleading_priors(mk, name_every_model=seed % 2 == 1)
        r = _run_market(mk, FleetMode.optimize, priors=priors)
        assert r.bill <= mk.budget + 1e-9, (seed, r.bill, mk.budget)
        assert r.max_committed <= mk.budget + 1e-9, (seed, r.max_committed, mk.budget)
        assert r.finish_s is not None, (seed, r)
        assert r.unused == 0, (seed, r)
        assert sum(r.prior_rents.values()) >= 1, (seed, r)  # the priors were used
        slow_rented += slow in r.prior_rents
        rows.append((seed, slow, r.prior_rents, round(r.bill, 3), mk.budget, r.finish_s))
    # the slow model named fastest is the one a prior steers to, nearly everywhere (20 of 20
    # when written): the lie reached the decisions whose money is pinned above
    assert slow_rented >= 15, rows

