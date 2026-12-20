"""Several providers in one run (multi-provider fleet): the pure core's side (Task 2).

Ids keep their native type -- Vast's ints, RunPod's and Salad's provider-prefixed strings -- and
every sort over them goes through ``id_sort_key``. A host is deduplicated per provider, and only
where the provider names one. Rates, dead launches and priors are per (provider, card): a Vast
RTX 4090 measures nothing about a Salad one. A non-Vast rental is priced with its provider's
traits (billing tail, boot allowance, dead-launch prior); a Vast one exactly as before.

Nothing here touches a provider, R2 or a clock.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from lab.fleet.decide import (
    Rent,
    _Cand,
    _eligible_offers,
    _speed_order,
    _value_order,
    apply_action,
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
    TaskRecord,
    TaskState,
    id_number,
    unseen_dph,
)
from lab.fleet.predict import (
    DEAD_PRIOR,
    Member,
    Prediction,
    Predictor,
    dead_launch_rates,
    gpu_key,
    model_of,
    project,
)
from lab.fleet.priors import run_rates
from lab.fleet.providers.base import Id, Offer, ProviderTraits

T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
RUN = "20261220-120000-a1b2c3"

SALAD = ProviderTraits(billing_tail_s=1860.0, dead_prior=0.10, boot_allowance_s=2400.0,
                       min_interval_s=0.25, self_stop="none", lease_s=None)
RUNPOD = ProviderTraits(billing_tail_s=60.0, dead_prior=0.05, boot_allowance_s=900.0,
                        min_interval_s=0.35, self_stop="own_delete", lease_s=900.0)
TRAITS = {"salad": SALAD, "runpod": RUNPOD}


def _spec(n_tasks: int = 4, **kw: object) -> FleetSpec:
    base: dict[str, object] = dict(
        run_id=RUN, project="laboratory", command="python experiments/x.py",
        tasks=[FleetTask(task_id=f"t{i}", overrides=[f"seed={i}"], seed=i, cycles=100.0)
               for i in range(n_tasks)],
        budget_usd=8.0, mode=FleetMode.fixed, accelerators=["RTX_4090"], machines=3, image="img",
        providers=["vast", "runpod", "salad"],
    )
    base.update(kw)
    return FleetSpec(**base)  # type: ignore[arg-type]


def _offer(oid: Id, dph: float, *, provider: str = "vast", gpu: str = "RTX 4090",
           machine_id: Id | None = -1) -> Offer:
    """A single-GPU offer; Vast's on host ``10_000 + oid`` by default, the others by type (no
    host)."""
    if machine_id == -1:
        machine_id = 10_000 + oid if isinstance(oid, int) else None
    return Offer(
        offer_id=oid, machine_id=machine_id, gpu_name=gpu, num_gpus=1, dph_total=dph,
        reliability=0.99, cpu_cores=16.0, compute_cap=890, cuda_max_good=12.8, disk_gb=100.0,
        inet_down_cost_per_gb=0.001, geolocation="US", dlperf=50.0, provider=provider,
    )


def _rent(spec: FleetSpec, st: FleetState, o: Offer, instance_id: Id) -> FleetState:
    return apply_action(spec, st, Rent(offer=o, slice_usd=0.5, reason="test"), T0,
                        instance_id=instance_id, traits=TRAITS)


def _ids(offers: list[Offer]) -> list[Id]:
    return [o.offer_id for o in offers]


def test_host_dedup_is_per_provider():
    """One run never rents a host twice -- on the provider that named it. A Vast machine on
    host 7 keeps a second Vast offer on host 7 out, but not another provider's offer naming a
    host 7 of its own, and never an offer with no host (a provider that sells by type): two
    such copies of one card are both rented in one tick. A non-Vast machine on host 7 keeps
    no Vast offer out."""
    sp = _spec()
    st = _rent(sp, initial_state(sp), _offer(1, 0.20, machine_id=7), 5001)
    assert (st.machines["m01"].provider, st.machines["m01"].host_id) == ("vast", 7)
    vast_again = _offer(2, 0.21, machine_id=7)
    runpod_7 = _offer("runpod:SECURE:NVIDIA GeForce RTX 4090@1734696000#1", 0.30,
                      provider="runpod", machine_id=7)
    salad_1 = _offer("salad:cls-4090:batch@1734696000#1", 0.25, provider="salad")
    salad_2 = _offer("salad:cls-4090:batch@1734696000#2", 0.25, provider="salad")
    offers = [vast_again, runpod_7, salad_1, salad_2]
    assert _ids(_eligible_offers(sp, st, offers)) == [
        salad_1.offer_id, salad_2.offer_id, runpod_7.offer_id]
    # a machine with no host never blocks an offer with none, in the state or within a tick
    st2 = _rent(sp, st, salad_1, "salad:lab-laboratory-20261220-120000-a1b2c3-m02")
    assert st2.machines["m02"].host_id is None
    assert _ids(_eligible_offers(sp, st2, offers)) == [salad_2.offer_id, runpod_7.offer_id]
    rents = [a for a in decide(sp, initial_state(sp), [salad_1, salad_2, vast_again], T0,
                               traits=TRAITS) if isinstance(a, Rent)]
    assert _ids([r.offer for r in rents]) == [
        vast_again.offer_id, salad_1.offer_id, salad_2.offer_id]
    assert [r.offer.provider for r in rents] == ["vast", "salad", "salad"]  # Rent says where
    # the other way round: another provider's machine on "host 7" keeps no Vast offer out
    st3 = _rent(sp, initial_state(sp), runpod_7, "runpod:pod-1")
    assert _ids(_eligible_offers(sp, st3, [vast_again])) == [vast_again.offer_id]


def test_mixed_ids_sort_and_refuse():
    """Vast's int ids and the others' str ids live side by side: refused ids round-trip through
    JSON with their types and sort ints first, as every id sort does (``id_sort_key``) --
    never a ``TypeError``. A refused str id is never eligible again, like an int one."""
    sp = _spec()
    rp = _offer("runpod:COMMUNITY:x#1", 0.20, provider="runpod")
    st = initial_state(sp).model_copy(update={"refused_offer_ids": [12]})
    st = apply_action(sp, st, Rent(offer=rp, slice_usd=0.5, reason="t"), T0, offer_refused=True)
    assert st.refused_offer_ids == [12, "runpod:COMMUNITY:x#1"]
    again = FleetState.model_validate_json(st.model_dump_json())
    assert again.refused_offer_ids == [12, "runpod:COMMUNITY:x#1"]
    assert [type(i) for i in again.refused_offer_ids] == [int, str]
    assert json.loads(st.model_dump_json())["refused_offer_ids"] == [12, "runpod:COMMUNITY:x#1"]
    st = apply_action(sp, again, Rent(offer=_offer(3, 0.2), slice_usd=0.5, reason="t"), T0,
                      offer_refused=True)
    assert st.refused_offer_ids == [3, 12, "runpod:COMMUNITY:x#1"]
    # equal prices tie on the id: ints first, then strings in order; refused ones are out
    offers = [_offer("salad:b#1", 0.20, provider="salad"), rp, _offer(12, 0.20),
              _offer("runpod:SECURE:y#1", 0.20, provider="runpod"), _offer(99, 0.20),
              _offer(98, 0.20)]
    assert _ids(_eligible_offers(sp, st, offers)) == [98, 99, "runpod:SECURE:y#1", "salad:b#1"]
    # the optimise rankings tie-break on the id the same way
    p = Prediction(usd_per_cycle=1e-9, cps=1e6, basis="measured", n=1)
    cands = [_Cand(o, p, 0.42, 0.0) for o in offers]
    want = [12, 98, 99, "runpod:COMMUNITY:x#1", "runpod:SECURE:y#1", "salad:b#1"]
    assert [c.offer.offer_id for c in _value_order(cands)] == want
    assert [c.offer.offer_id for c in _speed_order(cands)] == want
    # and a whole optimise tick over mixed offers decides without raising
    opt = _spec(mode=FleetMode.optimize, accelerators=None, machines=None, budget_usd=20.0)
    assert any(isinstance(a, Rent) for a in decide(opt, initial_state(opt), offers, T0,
                                                   traits=TRAITS))


def _machine(key: str, provider: str, *, ready_s: float | None = 100.0) -> MachineRecord:
    i = int(key[1:])
    return MachineRecord(
        key=key, provider=provider,
        instance_id=5000 + i if provider == "vast" else f"{provider}:pod-{i}",
        offer_id=100 + i if provider == "vast" else f"{provider}:offer#{i}",
        host_id=9000 + i if provider == "vast" else None, gpu_name="RTX 4090", offer_dph=0.30,
        rented_at=T0, ready_at=T0 + timedelta(seconds=ready_s) if ready_s is not None else None,
        slice_usd=1.0, deadline_at=T0 + timedelta(hours=2), phase=MachinePhase.running,
    )


def _verified(st: FleetState, key: str, tid: str, cycles: float) -> FleetState:
    a = Attempt(n=1, machine_key=key, started_at=T0 + timedelta(seconds=100),
                ended_at=T0 + timedelta(seconds=1100), outcome="ok", cycles=cycles)
    m = st.machines[key].model_copy(update={"cycles_verified": cycles})
    return st.model_copy(update={
        "tasks": {**st.tasks, tid: TaskRecord(task_id=tid, state=TaskState.verified,
                                              attempts=[a])},
        "machines": {**st.machines, key: m},
    })


def test_rates_are_per_provider():
    """A model is (provider, card): measured RTX 4090 rates on Vast are no measurement for a
    Salad RTX 4090 -- its machine has no rate, its offers predict nothing (unmeasured) -- and
    dead launches and the priors memo keep them apart too. Vast's key is the card alone, as
    every state and memo so far has it."""
    st = FleetState(spec_digest="d", machines={
        "m01": _machine("m01", "vast"), "m02": _machine("m02", "salad"),
        "m03": _machine("m03", "vast", ready_s=None), "m04": _machine("m04", "salad"),
    })
    st = _verified(st, "m01", "t0", 1e12)
    now = T0 + timedelta(seconds=1200)
    pred = Predictor.from_state(st, now, in_task_rates={})
    vast_rate = pred.rate_for(st.machines["m01"])
    assert vast_rate is not None and vast_rate.basis == "measured"
    assert pred.rate_for(st.machines["m03"]) == vast_rate  # Vast booting: its model's rate
    assert pred.rate_for(st.machines["m02"]) is None  # Salad: unmeasured, whatever Vast says
    vast_o = _offer(1, 0.30)
    salad_o = _offer("salad:cls:batch@1#1", 0.30, provider="salad")
    assert pred.predict(vast_o).basis == "measured"
    assert pred.predict(salad_o) == Prediction(None, None, "unmeasured", 0)
    assert pred.model(model_of(salad_o)) is None and pred.measured_models() == 1
    assert (model_of(vast_o), model_of(salad_o)) == ("rtx_4090", "salad:rtx_4090")
    assert model_of(st.machines["m02"]) == "salad:rtx_4090"
    # an in-task rate on Salad is Salad's provisional rate, not Vast's
    p2 = Predictor.from_state(st, now, in_task_rates={"m04": 5e8})
    assert p2.predict(salad_o).basis == "provisional"
    assert p2.predict(vast_o).basis == "measured"
    # dead launches: per model, each at its own machine's boot allowance
    dead = dead_launch_rates(st, T0 + timedelta(seconds=1300), boot_allowance_s=1200)
    assert set(dead) == {"rtx_4090", "salad:rtx_4090"}
    assert (dead["rtx_4090"].dead, dead["rtx_4090"].launches) == (1, 2)  # m03 never ready
    # priors: one line per model, the Salad one under its own key
    st = _verified(st, "m02", "t1", 2e12)
    assert set(run_rates(st, now)) == {"rtx_4090", "salad:rtx_4090"}
    # a key keyed again is the same key (priors re-key what they read)
    assert gpu_key("salad:RTX 4090") == gpu_key("salad:rtx_4090") == "salad:rtx_4090"
    assert gpu_key("RTX 4090") == gpu_key("rtx_4090:1") == "rtx_4090"


def test_apply_action_records_provider_and_its_traits():
    """A rent records where it was made: ``provider`` and ``host_id`` always; the provider's
    billing tail and boot allowance only off Vast, so a Vast record is byte-equal with traits
    or without. A non-Vast rental's deadline is its slice less its own tail; with no traits
    for its provider it cannot be priced, and is refused rather than priced as Vast."""
    sp = _spec()
    st0 = initial_state(sp)
    vast = Rent(offer=_offer(1, 0.30), slice_usd=0.5, reason="t")
    plain = apply_action(sp, st0, vast, T0, instance_id=5001)
    with_traits = apply_action(sp, st0, vast, T0, instance_id=5001, traits=TRAITS)
    assert plain.model_dump_json() == with_traits.model_dump_json()
    m = plain.machines["m01"]
    assert (m.provider, m.host_id, m.billing_tail_s, m.boot_allowance_s) == (
        "vast", 10_001, None, None)
    salad = Rent(offer=_offer("salad:cls:batch@1#1", 0.30, provider="salad"), slice_usd=0.5,
                 reason="t")
    st = apply_action(sp, st0, salad, T0, instance_id="salad:lab-x-m01", traits=TRAITS)
    m = st.machines["m01"]
    assert (m.provider, m.instance_id, m.offer_id, m.host_id) == (
        "salad", "salad:lab-x-m01", "salad:cls:batch@1#1", None)
    assert (m.billing_tail_s, m.boot_allowance_s) == (1860.0, 2400.0)
    assert (m.deadline_at - T0).total_seconds() == pytest.approx(
        0.5 / unseen_dph(0.30) * 3600 - 1860, abs=1e-5)
    with pytest.raises(ValueError, match="salad"):
        apply_action(sp, st0, salad, T0, instance_id="salad:lab-x-m01")


def test_non_vast_rent_is_priced_with_its_traits():
    """Off Vast, a rent's slice pays for the provider's own boot window and billing tail, its
    deadline lands where a Vast one's would (after ``slice_s`` or the window, whichever is
    longer), and its dead-launch prior is the provider's; Vast's stay the spec's and 0.42. A
    tick that would price a provider it has no traits for refuses rather than guess."""
    sp = _spec(mode=FleetMode.optimize, accelerators=None, machines=None, budget_usd=20.0)
    offers = [_offer(1, 0.30), _offer("salad:cls:batch@1#1", 0.20, provider="salad")]
    rents = [a for a in decide(sp, initial_state(sp), offers, T0, traits=TRAITS)
             if isinstance(a, Rent)]
    by = {r.offer.provider: r for r in rents}
    assert set(by) == {"vast", "salad"}
    window = SALAD.boot_allowance_s + 2 * sp.tick_s
    assert by["salad"].slice_usd == pytest.approx(
        unseen_dph(0.20) * (max(sp.slice_s, window) + SALAD.billing_tail_s) / 3600)
    assert by["vast"].slice_usd == pytest.approx(
        unseen_dph(0.30) * (sp.slice_s + 2 * sp.tick_s + sp.billing_tail_s) / 3600)
    assert by["salad"].numbers["p_dead"] == pytest.approx(SALAD.dead_prior)
    assert by["vast"].numbers["p_dead"] == pytest.approx(DEAD_PRIOR)
    st = apply_action(sp, initial_state(sp), by["salad"], T0, instance_id="salad:g-m01",
                      traits=TRAITS)
    assert (st.machines["m01"].deadline_at - T0).total_seconds() == pytest.approx(window, abs=1e-5)
    with pytest.raises(ValueError, match="salad"):
        decide(sp, initial_state(sp), offers, T0)


def test_projection_charges_each_member_its_own_tail():
    """A member with its own billing tail (a non-Vast machine or offer) is charged that one;
    the others the run's."""
    p = project(spent_usd=0.0, remaining_cycles=0.0, billing_tail_s=600, members=[
        Member("m01", 1.0, 1.0), Member("m02", 2.0, 1.0, tail_s=1860.0)])
    assert p.tail_usd == pytest.approx(1.0 * 600 + 2.0 * 1860)


def test_decision_numbers_carry_int_ids_only():
    """``Decision.numbers`` are floats: an int id (Vast's) goes in as one, a str id (RunPod's,
    Salad's) only in the reason text."""
    assert id_number(64439048) == 64439048.0
    assert id_number("runpod:abc123") is None and id_number(None) is None
    assert id_number(True) is None
