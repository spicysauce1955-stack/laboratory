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
)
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
    """A state with ``ms`` live and measured, observed at ``now_s`` (listed, statuses fresh)."""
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
        instances_alive={5000 + i for i in range(len(ms))}), sp, now)
    return st, now


EXPLOIT_KEYS = {"predicted_usd_per_cycle", "predicted_cps", "basis_code", "prediction_n",
                "projected_total_usd", "budget_usd", "remaining_cycles"}


def _eval_reads(numbers: dict[str, float]) -> tuple[list[str], list[str]]:
    """The keys ``scripts/fleet_eval.py`` reads as a finish prediction / a projected total."""
    return ([k for k in numbers if fe.FINISH_KEY_RE.search(k)],
            [k for k in numbers if fe.PROJECTED_KEY_RE.search(k)])


# --------------------------------------------------------------------------------------------
# The opening spread and exploration


def test_opening_spread_one_per_model() -> None:
    offers = [
        _offer(1, 0.06, "RTX 3060"), _offer(2, 0.05, "RTX 3060"),
        _offer(3, 0.07, "RTX 3070"),
        _offer(4, 0.15, "RTX 3090"), _offer(5, 0.12, "RTX 3090"),
        _offer(6, 0.30, "RTX 4090"),
        _offer(7, 1.80, "H100 SXM"),
        _offer(8, 0.09, "RTX 3060", machine_id=10_002),  # same host as offer 2: rented once
    ]
    sp = _ospec(n_tasks=20)
    assert sp.explore_models == 4
    rents = _of(decide(sp, initial_state(sp), offers, T0), Rent)
    # the best-priced offer of each of the 4 cheapest-per-hour models, cheapest model first
    assert [r.offer.offer_id for r in rents] == [2, 3, 5, 6]
    for r in rents:
        assert r.explore and fe.EXPLORE_RE.search(r.reason) and "opening spread" in r.reason
        assert r.numbers["basis_code"] == 0 and r.numbers["budget_usd"] == sp.budget_usd
        assert "predicted_usd_per_cycle" not in r.numbers  # unmeasured: no figure is invented
    # restricted to the named models; never more machines than tasks or max_machines
    sp2 = _ospec(n_tasks=20, accelerators=["RTX_3090", "H100 SXM"])
    assert [r.offer.offer_id for r in _of(decide(sp2, initial_state(sp2), offers, T0), Rent)] == [
        5, 7]
    sp3 = _ospec(n_tasks=2)
    assert len(_of(decide(sp3, initial_state(sp3), offers, T0), Rent)) == 2
    sp4 = _ospec(n_tasks=20, max_machines=3)
    assert len(_of(decide(sp4, initial_state(sp4), offers, T0), Rent)) == 3
    sp5 = _ospec(n_tasks=20, explore_models=2)
    assert [r.offer.offer_id for r in _of(decide(sp5, initial_state(sp5), offers, T0), Rent)] == [
        2, 3]
    # the spread keeps the reserve: it commits at most budget x (1 - reserve_frac)
    one = rents[0].slice_usd
    sp6 = _ospec(n_tasks=20, budget_usd=round(one * 2.5 / 0.9, 6))
    got = _of(decide(sp6, initial_state(sp6), offers, T0), Rent)
    assert sum(r.slice_usd for r in got) <= sp6.budget_usd * (1 - sp6.reserve_frac) + 1e-9


def test_opening_rent_is_recorded_as_exploration_spend() -> None:
    sp = _ospec(n_tasks=4)
    (r, *_) = _of(decide(sp, initial_state(sp), [_offer(1, 0.3)], T0), Rent)
    st = apply_action(sp, initial_state(sp), r, T0, instance_id=7001)
    assert st.machines["m01"].explore_usd == pytest.approx(r.slice_usd)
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
    """Remaining work at the fleet's rate no longer than 2 x the median boot: renting stops."""
    fleet = [_M("m01", "RTX 4090", 0.5, 4e6, done=1, busy="t1"),
             _M("m02", "RTX 4090", 0.5, 4e6, done=1, busy="t3")]
    offers = [_offer(21, 0.5, "RTX 4090")]
    # 4 tasks of 1e9: 2 verified, 2 running, plus one pending: 3e9 cycles at 8e6/s = 375 s,
    # under 2 x 300 s (median boot)
    sp = _ospec(n_tasks=5, cycles=1e9)
    st, now = _fleet(sp, fleet, 1500)
    assert _of(decide(sp, st, offers, now), Rent) == []
    # the same fleet with ten times the work left rents
    sp2 = _ospec(n_tasks=5, cycles=1e10)
    st2, now2 = _fleet(sp2, fleet, 3000)
    assert _of(decide(sp2, st2, offers, now2), Rent)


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
# A seeded simulated market


CATALOG = [  # model, base $/h, base cycles/s
    ("RTX 3060", 0.07, 0.6e9), ("RTX 3070", 0.09, 0.9e9), ("RTX 4070", 0.14, 1.3e9),
    ("RTX 3090", 0.18, 1.6e9), ("RTX 4090", 0.35, 3.5e9), ("RTX 5090", 0.60, 5.5e9),
    ("A100 PCIE", 0.80, 4.5e9), ("H100 SXM", 1.90, 8.0e9),
]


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
    return _Market(hosts, tasks, cycles, round(est * rng.uniform(1.3, 3.0), 4), cheap.gpu)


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
    billed up to 4% over the offer. The same tasks and budget run in optimise mode
    (``max_machines`` 6) and as a fixed fleet of 6 of the cheapest-per-hour model.

    Never over budget, either way -- the world's own bill, billing tails included. Optimise
    finishes no later than the fixed fleet in at least 15 of 20: a regression guard against an
    optimiser that does worse than not optimising, not a claim about how much better it is."""
    wins = 0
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
        wins += o <= f
        rows.append((seed, o, f, round(opt.bill, 3), round(fix.bill, 3), mk.budget, opt.models))
    assert wins >= 15, rows
