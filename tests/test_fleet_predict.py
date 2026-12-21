"""The $/cycle predictor and the cost projection (Task 8): pure, no IO, no clock."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from lab.fleet.model import (
    Attempt,
    FleetState,
    MachinePhase,
    MachineRecord,
    TaskRecord,
    TaskState,
)
from lab.fleet.predict import (
    DEFAULT_BOOT_S,
    PROVISIONAL_DISCOUNT,
    Member,
    Prediction,
    Predictor,
    gpu_key,
    machine_rate_cps,
    machine_usd_per_cycle,
    median_boot_s,
    project,
)
from lab.fleet.vast import Offer

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
TAIL = 300


def _at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def _offer(oid: int, dph: float, gpu: str = "RTX 4090") -> Offer:
    return Offer(
        offer_id=oid, machine_id=10_000 + oid, gpu_name=gpu, num_gpus=1, dph_total=dph,
        reliability=0.99, cpu_cores=16.0, compute_cap=890, cuda_max_good=12.8, disk_gb=100.0,
        inet_down_cost_per_gb=0.001, geolocation="US", dlperf=50.0,
    )


def _machine(key: str, gpu: str = "RTX 4090", *, dph: float = 0.36, ready_s: float | None = 100,
             ended_s: float | None = None, billed: float | None = None,
             cycles_verified: float = 0.0) -> MachineRecord:
    return MachineRecord(
        key=key, instance_id=int(key[1:]) + 5000, offer_id=int(key[1:]),
        vast_machine_id=int(key[1:]) + 9000, gpu_name=gpu, offer_dph=dph, billed_dph=billed,
        rented_at=T0, ready_at=_at(ready_s) if ready_s is not None else None,
        ended_at=_at(ended_s) if ended_s is not None else None, slice_usd=1.0,
        deadline_at=_at(7200), cycles_verified=cycles_verified,
        phase=MachinePhase.ended if ended_s is not None else MachinePhase.running,
    )


def _state(machines: list[MachineRecord],
           done: list[tuple[str, str, float, float, float]]) -> FleetState:
    """``done``: (task, machine, started s, ended s, cycles) -- verified attempts."""
    tasks: dict[str, TaskRecord] = {}
    for tid, key, s, e, c in done:
        tasks[tid] = TaskRecord(task_id=tid, state=TaskState.verified, attempts=[Attempt(
            n=1, machine_key=key, started_at=_at(s), ended_at=_at(e), outcome="ok", cycles=c)])
    by_key = {m.key: m.model_copy(update={"cycles_verified": sum(
        c for _, k, _, _, c in done if k == m.key)}) for m in machines}
    return FleetState(spec_digest="d", machines=by_key, tasks=tasks)


def test_machine_rate_is_verified_cycles_over_productive_seconds_since_ready() -> None:
    st = _state([_machine("m01", ready_s=100)],
                [("t0", "m01", 110, 600, 1e9), ("t1", "m01", 610, 1100, 1e9)])
    m = st.machines["m01"]
    # 2e9 verified cycles produced from ready (+100) to the end of the last verified one (+1100)
    assert machine_rate_cps(m, st, _at(1500)) == pytest.approx(2e9 / 1000)
    # not ready, or nothing verified yet: no measured rate
    st2 = _state([_machine("m01", ready_s=None)], [])
    assert machine_rate_cps(st2.machines["m01"], st2, _at(1500)) is None
    st3 = _state([_machine("m01", ready_s=100)], [])
    assert machine_rate_cps(st3.machines["m01"], st3, _at(1500)) is None
    # a result reported after `now` is not yet counted (no time travel)
    assert machine_rate_cps(m, st, _at(800)) == pytest.approx(1e9 / 500)


def test_machine_rate_leaves_out_time_on_a_superseded_attempt() -> None:
    """A machine that lost a task to a backup spent that time on cycles nobody keeps: the time
    is no measure of its speed, and counting it would make the loser read slower still."""
    st = _state([_machine("m01", ready_s=100)],
                [("t0", "m01", 110, 600, 1e9), ("t2", "m01", 1610, 2100, 1e9)])
    lost = TaskRecord(task_id="t1", state=TaskState.verified, attempts=[
        Attempt(n=1, machine_key="m01", started_at=_at(600), ended_at=_at(1600),
                outcome="superseded"),
        Attempt(n=2, machine_key="m02", started_at=_at(700), ended_at=_at(1600), outcome="ok",
                cycles=1e9, backup=True)])
    st = st.model_copy(update={"tasks": {**st.tasks, "t1": lost}})
    # 2e9 verified over +100..+2100 less the 1000 s on t1
    assert machine_rate_cps(st.machines["m01"], st, _at(2500)) == pytest.approx(2e9 / 1000)
    # only the part inside the span measured: before t2 verified, the span ends at +600
    assert machine_rate_cps(st.machines["m01"], st, _at(1800)) == pytest.approx(1e9 / 500)


def test_machine_usd_per_cycle_counts_the_whole_rental() -> None:
    st = _state([_machine("m01", dph=0.36, billed=0.72, ready_s=300)],
                [("t0", "m01", 310, 1000, 1e9)])
    m = st.machines["m01"]
    # live: billed price x rent-to-now (boot included), over verified cycles
    assert machine_usd_per_cycle(m, _at(1800), billing_tail_s=TAIL) == pytest.approx(
        0.72 * 1800 / 3600 / 1e9)
    # ended: its billing tail is part of what it cost
    ended = m.model_copy(update={"ended_at": _at(1800), "phase": MachinePhase.ended})
    assert machine_usd_per_cycle(ended, _at(9999), billing_tail_s=TAIL) == pytest.approx(
        0.72 * (1800 + TAIL) / 3600 / 1e9)
    assert machine_usd_per_cycle(_machine("m02"), _at(1800), billing_tail_s=TAIL) is None


def test_predict_uses_model_median_scaled_by_price() -> None:
    # three measured RTX 4090s at 1, 2 and 4 Gcycles/s (median 2), whatever they cost per hour
    st = _state(
        [_machine("m01", dph=0.30), _machine("m02", "RTX_4090", dph=0.50),
         _machine("m03", "rtx 4090", dph=0.40, ended_s=4000)],
        [("t0", "m01", 100, 1100, 1e12), ("t1", "m02", 100, 1100, 2e12),
         ("t2", "m03", 100, 1100, 4e12)],
    )
    p = Predictor.from_state(st, _at(2000), in_task_rates={})
    for dph in (0.20, 0.72):
        got = p.predict(_offer(1, dph))
        assert got.basis == "measured" and got.n == 3
        assert got.cps == pytest.approx(2e9)
        # the model's rate at *this offer's* price
        assert got.usd_per_cycle == pytest.approx(dph / 3600 / 2e9)
    assert p.predict(_offer(2, 0.2, gpu="RTX 4090")).usd_per_cycle == pytest.approx(
        0.2 / 3600 / 2e9)


def test_unmeasured_model_predicts_none() -> None:
    st = _state([_machine("m01")], [("t0", "m01", 100, 1100, 1e12)])
    p = Predictor.from_state(st, _at(2000), in_task_rates={})
    assert p.predict(_offer(1, 0.2, gpu="RTX 3090")) == Prediction(
        usd_per_cycle=None, cps=None, basis="unmeasured", n=0)
    # a machine of the model that is up but has delivered nothing is no measurement either
    st2 = _state([_machine("m01", "RTX 3090")], [])
    p2 = Predictor.from_state(st2, _at(2000), in_task_rates={})
    assert p2.predict(_offer(1, 0.2, gpu="RTX 3090")).basis == "unmeasured"


def test_provisional_rate_until_the_first_verified_task() -> None:
    st = _state([_machine("m01", "RTX 3090"), _machine("m02", "RTX 3090")], [])
    rates = {"m01": 3e9, "m02": 1e9, "m99": 7e9}  # m99 is no machine of this run
    p = Predictor.from_state(st, _at(500), in_task_rates=rates)
    got = p.predict(_offer(1, 0.36, gpu="RTX 3090"))
    assert (got.basis, got.n) == ("provisional", 2)
    # R35: an in-task rate leaves out start-up, so it is discounted until it is verified
    assert PROVISIONAL_DISCOUNT == 0.8
    assert got.cps == pytest.approx(0.8 * 2e9)
    assert got.usd_per_cycle == pytest.approx(0.36 / 3600 / (0.8 * 2e9))
    # one verified task on the model: measured machines alone decide, provisional ones drop out
    st2 = _state([_machine("m01", "RTX 3090"), _machine("m02", "RTX 3090")],
                 [("t0", "m02", 100, 1100, 5e11)])
    got2 = Predictor.from_state(st2, _at(1200), in_task_rates=rates).predict(
        _offer(1, 0.36, gpu="RTX 3090"))
    assert (got2.basis, got2.n, got2.cps) == ("measured", 1, pytest.approx(5e8))


@pytest.mark.parametrize("bad", [0.0, -1.0, math.nan, math.inf])
def test_in_task_rate_that_is_not_a_rate_is_ignored(bad: float) -> None:
    st = _state([_machine("m01", "RTX 3090")], [])
    p = Predictor.from_state(st, _at(500), in_task_rates={"m01": bad})
    assert p.predict(_offer(1, 0.36, gpu="RTX 3090")).basis == "unmeasured"


def test_rate_for_a_machine_prefers_its_own_then_its_model() -> None:
    st = _state([_machine("m01"), _machine("m02"), _machine("m03", ready_s=None)],
                [("t0", "m01", 100, 1100, 1e12)])
    p = Predictor.from_state(st, _at(1200), in_task_rates={"m02": 3e9})
    own = p.rate_for(st.machines["m01"])
    assert own is not None and (own.cps, own.basis) == (pytest.approx(1e9), "measured")
    prov = p.rate_for(st.machines["m02"])
    assert prov is not None and (prov.cps, prov.basis) == (pytest.approx(0.8 * 3e9),
                                                           "provisional")
    model = p.rate_for(st.machines["m03"])  # booting: its model's measured median
    assert model is not None and (model.cps, model.basis) == (pytest.approx(1e9), "measured")
    other = _machine("m04", "RTX 3090")
    assert p.rate_for(other) is None


def test_gpu_key_spellings() -> None:
    assert gpu_key("RTX 4090") == gpu_key("RTX_4090") == gpu_key("rtx_4090:1") == "rtx_4090"


def test_median_boot() -> None:
    young = _machine("m03", ready_s=None).model_copy(update={"rented_at": _at(300)})
    st = _state([_machine("m01", ready_s=100), _machine("m02", ready_s=400), young], [])
    # m03 has booted for 200 s, under the 250 s finished boots read: no evidence either way
    assert median_boot_s(st, _at(500)) == pytest.approx(250)
    assert median_boot_s(_state([], []), _at(500)) == DEFAULT_BOOT_S


def _booting(key: str, age_s: float, now_s: float, **update: object) -> MachineRecord:
    """A placed machine rented ``age_s`` before ``now_s`` that has not been ready yet."""
    m = _machine(key, ready_s=None).model_copy(update={
        "rented_at": _at(now_s - age_s), "phase": MachinePhase.booting})
    return m.model_copy(update=update)


def test_median_boot_counts_long_running_boots_as_lower_bounds() -> None:
    """Task 13-live, run 2 at 06:18:16: the median boot read 90 s (finished boots only) while
    five machines had been booting for 8-14 min; two of them then took 1,140 s and 630 s. A
    machine still booting has booted for *at least* its age: one older than the finished-only
    median joins the sample at its age (right-censored), and the median of the combined
    sample is the estimate -- never below the finished-only one."""
    now_s = 3000.0
    ready = _machine("m01", ready_s=90)
    ages = [480, 570, 660, 750, 840]
    booting = [_booting(f"m{2 + i:02d}", a, now_s) for i, a in enumerate(ages)]
    st = _state([ready, *booting], [])
    est = median_boot_s(st, _at(now_s))
    combined = sorted([90.0, *ages])
    assert est == pytest.approx((combined[2] + combined[3]) / 2)  # 615 s
    assert est >= 90.0
    # what does not count: a boot that ended (a dead launch, or the run ended it), an
    # unknown create (no instance id), and a machine on its way out (destroyed, not booting)
    out = [_booting("m10", 900, now_s, ended_at=_at(now_s - 10), phase=MachinePhase.ended),
           _booting("m11", 900, now_s, instance_id=None, phase=MachinePhase.requested),
           _booting("m12", 900, now_s, phase=MachinePhase.releasing)]
    assert median_boot_s(_state([ready, *booting, *out], []), _at(now_s)) == pytest.approx(est)
    # before any machine was ready: the default, raised by boots already longer than it
    st0 = _state([_booting("m02", 480, now_s), _booting("m03", 200, now_s)], [])
    assert median_boot_s(st0, _at(now_s)) == pytest.approx(480)


def test_median_boot_ignores_short_in_progress_boots() -> None:
    """A machine booting for less than the finished-only median says nothing new (it may yet
    be quick): it is left out, so the estimate never drops below what finished boots read."""
    now_s = 3000.0
    st = _state([_machine("m01", ready_s=90), _machine("m02", ready_s=150),
                 _booting("m03", 60, now_s), _booting("m04", 100, now_s)], [])
    assert median_boot_s(st, _at(now_s)) == pytest.approx(120)
    assert median_boot_s(_state([_booting("m03", 60, now_s)], []), _at(now_s)) == DEFAULT_BOOT_S


def test_projection_is_spent_plus_each_machines_share_at_its_value() -> None:
    """W cycles left, machines i at price p_i ($/s) and rate r_i: each does its share
    W r_i / R at its own p_i / r_i, so the work costs W P / R and ends in W / R seconds."""
    a = Member("m01", usd_per_s=0.2 / 3600, cps=1e9)
    b = Member("m02", usd_per_s=0.5 / 3600, cps=4e9)
    w = 1e13
    pr = project(spent_usd=1.0, remaining_cycles=w, members=[a, b], billing_tail_s=TAIL)
    share_a, share_b = w * 1e9 / 5e9, w * 4e9 / 5e9
    work = share_a * a.usd_per_s / 1e9 + share_b * b.usd_per_s / 4e9
    tail = (a.usd_per_s + b.usd_per_s) * TAIL
    assert pr.work_usd == pytest.approx(work)
    assert pr.total_usd == pytest.approx(1.0 + work + tail)
    assert pr.finish_s == pytest.approx(w / 5e9)
    assert pr.fleet_cps == pytest.approx(5e9)
    # a machine with no rate holds what it may still spend and does no work in the plan
    c = Member("m03", usd_per_s=1.0 / 3600, cps=None, hold_usd=0.4)
    pr2 = project(spent_usd=1.0, remaining_cycles=w, members=[a, b, c], billing_tail_s=TAIL,
                  extra_usd=0.05)
    assert pr2.total_usd == pytest.approx(1.0 + work + tail + 0.4 + 0.05)
    # no rate at all: the work's cost and its end are unknown, never zero
    pr3 = project(spent_usd=1.0, remaining_cycles=w, members=[c], billing_tail_s=TAIL)
    assert pr3.total_usd is None and pr3.finish_s is None and pr3.work_usd is None
    # nothing left: what is spent and held
    pr4 = project(spent_usd=1.0, remaining_cycles=0, members=[a, c], billing_tail_s=TAIL)
    assert pr4.finish_s == 0 and pr4.total_usd == pytest.approx(
        1.0 + 0.4 + a.usd_per_s * TAIL)
