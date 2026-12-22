"""Several providers in one run (multi-provider fleet): the pure core's side (Task 2).

Ids keep their native type -- Vast's ints, RunPod's and Salad's provider-prefixed strings -- and
every sort over them goes through ``id_sort_key``. A host is deduplicated per provider, and only
where the provider names one. Rates, dead launches and priors are per (provider, card): a Vast
RTX 4090 measures nothing about a Salad one. A non-Vast rental is priced with its provider's
traits (billing tail, boot allowance, dead-launch prior); a Vast one exactly as before.

The core's tests touch no provider, R2 or clock. The loop's and the backend's (Task 3) run in the
simulated world of ``test_fleet_loop`` -- a fake Vast account, a fake bucket, simulated workers
-- with a second provider, :class:`FakeProvider`, that sells by type on the same clock.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from test_fleet_backend import _account, _destroyed, _fleet_run
from test_fleet_backend import _spec as _backend_spec
from test_fleet_loop import (
    OTHER_RUN,
    PROJECT,
    SimWorker,
    World,
    _assert_foreign_untouched,
    _decisions,
    _setup,
    _state,
    _t_of,
)
from test_fleet_loop import RUN as LOOP_RUN
from test_fleet_loop import T0 as LOOP_T0
from test_fleet_loop import _offer as _loop_offer

import lab.backends.fleet as fleet_backend
import lab.fleet.loop as loop_mod
from lab.backends.fleet import SPEC_FILE, STOP_FILE, FleetBackend, destroy_round
from lab.fleet import boot
from lab.fleet.coord import FleetStore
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
from lab.fleet.loop import run_loop
from lab.fleet.model import (
    Assignment,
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
from lab.fleet.onstart import MAX_ONSTART_CHARS, build_onstart, worker_args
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
from lab.fleet.providers import PROVIDER_NAMES, build_providers
from lab.fleet.providers.base import (
    BootPayload,
    Id,
    Instance,
    Offer,
    ProviderTraits,
    RentResult,
)
from lab.fleet.vast import VastFleet, fleet_label, instance_from_vast, run_label_re
from lab.models import JobState
from lab.store import JobStore
from fakes.fake_salad import ORG as SALAD_ORG
from fakes.fake_salad import PROJECT as SALAD_PROJECT
from fakes.fake_salad import keep_watcher_alive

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


def test_unread_provider_machines_are_no_news():
    """``Observation.unread_providers`` (R24 per provider): a machine on a provider whose
    listing was not read is never ended, and no unlisted read is counted, however many
    listings of the others miss it -- nor is a create of unknown outcome there taken for
    "never created". The same machines on a listed provider that misses them are ended."""
    from lab.fleet.decide import Observation, apply_observation
    spec = _spec(machines=3)
    st = initial_state(spec)
    rp = _machine("m01", "runpod")
    unknown = _machine("m02", "runpod").model_copy(update={"instance_id": None,
                                                         "phase": MachinePhase.requested})
    v = _machine("m03", "vast")
    st = st.model_copy(update={"machines": {"m01": rp, "m02": unknown, "m03": v},
                               "next_machine_index": 4})
    blind = st
    for k in range(1, 4):
        now = T0 + timedelta(seconds=300 + 30 * k)
        obs = Observation(statuses={}, results={}, verified={},
                          instances_alive={v.instance_id}, instance_keys={v.instance_id: "m03"},
                          unread_providers=frozenset({"runpod"}))
        blind = apply_observation(blind, obs, spec, now)
    for key in ("m01", "m02"):
        assert blind.machines[key].ended_at is None, blind.machines[key].end_reason
        assert blind.machines[key].unlisted_reads == 0
    assert blind.machines["m03"].last_listed_at == T0 + timedelta(seconds=390)

    seen = st
    for k in range(1, 4):
        now = T0 + timedelta(seconds=300 + 30 * k)
        obs = Observation(statuses={}, results={}, verified={},
                          instances_alive={v.instance_id}, instance_keys={v.instance_id: "m03"})
        seen = apply_observation(seen, obs, spec, now)
    assert "no longer listed" in (seen.machines["m01"].end_reason or "")
    assert "never created" in (seen.machines["m02"].end_reason or "")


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


# ================================================================================================
# The loop and the backend over a set of providers (Task 3), end to end in the simulated world of
# ``test_fleet_loop``: Vast is its ``FakeVast`` account, the second provider a ``FakeProvider``
# that sells by type, on the same clock and bucket.


class OneTaskWorker(SimWorker):
    """A worker whose machine dies once it has delivered its first result: it leaves the
    provider's listing and publishes nothing more."""

    def _deliver(self, a: Assignment, started: float, now: float) -> None:
        super()._deliver(a, started, now)
        self.end("died after one task")

    def _publish(self, phase: str, now: float, run: tuple[str, int] | None = None) -> None:
        if self.alive:
            super()._publish(phase, now, run)


class FakeProvider:
    """A provider that sells by type (no host), in memory on the :class:`World`'s clock. Each
    search lists every card of ``stock`` ``capacity`` times under fresh ids
    (``<name>:SECURE:<gpu>@<stamp>#<k>``, the stamp the search's wall second); a rent starts a
    :class:`SimWorker` from the boot script; a machine leaves the listing when it is destroyed
    or its worker ends itself. ``world=None``: no workers (a listing and destroys only)."""

    def __init__(self, world: World | None, name: str = "runpod", *,
                 stock: tuple[tuple[str, float, int], ...] = (("RTX 4090", 0.25, 1),),
                 lease_s: float | None = None) -> None:
        self.world = world
        self.name = name
        self.traits = ProviderTraits(billing_tail_s=60.0, dead_prior=0.15,
                                     boot_allowance_s=900.0, min_interval_s=0.0,
                                     self_stop="own_delete", lease_s=lease_s)
        self.last_search: list[str] = []
        self.stock = list(stock)
        self.pods: dict[Id, str] = {}  # instance id -> label, until destroyed
        self.next_n = 0
        self.one_task = False
        self.search_error: Exception | None = None
        self.list_error: Exception | None = None
        self.rent_reply: RentResult | None = None
        self.searches: list[float] = []
        self.rents: list[tuple[float, Offer]] = []
        self.destroys: list[Id] = []
        self.renews: list[tuple[float, Id, datetime]] = []
        self.boots: list[tuple[str, BootPayload]] = []  # (label, boot) of every rent

    def _t(self) -> float:
        return self.world.t if self.world is not None else 0.0

    def search(self, *, gpu_names: list[str] | None, disk_gb: int, min_cuda: float | None,
               dead: object, price_bands: int, max_s: float | None) -> list[Offer]:
        self.searches.append(self._t())
        if self.search_error is not None:
            raise self.search_error
        stamp = int(self.world.true_wall()) if self.world is not None else 0
        out = [
            Offer(offer_id=f"{self.name}:SECURE:{gpu}@{stamp}#{k}", machine_id=None,
                  gpu_name=gpu, num_gpus=1, dph_total=dph, reliability=1.0, cpu_cores=None,
                  compute_cap=None, cuda_max_good=None, disk_gb=None,
                  inet_down_cost_per_gb=None, geolocation=None, dlperf=None,
                  provider=self.name, tier="SECURE", provider_ref=gpu)
            for gpu, dph, cap in self.stock for k in range(1, cap + 1)
        ]
        self.last_search = [f"{len(out)} offers"]
        return out

    def rent(self, offer: Offer, *, label: str, image: str, disk_gb: int,
             boot: BootPayload) -> RentResult:
        self.rents.append((self._t(), offer))
        self.boots.append((label, boot))
        if self.rent_reply is not None:
            return self.rent_reply
        self.next_n += 1
        iid = f"{self.name}:{self.next_n}"
        self.pods[iid] = label
        if self.world is not None:
            cls = OneTaskWorker if self.one_task else SimWorker
            w = cls(self.world, iid, boot.script)  # type: ignore[arg-type]
            w.gpu = offer.gpu_name
            self.world.workers[iid] = w  # type: ignore[index]
        return RentResult(iid, None)

    def _listed(self) -> list[Id]:
        workers: dict[Any, SimWorker] = self.world.workers if self.world is not None else {}
        return [i for i in self.pods if i not in workers or workers[i].alive]

    def destroy(self, instance_id: Id) -> Literal["confirmed", "failed", "unknown"]:
        self.destroys.append(instance_id)
        self.pods.pop(instance_id, None)
        if self.world is not None and instance_id in self.world.workers:
            self.world.workers[instance_id].alive = False  # type: ignore[index]
        return "confirmed"

    def _instance(self, iid: Id) -> Instance:
        return Instance(provider=self.name, instance_id=iid, label=self.pods[iid],
                        billed_dph=0.25, host_id=None, state="RUNNING", bills=True,
                        raw={"id": iid, "label": self.pods[iid]})

    def instances_for_run(self, run_id: str, project: str) -> list[Instance]:
        if self.list_error is not None:
            raise self.list_error
        pat = run_label_re(run_id, project)
        return [self._instance(i) for i in self._listed() if pat.fullmatch(self.pods[i])]

    def fleet_instances(self) -> list[Instance]:
        return [self._instance(i) for i in self._listed()]

    def renew(self, instance_id: Id, until: datetime) -> bool:
        self.renews.append((self._t(), instance_id, until))
        return True


def _run_multi(world: World, store: JobStore, tmp_path: Path, rp: FakeProvider, *,
               max_ticks: int | None = 200, **kw: Any) -> None:
    run_loop(
        LOOP_RUN, home=store.home, repo=tmp_path / "repo",
        providers={"vast": VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
                   rp.name: rp},
        store=FleetStore(world.r2, LOOP_RUN), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, max_ticks=max_ticks, **kw,
    )


def _two_providers(tmp_path: Path, world: World, **kw: Any) -> tuple[JobStore, FleetSpec]:
    fields: dict[str, Any] = {"n_tasks": 6, "machines": 2, "providers": ["vast", "runpod"]}
    fields.update(kw)
    return _setup(tmp_path, world, **fields)


def test_two_provider_run_succeeds(tmp_path: Path) -> None:
    """A fixed run over Vast and a by-type provider rents on both (the cheaper RunPod card
    first, its one copy, then Vast) and ends ``succeeded`` with every machine of the run
    destroyed on its own provider -- and nothing of anyone else's touched."""
    world = World()
    rp = FakeProvider(world)
    store, spec = _two_providers(tmp_path, world)
    _run_multi(world, store, tmp_path, rp)

    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    st = _state(store)
    assert {x.provider for x in st.machines.values()} == {"vast", "runpod"}
    assert rp.rents and world.calls_named("create_instance")
    assert world.ours() == [] and rp.fleet_instances() == []  # every machine gone
    _assert_foreign_untouched(world)
    for x in st.machines.values():  # each destroyed (or ended) on its own provider only
        assert x.ended_at is not None
        if x.provider == "runpod":
            assert isinstance(x.instance_id, str) and x.billing_tail_s == 60.0
    assert all(isinstance(i, str) for i in rp.destroys)
    assert all(isinstance(kw["id"], int) for kw in world.calls_named("destroy_instance"))
    assert m.fleet is not None and 0 < m.fleet.spent_usd <= spec.budget_usd
    # `lab status`'s per-provider figures: every machine and dollar on its own provider
    by = m.fleet.providers
    assert list(by) == ["vast", "runpod"]
    assert sum(p.machines_total for p in by.values()) == m.fleet.machines_total == len(
        st.machines)
    assert by["runpod"].machines_total == sum(x.provider == "runpod" for x in st.machines.values())
    assert all(p.machines_live == 0 for p in by.values())
    assert sum(p.spent_usd for p in by.values()) == pytest.approx(m.fleet.spent_usd)
    assert by["vast"].spent_usd > 0 and by["runpod"].spent_usd > 0


def test_a_vast_only_runs_manifest_carries_no_provider_figures(tmp_path: Path) -> None:
    """A run naming Vast alone mirrors no per-provider figures: its manifest's ``fleet`` is
    shaped exactly as before ``providers`` existed."""
    world = World()
    store, _ = _setup(tmp_path, world, n_tasks=2, machines=1)
    run_loop(LOOP_RUN, home=store.home, repo=tmp_path / "repo",
             providers={"vast": VastFleet(world, min_interval_s=0.0, sleep=lambda s: None)},
             store=FleetStore(world.r2, LOOP_RUN), clock=world.clock, sleep=world.sleep,
             wall=world.loop_wall, max_ticks=200)
    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.fleet is not None and m.fleet.providers == {}
    assert '"providers"' not in store.manifest_path(LOOP_RUN).read_text()


def test_one_provider_search_failing_keeps_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review Focus 1: one provider's search failing every tick leaves out only its offers. The
    run still rents on Vast from the first tick and succeeds; it never reads as "can rent
    nothing", and the failure is logged redacted."""
    world = World()
    rp = FakeProvider(world)
    rp.search_error = RuntimeError(
        "503 for url: https://rest.runpod.io/v1/pods?api_key=SECRETSECRET123")
    store, _ = _two_providers(tmp_path, world)
    _run_multi(world, store, tmp_path, rp)

    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert "no matching offers" not in (m.end_reason or "")
    assert len(rp.searches) >= 1 and not rp.rents
    rents = [d for d in _decisions(store) if d["kind"] == "rent"]
    assert rents and min(_t_of(d["at"]) for d in rents) == 0.0  # Vast rented on tick one
    assert {x.provider for x in _state(store).machines.values()} == {"vast"}
    err = capsys.readouterr().err
    assert "runpod" in err and "SECRETSECRET123" not in err


def test_one_provider_down_search_and_listing_keeps_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review Focus 1, the final review's probe: RunPod is down -- its search *and* its listing
    fail from tick one. R24 is judged per provider: RunPod is left out (its offers are not
    taken, nothing is rented there) while Vast's listing still counts, so the run rents on Vast
    from tick one and succeeds. RunPod was never rented on, so it holds nothing of the run and
    its unreadable listing does not keep the teardown from being confirmed; the detail says
    so. Nothing is logged unredacted."""
    world = World()
    rp = FakeProvider(world)
    rp.search_error = RuntimeError(
        "503 for url: https://rest.runpod.io/v1/pods?api_key=SECRETSECRET123")
    rp.list_error = RuntimeError("runpod 502 Bad Gateway")
    store, _ = _two_providers(tmp_path, world)
    _run_multi(world, store, tmp_path, rp)

    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert "no matching offers" not in (m.end_reason or "")
    assert not rp.rents and not rp.destroys
    rents = [d for d in _decisions(store) if d["kind"] == "rent"]
    assert rents and min(_t_of(d["at"]) for d in rents) == 0.0  # Vast rented on tick one
    st = _state(store)
    assert {x.provider for x in st.machines.values()} == {"vast"}
    assert all(t.state is TaskState.verified for t in st.tasks.values())
    assert m.teardown_status == "succeeded", m.teardown_detail
    detail = m.teardown_detail or {}
    assert detail["remaining"] == [] and "errors" not in detail
    assert list(detail["unlisted_never_rented"]) == ["runpod"]
    assert "never rented on" in detail["unlisted_never_rented"]["runpod"]
    assert world.ours() == []
    _assert_foreign_untouched(world)
    left_out = [d for d in _decisions(store)
                if d["kind"] == "skip" and "offers left out on RunPod" in d["reason"]]
    assert len(left_out) == 1  # recorded once for the whole outage
    err = capsys.readouterr().err
    assert "SECRETSECRET123" not in err


def test_one_provider_listing_outage_mid_run_is_no_news(tmp_path: Path) -> None:
    """R24 per provider, mid-run: RunPod's listing fails for a stretch while a RunPod machine
    is live. That machine is no news meanwhile -- never ended, struck or re-priced on absence,
    and it keeps working through its status -- while Vast's listing still counts and Vast keeps
    renting; nothing is rented on RunPod. When RunPod lists again the machine is observed
    normally (listed, last seen after the outage) and the run ends ``succeeded`` with its
    teardown confirmed on both providers."""
    world = World(offers=[])  # Vast sells nothing until the outage: RunPod is rented first
    rp = FakeProvider(world)
    store, _ = _two_providers(tmp_path, world, n_tasks=8)
    real_sleep = world.sleep
    outage = (100.0, 500.0)
    listed_in_outage: list[float] = []

    def sleep(s: float) -> None:
        real_sleep(s)
        if outage[0] <= world.t < outage[1]:
            if rp.list_error is None:
                rp.list_error = RuntimeError("runpod 502 Bad Gateway")
                world.offers = [_loop_offer(i) for i in range(1, 5)]  # Vast has stock now
        elif world.t >= outage[1]:
            rp.list_error = None

    real_list = rp.instances_for_run

    def instances_for_run(run_id: str, project: str) -> list[Instance]:
        got = real_list(run_id, project)
        if outage[0] <= world.t < outage[1]:
            listed_in_outage.append(world.t)  # never reached: the listing raises first
        return got

    rp.instances_for_run = instances_for_run  # type: ignore[method-assign]
    world.sleep = sleep  # type: ignore[method-assign]
    _run_multi(world, store, tmp_path, rp, max_ticks=400)

    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    assert not listed_in_outage
    st = _state(store)
    runpod = [x for x in st.machines.values() if x.provider == "runpod"]
    t0 = datetime.fromtimestamp(LOOP_T0, timezone.utc)
    assert len(runpod) == 1 and runpod[0].rented_at == t0
    rp_m = runpod[0]
    # no news during the outage: still the same machine, never ended on absence, and seen
    # again once RunPod lists again
    assert "no longer listed" not in (rp_m.end_reason or "")
    assert rp_m.last_listed_at is not None
    assert (rp_m.last_listed_at - t0).total_seconds() >= outage[1]
    assert rp_m.cycles_verified > 0  # it worked through the outage (its status, not listing)
    ds = _decisions(store)
    ended = [d for d in ds if d.get("target") == rp_m.key and d["kind"] == "destroy"]
    assert all(_t_of(d["at"]) >= outage[1] for d in ended)
    # Vast kept renting during the outage (an int instance id); RunPod rented nothing then
    vast_rents = [d for d in ds if d["kind"] == "rent" and d["numbers"].get("instance_id")
                  and outage[0] <= _t_of(d["at"]) < outage[1]]
    assert vast_rents
    assert all(not (outage[0] <= t < outage[1]) for t, _ in rp.rents)
    assert {x.provider for x in st.machines.values()} == {"vast", "runpod"}
    notes = [d["reason"] for d in ds if d["kind"] == "skip"]
    assert sum("offers left out on RunPod" in r for r in notes) == 1
    assert sum("every provider of the run lists again" in r for r in notes) == 1
    assert world.ours() == [] and rp.fleet_instances() == []


def test_stop_provider_stops_only_that_provider(tmp_path: Path) -> None:
    """A provider that answers a rent with ``stop_provider`` leaves this run's rentable set:
    a ``skip`` decision names it and why, it is never searched or rented again, its stop is
    in the saved state (a restart keeps it), and Vast carries the run to its end."""
    world = World()
    rp = FakeProvider(world)
    rp.rent_reply = RentResult(None, "409 Conflict: GPU cap reached", refused=True, status=409,
                               stop_provider="409 cap")
    store, _ = _two_providers(tmp_path, world)
    _run_multi(world, store, tmp_path, rp)

    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert len(rp.rents) == 1
    stopped_at = rp.rents[0][0]
    assert all(t <= stopped_at for t in rp.searches)  # never searched again
    ds = _decisions(store)
    skips = [d for d in ds if d["kind"] == "skip" and "runpod" in d["reason"]
             and "409 cap" in d["reason"]]
    assert len(skips) == 1
    refused = [d for d in ds if d["kind"] == "rent" and "refused by RunPod" in d["reason"]]
    assert len(refused) == 1
    st = _state(store)
    assert st.stopped_providers == {"runpod": "409 cap"}
    assert {x.provider for x in st.machines.values()} == {"vast"}
    assert len(world.calls_named("create_instance")) >= 2


def test_lease_renewed_each_scheduled_tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                           ) -> None:
    """A provider with a lease (``traits.lease_s``) has it renewed to ``now + lease_s`` on
    every scheduled tick, once per live machine -- and never on a hand-off tick. Vast has no
    lease and is never renewed."""
    world = World()
    rp = FakeProvider(world, lease_s=900.0)
    store, _ = _two_providers(tmp_path, world)
    ticks: list[float] = []
    handoffs: list[float] = []
    real_tick, real_handoff = loop_mod.FleetLoop._tick, loop_mod.FleetLoop._handoff_tick

    def tick(self: loop_mod.FleetLoop, stop: Any) -> None:
        ticks.append(world.t)
        real_tick(self, stop)

    def handoff(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> None:
        handoffs.append(world.t)
        real_handoff(self, *a, **kw)

    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", tick)
    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", handoff)
    _run_multi(world, store, tmp_path, rp)

    assert store.read_manifest(LOOP_RUN).status is JobState.succeeded
    assert rp.renews and handoffs  # hand-off ticks did run
    assert {t for t, _, _ in rp.renews} <= set(ticks)
    assert not {t for t, _, _ in rp.renews} & (set(handoffs) - set(ticks))
    per_tick = Counter((t, iid) for t, iid, _ in rp.renews)
    assert max(per_tick.values()) == 1  # once per machine per tick
    for t, _iid, until in rp.renews:
        assert until == datetime.fromtimestamp(LOOP_T0 + t + 900.0, timezone.utc)
    for iid in {i for _, i, _ in rp.renews}:  # every scheduled tick of its working life
        seen = sorted(t for t, i, _ in rp.renews if i == iid)
        span = [t for t in ticks if seen[0] <= t <= seen[-1]]
        assert seen == span, (iid, seen, span)


def test_instance_ids_never_collide(tmp_path: Path) -> None:
    """Vast's int id ``5`` and RunPod's ``"runpod:5"`` are two machines: each is observed,
    worked and destroyed on its own provider, and neither is taken for the other (no
    destroy-on-sight, no adoption across providers)."""
    world = World()
    world.next_id = 4  # Vast's first rental is instance 5
    rp = FakeProvider(world)
    rp.next_n = 4  # RunPod's is "runpod:5"
    store, _ = _two_providers(tmp_path, world)
    _run_multi(world, store, tmp_path, rp)

    assert store.read_manifest(LOOP_RUN).status is JobState.succeeded
    st = _state(store)
    ids = {x.instance_id: x.provider for x in st.machines.values()}
    assert ids[5] == "vast" and ids["runpod:5"] == "runpod"
    assert all(x.cycles_verified > 0 for x in st.machines.values()
               if x.instance_id in (5, "runpod:5"))
    assert 5 in {kw["id"] for kw in world.calls_named("destroy_instance")} or not any(
        i["id"] == 5 for i in world.instances)
    assert "runpod:5" not in {kw["id"] for kw in world.calls_named("destroy_instance")}
    assert 5 not in rp.destroys
    assert not [d for d in _decisions(store) if "destroyed on sight" in d["reason"]]


def test_type_level_offers_rent_more_than_capacity_over_a_run(tmp_path: Path) -> None:
    """Review Focus 6: a provider listing one card with ``capacity=1``, whose machines die after
    one task each, is rented again and again over a 6-task run: each search mints fresh offer
    ids, so renting ``#1`` never blocks the card for the rest of the run."""
    world = World(offers=[])  # nothing on Vast
    rp = FakeProvider(world)
    rp.one_task = True
    store, _ = _two_providers(tmp_path, world, machines=1)
    _run_multi(world, store, tmp_path, rp, max_ticks=400)

    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert len(rp.rents) > 1
    offer_ids = [o.offer_id for _, o in rp.rents]
    assert len(set(offer_ids)) == len(offer_ids)  # never the same offer twice
    assert all(str(o).endswith("#1") for o in offer_ids)  # always the one card's one copy


def test_cancel_with_dead_loop_destroys_on_every_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``lab cancel`` on a run whose loop is dead destroys the run's machines on every provider
    of its spec -- and only the run's -- and records one combined verdict. One provider's
    listing failing makes that verdict ``unknown`` (R24, per run), while what the others list
    is still destroyed."""
    home = tmp_path / "runs"
    store = _fleet_run(home, alive=False, write_spec=False)
    spec = _backend_spec().model_copy(update={"providers": ["vast", "runpod"]})
    (store.job_dir(LOOP_RUN) / "fleet_spec.json").write_text(spec.model_dump_json())
    vast = _account()  # ours 9001, 9002; another project's 7001; a sibling run's 7002
    monkeypatch.setattr(fleet_backend, "_vast_fleet",
                        lambda **kw: VastFleet(vast, min_interval_s=0.0, sleep=lambda s: None))
    rp = FakeProvider(None)
    rp.pods = {"runpod:a": fleet_label(LOOP_RUN, 3, project=PROJECT),
               "runpod:b": fleet_label(LOOP_RUN, 4, project=PROJECT),
               "runpod:x": fleet_label(OTHER_RUN, 1, project=PROJECT)}
    built: list[dict[str, Any]] = []

    def runpod(**kw: Any) -> FakeProvider:
        built.append(kw)
        return rp

    # RunPod's client for a dead loop's round is bounded like Vast's (its own seam, given the
    # round's deadline and clock), never the loop's default factory
    monkeypatch.setattr(fleet_backend, "_runpod_fleet", runpod)
    clock = [1000.0]
    backend = FleetBackend(home=home, repo=home.parent, sleep=lambda s: None,
                           clock=lambda: clock[0])
    assert backend.cancel(LOOP_RUN) is JobState.cancelled

    m = store.read_manifest(LOOP_RUN)
    assert m.teardown_status == "succeeded", m.teardown_detail
    assert sorted(_destroyed(vast)) == [9001, 9002]
    assert sorted(rp.destroys) == ["runpod:a", "runpod:b"]
    assert sorted(rp.pods) == ["runpod:x"] and [i["id"] for i in vast.instances] == [7001, 7002]
    detail = m.teardown_detail or {}
    assert set(detail["outcomes"]) == {"9001", "9002", "runpod:a", "runpod:b"}
    assert detail["remaining"] == []
    assert len(built) == 1 and set(built[0]) == {"deadline", "clock"}
    assert built[0]["deadline"] == 1000.0 + fleet_backend._FINALIZE_BUDGET_S
    assert built[0]["clock"]() == 1000.0

    # one provider unreadable: the round is `unknown`, and the other's rentals still go
    fake = _account()
    broken = FakeProvider(None)
    broken.list_error = RuntimeError("runpod 502 Bad Gateway")
    verdict, detail = destroy_round(
        {"vast": VastFleet(fake, min_interval_s=0.0, sleep=lambda s: None), "runpod": broken},
        LOOP_RUN, PROJECT)
    assert verdict == "unknown" and detail["remaining"] is None
    assert sorted(_destroyed(fake)) == [9001, 9002]
    assert "runpod" in " ".join(detail["errors"])


def test_providers_are_built_by_name_and_vast_is_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """``build_providers`` knows Vast, RunPod and Salad (Salad's own build:
    ``test_fleet_salad``), and Vast is a provider like any other: its name, its traits (the
    run's own defaults), and its listed rentals as :class:`Instance`. A state with no stopped
    provider loads as it always did."""
    monkeypatch.setattr("lab.backends.skypilot._get_vast_client", lambda: _SDK())
    got = build_providers(["vast"], salad_priority="batch")
    assert list(got) == ["vast"] and isinstance(got["vast"], VastFleet)
    assert "runpod" in PROVIDER_NAMES and "salad" in PROVIDER_NAMES
    with pytest.raises(ValueError, match="aws"):
        build_providers(["aws"], salad_priority="batch")
    v = VastFleet()
    sp = _spec()
    assert v.name == "vast" and v.traits == ProviderTraits(
        billing_tail_s=float(sp.billing_tail_s), dead_prior=DEAD_PRIOR,
        boot_allowance_s=float(sp.boot_allowance_s), min_interval_s=2.0,
        self_stop="own_delete", lease_s=None)
    inst = instance_from_vast({"id": 9001, "label": "lab-x-m01", "machine_id": 77,
                               "dph_total": 0.31, "actual_status": "running"})
    assert (inst.provider, inst.instance_id, inst.label, inst.billed_dph, inst.host_id,
            inst.state, inst.bills) == ("vast", 9001, "lab-x-m01", 0.31, 77, "running", True)
    assert instance_from_vast({"id": "9002", "label": "l", "dph_total": "n/a"}).billed_dph is None
    assert FleetState(spec_digest="d").stopped_providers == {}
    assert FleetState.model_validate_json('{"spec_digest": "d"}').stopped_providers == {}
    with pytest.raises(TypeError):
        run_loop(LOOP_RUN, home=Path("."), repo=Path("."), store=None,  # type: ignore[arg-type]
                 clock=lambda: 0.0, sleep=lambda s: None)


class _SDK:
    """vastai-sdk's client as the loop tunes it: an HTTP client with ``retry``/``timeout``."""

    def __init__(self) -> None:
        self.client = SimpleNamespace(retry=3, timeout=120.0)


def test_default_vast_factory_is_one_attempt_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Task 3 review: ``build_providers``' Vast is the loop's own client -- one attempt per
    request (an SDK retry of a create that succeeded is answered "offer gone" by the rental its
    first attempt made) and every call bounded -- so no caller can get the SDK's retrying
    default by asking for "vast"."""
    sdk = _SDK()
    monkeypatch.setattr("lab.backends.skypilot._get_vast_client", lambda: sdk)
    got = build_providers(["vast"], salad_priority="batch")["vast"]
    assert isinstance(got, VastFleet)
    assert (sdk.client.retry, sdk.client.timeout) == (1, loop_mod.VAST_CALL_TIMEOUT_S)
    assert isinstance(got._client, fleet_backend.BoundedClient)
    assert got._client._bound_s == loop_mod.VAST_CALL_BOUND_S


def test_one_provider_listing_failing_in_ticks_and_teardown_is_unknown(tmp_path: Path) -> None:
    """R24 per run, end to end: RunPod's listing fails from mid-run through the teardown. No
    machine of either provider is ended on absence meanwhile (nothing reads as "no longer
    listed"), no destroy goes out before the stop, the teardown destroys every machine the
    state holds on its own provider -- and the verdict is ``unknown``: what cannot be listed
    cannot be confirmed gone."""
    world = World(task_s=100_000.0)  # nobody finishes: every machine is live at the outage
    rp = FakeProvider(world)
    store, _ = _two_providers(tmp_path, world)
    marker = store.job_dir(LOOP_RUN) / STOP_FILE
    real_sleep = world.sleep

    def sleep(s: float) -> None:
        real_sleep(s)
        if world.t >= 150.0 and rp.list_error is None:
            rp.list_error = RuntimeError("runpod 502 Bad Gateway")
        if world.t >= 600.0 and not marker.exists():
            marker.write_text("{}")

    world.sleep = sleep  # type: ignore[method-assign]
    _run_multi(world, store, tmp_path, rp, max_ticks=80)

    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.cancelled, m.end_reason
    assert m.teardown_status == "unknown", m.teardown_detail
    detail = m.teardown_detail or {}
    assert detail["remaining"] is None and "unreadable" in " ".join(detail["errors"])
    st = _state(store)
    assert {x.provider for x in st.machines.values()} == {"vast", "runpod"}
    for x in st.machines.values():
        assert "no longer listed" not in (x.end_reason or "")
        assert "never created" not in (x.end_reason or "")
    ds = _decisions(store)
    stop_at = min(_t_of(d["at"]) for d in ds if d["kind"] == "stop_all")
    assert all(_t_of(d["at"]) >= stop_at for d in ds if d["kind"] == "destroy")
    runpod_ids = {x.instance_id for x in st.machines.values() if x.provider == "runpod"}
    assert runpod_ids and runpod_ids <= set(rp.destroys)
    assert all(isinstance(kw["id"], int) for kw in world.calls_named("destroy_instance"))


def test_failed_renew_is_not_fatal(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A lease renewal that raises, or answers False, is logged (redacted) and tried again on
    the next scheduled tick; the run goes on to succeed."""
    world = World()
    rp = FakeProvider(world, lease_s=900.0)
    tries: list[float] = []

    def renew(instance_id: Id, until: datetime) -> bool:
        tries.append(world.t)
        if len(tries) % 2:
            raise RuntimeError("RunPod PATCH answered 500 (api_key=SECRETSECRET123)")
        return False

    rp.renew = renew  # type: ignore[method-assign]
    store, _ = _two_providers(tmp_path, world)
    _run_multi(world, store, tmp_path, rp)

    assert store.read_manifest(LOOP_RUN).status is JobState.succeeded
    assert len(tries) >= 2
    err = capsys.readouterr().err
    assert "lease on RunPod failed" in err and "was not confirmed" in err
    assert "SECRETSECRET123" not in err


def test_same_tick_stop_skips_that_providers_next_rent(tmp_path: Path) -> None:
    """Two rents on RunPod decided on one tick's offers: the first is answered with
    ``stop_provider``, so the second is never sent -- a ``skip`` names the offer and why."""
    world = World()
    rp = FakeProvider(world, stock=(("RTX 4090", 0.25, 2),))
    rp.rent_reply = RentResult(None, "402 Payment Required", refused=True, status=402,
                               stop_provider="RunPod 402: Insufficient balance")
    store, _ = _two_providers(tmp_path, world)
    _run_multi(world, store, tmp_path, rp, max_ticks=1)

    assert len(rp.rents) == 1
    skips = [d for d in _decisions(store) if d["kind"] == "skip"
             and d["reason"].startswith("not renting offer runpod:")]
    assert len(skips) == 1
    assert "RunPod is stopped for this run (RunPod 402: Insufficient balance)" in (
        skips[0]["reason"])
    assert str(rp.rents[0][1].offer_id) not in skips[0]["reason"]  # the other copy
    assert _state(store).stopped_providers == {"runpod": "RunPod 402: Insufficient balance"}


def test_spec_providers_reads_local_then_bucket_else_vast(tmp_path: Path) -> None:
    """The loop process learns which providers to build from the run's spec: the local copy,
    else the bucket's; a spec it cannot read anywhere names Vast alone (the loop then refuses
    to start on it, as it always did)."""
    world = World()
    store, spec = _two_providers(tmp_path, world)
    r2 = world.r2
    assert loop_mod._spec_providers(store.home, LOOP_RUN, r2) == (["vast", "runpod"], "batch")
    local = store.job_dir(LOOP_RUN) / SPEC_FILE
    local.write_text("{not json")
    fs = FleetStore(r2, LOOP_RUN)
    world.s3.blobs[fs.spec_key()] = spec.model_copy(update={
        "providers": ["runpod"], "salad_priority": "high"}).model_dump_json().encode()
    assert loop_mod._spec_providers(store.home, LOOP_RUN, r2) == (["runpod"], "high")
    local.unlink()
    assert loop_mod._spec_providers(store.home, LOOP_RUN, r2) == (["runpod"], "high")
    del world.s3.blobs[fs.spec_key()]
    assert loop_mod._spec_providers(store.home, LOOP_RUN, r2) == (["vast"], "batch")


def test_leases_are_renewed_after_the_state_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Task 3 review: on a scheduled tick the leases move only after the state is persisted,
    like the offer search -- no provider call sits between what the workers were told and the
    saved state."""
    world = World()
    rp = FakeProvider(world, lease_s=900.0)
    store, _ = _two_providers(tmp_path, world)
    events: list[str] = []
    real_tick, real_persist = loop_mod.FleetLoop._tick, loop_mod.FleetLoop._persist
    real_renew = rp.renew

    def tick(self: loop_mod.FleetLoop, stop: Any) -> None:
        events.append("tick")
        real_tick(self, stop)

    def persist(self: loop_mod.FleetLoop, now: datetime, *, mirror: bool = True) -> None:
        events.append("persist")
        real_persist(self, now, mirror=mirror)

    def renew(instance_id: Id, until: datetime) -> bool:
        events.append("renew")
        return real_renew(instance_id, until)

    monkeypatch.setattr(loop_mod.FleetLoop, "_tick", tick)
    monkeypatch.setattr(loop_mod.FleetLoop, "_persist", persist)
    rp.renew = renew  # type: ignore[method-assign]
    _run_multi(world, store, tmp_path, rp)

    assert store.read_manifest(LOOP_RUN).status is JobState.succeeded
    assert "renew" in events
    ticks = [i for i, e in enumerate(events) if e == "tick"] + [len(events)]
    for start, end in zip(ticks, ticks[1:]):
        seg = events[start:end]
        if "renew" in seg:
            assert "persist" in seg and seg.index("persist") < seg.index("renew"), seg


class _Counting(FakeProvider):
    """A provider whose listing takes ``list_s`` of ``now`` and counts its calls."""

    def __init__(self, now: list[float], list_s: float) -> None:
        super().__init__(None)
        self.now, self.list_s, self.lists = now, list_s, 0

    def instances_for_run(self, run_id: str, project: str) -> list[Instance]:
        self.lists += 1
        self.now[0] += self.list_s
        return super().instances_for_run(run_id, project)


def test_destroy_round_starts_no_listing_past_its_deadline() -> None:
    """Task 3 review: a round checks its deadline before every provider's first listing too --
    one provider whose listing used the round up leaves the next provider unread (``unknown``),
    and a round begun past its deadline reads nothing at all."""
    now = [0.0]
    a, b = _Counting(now, 70.0), _Counting(now, 1.0)
    a.pods = {"runpod:a": fleet_label(LOOP_RUN, 1, project=PROJECT)}
    verdict, detail = destroy_round({"runpod": a, "salad": b}, LOOP_RUN, PROJECT,
                                    clock=lambda: now[0], deadline=60.0)
    assert verdict == "unknown" and detail["listed"] is None
    assert (a.lists, b.lists) == (1, 0) and a.destroys == []
    assert any("deadline" in e for e in detail["errors"])

    now[0] = 100.0
    a.lists = 0
    verdict, detail = destroy_round({"runpod": a}, LOOP_RUN, PROJECT, clock=lambda: now[0],
                                    deadline=60.0)
    assert verdict == "unknown" and a.lists == 0


# ================================================================================================
# Per-provider bootstrap and the GPU check (Task 4).


def _url(key: str, length: int = 400) -> str:
    """A pre-signed R2 GET of ``fleet/<run>/<key>``, exactly ``length`` characters long."""
    head = (f"https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com/lab-artifacts/"
            f"fleet/{RUN}/{key}?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=")
    pad = length - len(head)
    return head + "9f" * (pad // 2) + "9" * (pad % 2)


#: sha256 of ``build_onstart`` for :func:`test_boot_sizes`' inputs, taken from the onstart as it
#: was before RunPod and Salad existed (a76c49c): Vast's machines boot from exactly that script.
VAST_ONSTART_SHA256 = "9f05b9d28986830dc5cbfa666baf5f4ac9e87dc19d991151f15160aea4e77678"


def test_boot_sizes() -> None:
    """Vast's payload is today's onstart byte for byte (the simulated world parses it by token
    position, and live Vast runs were measured on it). RunPod's script fits its create body
    (90,000 bytes). Salad's command elements fit Salad's 1,000 each with a 600-character
    pre-signed URL, which is an element of its own (one of 1,001 is refused); its full script
    lives in R2. A payload over its provider's limit, a Salad
    one with nothing to fetch, or a fetch URL for a provider that never fetches is refused."""
    assert boot.MAX_BOOT_BYTES == {"vast": 12000, "runpod": 90000, "salad": 1000}
    assert boot.MAX_BOOT_BYTES["vast"] == MAX_ONSTART_CHARS
    args = worker_args(machine_key="m01", assign_url=_url("machines/m01/assignment.json"),
                       status_url=_url("machines/m01/status.json"),
                       deadline_epoch=1797000000.0, deadman_s=600.0, run_id=RUN)
    worker = _url("worker.py")

    vast = boot.payload_for("vast", worker_url=worker, worker_args=args, fetch_url=None)
    assert vast == BootPayload(script=build_onstart(worker, args), fetch_url=None)
    assert hashlib.sha256(vast.script.encode()).hexdigest() == VAST_ONSTART_SHA256
    assert "--provider" not in vast.script  # the worker's default: Vast

    runpod = boot.payload_for("runpod", worker_url=worker, worker_args=args, fetch_url=None)
    assert runpod.fetch_url is None
    assert len(runpod.script.encode()) <= boot.MAX_BOOT_BYTES["runpod"]
    assert "--provider runpod" in runpod.script

    fetch = _url("machines/m01/boot.sh", 600)
    assert len(fetch) == 600
    salad = boot.payload_for("salad", worker_url=worker, worker_args=args, fetch_url=fetch)
    assert salad.fetch_url == fetch and "--provider salad" in salad.script
    cmd = boot.salad_command(fetch)
    assert cmd == ["bash", "-c", cmd[2], boot.SALAD_ARGV0, fetch] and fetch not in cmd[2]
    assert max(len(e.encode()) for e in cmd) <= boot.MAX_BOOT_BYTES["salad"]

    for p, shell in ((vast, "sh"), (runpod, "sh"), (runpod, "bash"), (salad, "bash")):
        assert subprocess.run([shell, "-n"], input=p.script.encode()).returncode == 0
    assert subprocess.run(["bash", "-n"], input=cmd[2].encode()).returncode == 0

    with pytest.raises(ValueError, match="90,000"):
        boot.payload_for("runpod", worker_url=worker,
                         worker_args=[*args, "--pad", "x" * 90_000], fetch_url=None)
    with pytest.raises(ValueError, match="1,000"):
        boot.payload_for("salad", worker_url=worker, worker_args=args,
                         fetch_url=_url("machines/m01/boot.sh", 1001))
    with pytest.raises(ValueError, match="fetch"):
        boot.payload_for("salad", worker_url=worker, worker_args=args, fetch_url=None)
    for name in ("vast", "runpod"):
        with pytest.raises(ValueError, match="fetch"):
            boot.payload_for(name, worker_url=worker, worker_args=args, fetch_url=fetch)
    with pytest.raises(ValueError, match="aws"):
        boot.payload_for("aws", worker_url=worker, worker_args=args, fetch_url=None)
    assert [boot.fetches(n) for n in PROVIDER_NAMES] == [False, False, True]


def _three(tmp_path: Path, world: World) -> tuple[JobStore, FakeProvider, FakeProvider]:
    """A fixed run over Vast, RunPod and Salad, one RTX 4090 rented on each first (RunPod's
    and Salad's copies at $0.25 undercut Vast's $0.30). Its Salad scope is pinned (R19) and a
    fleet watcher covers it, as Salad's offers need (Task 8)."""
    rp = FakeProvider(world, "runpod")
    sd = FakeProvider(world, "salad")
    sd.traits = SALAD
    store, _ = _setup(tmp_path, world, n_tasks=6, machines=3,
                      providers=["vast", "runpod", "salad"], salad_org=SALAD_ORG,
                      salad_project=SALAD_PROJECT)
    keep_watcher_alive(world)
    return store, rp, sd


def _run_three(world: World, store: JobStore, tmp_path: Path, rp: FakeProvider,
               sd: FakeProvider) -> None:
    run_loop(
        LOOP_RUN, home=store.home, repo=tmp_path / "repo",
        providers={"vast": VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
                   "runpod": rp, "salad": sd},
        store=FleetStore(world.r2, LOOP_RUN), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, max_ticks=300,
    )


def test_salad_gpu_mismatch_ends_machine_only_on_salad(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 7.5: every worker reports the GPU it runs on. A first status naming another card
    than the one rented ends a Salad machine -- the platform picks the card -- through the
    decision core's destroy (reason ``GPU mismatch``), before it is given any work. On Vast and
    RunPod the mismatch is logged, once per machine, and the machine works on."""
    world = World()
    world.smi = {"RTX 4090": "NVIDIA GeForce RTX 3090"}
    store, rp, sd = _three(tmp_path, world)
    _run_three(world, store, tmp_path, rp, sd)

    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.succeeded, m.end_reason
    st = _state(store)
    by_provider: dict[str, list[MachineRecord]] = {}
    for x in st.machines.values():
        by_provider.setdefault(x.provider, []).append(x)
    assert set(by_provider) == {"vast", "runpod", "salad"}
    reported = [x for x in by_provider["salad"] if x.gpu_reported is not None]
    assert reported
    for x in reported:
        assert x.gpu_reported == "NVIDIA GeForce RTX 3090"
        assert "GPU mismatch" in (x.end_reason or "") and x.cycles_verified == 0
    for name in ("vast", "runpod"):
        assert any(x.cycles_verified > 0 for x in by_provider[name])
        for x in by_provider[name]:
            assert "GPU mismatch" not in (x.end_reason or "")
    salad_keys = {x.key for x in by_provider["salad"]}
    ds = _decisions(store)
    mismatch_destroys = [d for d in ds if d["kind"] == "destroy" and "GPU mismatch" in d["reason"]]
    assert {d["target"] for d in mismatch_destroys} == {x.key for x in reported}
    assert not [d for d in ds if d["kind"] == "assign" and d["target"] in salad_keys]
    err = capsys.readouterr().err
    for name, title in (("vast", "Vast"), ("runpod", "RunPod")):
        for x in by_provider[name]:
            if x.gpu_reported is None:
                continue
            line = f"GPU mismatch: {x.key} was rented as RTX 4090 on {title}"
            assert err.count(line) == 1, (line, err)
            noted = [d for d in ds if d["kind"] == "skip" and d["target"] == x.key
                     and "GPU mismatch" in d["reason"]]
            assert len(noted) == 1 and "logged only" in noted[0]["reason"]


def test_matching_gpu_name_ends_nothing_and_salad_boots_from_r2(tmp_path: Path) -> None:
    """NVIDIA's spelling of the rented card is no mismatch on any provider -- Vast's included,
    whose canonical name is its own spelling, not nvidia-smi's. Salad's machines boot from a
    pre-signed GET of the full script, uploaded to ``fleet/<run>/machines/<m>/boot.sh`` before
    the create; Vast's and RunPod's carry it inline and upload nothing."""
    world = World()
    world.smi = {"RTX 4090": "NVIDIA GeForce RTX 4090"}
    store, rp, sd = _three(tmp_path, world)
    _run_three(world, store, tmp_path, rp, sd)

    assert store.read_manifest(LOOP_RUN).status is JobState.succeeded
    st = _state(store)
    assert all(x.gpu_reported in (None, "NVIDIA GeForce RTX 4090") for x in st.machines.values())
    assert any(x.provider == "salad" and x.cycles_verified > 0 for x in st.machines.values())
    assert not [d for d in _decisions(store) if "GPU mismatch" in d["reason"]]

    fs = FleetStore(world.r2, LOOP_RUN)
    assert sd.boots and rp.boots
    for label, b in sd.boots:
        key = label.rsplit("-", 1)[1]
        assert b.fetch_url is not None and b.fetch_url.startswith("https://")
        assert world.s3.fetch_url(b.fetch_url) == b.script.encode()
        assert fs.boot_key(key) == f"fleet/{LOOP_RUN}/machines/{key}/boot.sh"
        assert "--provider salad" in b.script
    for label, b in rp.boots:
        assert b.fetch_url is None and "--provider runpod" in b.script
        assert fs.boot_key(label.rsplit("-", 1)[1]) not in world.s3.blobs
    for kw in world.calls_named("create_instance"):  # Vast's onstart is as it always was
        assert "--provider" not in kw["onstart_cmd"]
        assert "nohup sh " in kw["onstart_cmd"]


def test_loop_refuses_a_run_whose_boot_is_over_a_providers_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The size check before anything is rented covers every provider the spec names, each
    against its own limit: Salad's command over its budget refuses the run -- nothing is
    searched or rented on any provider -- while Vast's onstart alone would have fitted."""
    monkeypatch.setitem(boot.MAX_BOOT_BYTES, "salad", 200)
    world = World()
    store, rp, sd = _three(tmp_path, world)
    _run_three(world, store, tmp_path, rp, sd)

    m = store.read_manifest(LOOP_RUN)
    assert m.status is JobState.failed
    assert "cannot be built" in (m.end_reason or "") and "200" in (m.end_reason or "")
    assert world.calls_named("create_instance") == [] and not rp.rents and not sd.rents
    assert not [k for k in world.s3.blobs if k.endswith("/boot.sh")]


def test_salad_boot_upload_failing_rents_nothing_there(tmp_path: Path) -> None:
    """Salad's machines fetch their script from R2, so it is uploaded before the create. An
    upload that fails sends no create (nothing can exist), names why in a ``skip`` decision --
    redacted -- and the run goes on elsewhere."""
    world = World()
    put = world.s3.put_object

    def put_object(Bucket: str, Key: str, Body: bytes) -> None:  # noqa: N803
        if Key.endswith("/boot.sh"):
            raise RuntimeError("503 for url: https://r2.fake.test/b?X-Amz-Signature=SECRETSIG")
        put(Bucket=Bucket, Key=Key, Body=Body)

    world.s3.put_object = put_object  # type: ignore[method-assign]
    store, rp, sd = _three(tmp_path, world)
    _run_three(world, store, tmp_path, rp, sd)

    assert store.read_manifest(LOOP_RUN).status is JobState.succeeded
    assert sd.searches and not sd.rents
    assert {x.provider for x in _state(store).machines.values()} == {"vast", "runpod"}
    skips = [d for d in _decisions(store) if d["kind"] == "skip"
             and "boot script could not be uploaded" in d["reason"]]
    assert skips and all("salad:" in d["reason"] for d in skips)
    assert not [d for d in _decisions(store) if "SECRETSIG" in json.dumps(d)]
