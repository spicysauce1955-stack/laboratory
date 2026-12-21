"""Interruptible (bid) Vast rentals (``--vast-interruptible``) and the offer quality fields.

The search's bid pool and price, the create's ``price``, the listing's "halted" reading, the
decision core's preemption (destroy without a strike, the task back to the queue, the attempt
not counted towards ``max_attempts``) and the spec/CLI plumbing. Nothing touches Vast.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from lab.fleet.decide import Assign, Destroy, apply_action, apply_observation, decide
from lab.fleet.model import DIGEST_DEFAULTS, FleetSpec, MachinePhase, TaskState
from lab.fleet.providers.base import BootPayload
from lab.fleet.vast import (
    BID_MARGIN,
    MAX_BID_FRACTION,
    VastFleet,
    instance_from_vast,
    interruptible_offer,
    offer_from_vast,
)
from fakes.fake_vast import FakeVast
from test_fleet_decide import T0, _obs, _offer, _ready_fleet, _rent, _spec, _status


def _row(i: int, **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": i, "machine_id": 1000 + i, "gpu_name": "RTX 4090", "num_gpus": 1,
        "dph_total": 0.40, "reliability": 0.99, "cpu_cores_effective": 16.0,
        "compute_cap": 890, "cuda_max_good": 12.9, "disk_space": 200.0,
        "inet_down_cost": 0.005, "inet_up_cost": 0.005, "geolocation": "US", "dlperf": 50.0,
        "inet_down": 812.5, "inet_up": 640.0, "disk_bw": 2300.0,
    }
    d.update(kw)
    return d


def _bid(i: int, min_bid: float, storage_h: float = 0.01, **kw: Any) -> dict[str, Any]:
    """A row of an interruptible search: ``dph_total`` is the minimum bid plus storage."""
    return _row(i, dph_total=min_bid + storage_h, dph_base=min_bid, min_bid=min_bid, **kw)


def _fleet(fake: Any, *, interruptible: bool = False, unverified: bool = False) -> VastFleet:
    return VastFleet(fake, min_interval_s=0.0, sleep=lambda s: None, interruptible=interruptible,
                     unverified=unverified)


# -- offer quality fields ------------------------------------------------------------------------


def test_offer_carries_download_upload_and_disk_speed() -> None:
    o = offer_from_vast(_row(1))
    assert o is not None
    assert (o.inet_down_mbps, o.inet_up_mbps, o.disk_bw_mbps, o.dlperf) == (
        812.5, 640.0, 2300.0, 50.0)
    bare = offer_from_vast({k: v for k, v in _row(2).items()
                            if k not in ("inet_down", "inet_up", "disk_bw")})
    assert bare is not None and bare.inet_down_mbps is None and bare.disk_bw_mbps is None
    assert bare.bid_dph is None and bare.tier is None  # on-demand


# -- the bid price -------------------------------------------------------------------------------


def test_bid_is_min_bid_with_margin_plus_storage() -> None:
    o = interruptible_offer(_bid(1, min_bid=0.20, storage_h=0.01), ondemand_ref=0.40)
    assert o is not None and o.tier == "interruptible"
    assert o.bid_dph == pytest.approx(0.20 * BID_MARGIN)
    assert o.dph_total == pytest.approx(0.20 * BID_MARGIN + 0.01)  # what Vast bills
    assert o.ondemand_dph == 0.40


def test_bid_never_taken_without_a_saving_over_on_demand() -> None:
    # 0.33 x 1.10 + 0.01 = 0.373 > 0.85 x 0.40: not worth a preemption risk
    assert interruptible_offer(_bid(1, min_bid=0.33), ondemand_ref=0.40) is None
    # no on-demand price to hold it to: never rented
    assert interruptible_offer(_bid(1, min_bid=0.10), ondemand_ref=None) is None
    # unreadable min_bid
    assert interruptible_offer(_row(1, min_bid=None), ondemand_ref=0.40) is None
    assert interruptible_offer(_row(1, min_bid=0.0), ondemand_ref=0.40) is None
    ok = interruptible_offer(_bid(1, min_bid=0.10), ondemand_ref=0.40)
    assert ok is not None and ok.dph_total <= MAX_BID_FRACTION * 0.40
    assert ok.bid_dph is not None and ok.bid_dph < 0.40  # never above on-demand


# -- the search ----------------------------------------------------------------------------------


def test_on_demand_search_sends_no_bid_query() -> None:
    fake = FakeVast(offers=[_row(1)], bid_offers=[_bid(1, 0.1)])
    got = _fleet(fake).search(gpu_names=["RTX 4090"], disk_gb=30)
    assert [c[1].get("type") for c in fake.calls] == [None]
    assert [o.bid_dph for o in got] == [None]


def test_interruptible_search_takes_the_bid_where_it_saves() -> None:
    fake = FakeVast(
        offers=[_row(1, dph_total=0.40), _row(2, dph_total=0.30), _row(3, dph_total=0.50)],
        bid_offers=[
            _bid(1, 0.15),  # machine 1001: 0.175 vs 0.40 on-demand -> interruptible
            _bid(2, 0.28),  # machine 1002: 0.318 vs 0.30 -> stays on-demand
            _bid(4, 0.20),  # machine 1004: bid-only, held to the model's cheapest (0.30)
            _bid(5, 0.20, gpu_name="RTX 3090"),  # a model not asked for
            _bid(6, 0.05, num_gpus=2),  # not single-GPU
        ],
    )
    vf = _fleet(fake, interruptible=True)
    got = vf.search(gpu_names=["RTX 4090"], disk_gb=30)
    assert [c[1].get("type") for c in fake.calls] == [None, "bid"]
    assert fake.calls[0][1]["query"] == fake.calls[1][1]["query"]  # same filters
    # machine 1001's on-demand offer stays, after its bid, as the fallback when the bid is
    # refused (review M-2)
    assert [o.bid_dph is not None for o in got if o.machine_id == 1001] == [True, False]
    by_machine = {o.machine_id: o for o in reversed(got)}  # the first (cheapest) of each
    assert set(by_machine) == {1001, 1002, 1003, 1004}
    assert by_machine[1001].bid_dph == pytest.approx(0.165)
    assert by_machine[1002].bid_dph is None
    assert by_machine[1003].bid_dph is None
    assert by_machine[1004].bid_dph == pytest.approx(0.22)
    assert by_machine[1004].ondemand_dph == 0.30
    assert [o.dph_total for o in got] == sorted(o.dph_total for o in got)
    assert any("interruptible" in line for line in vf.last_search)


def test_interruptible_search_failure_keeps_on_demand_offers() -> None:
    class _BidDown(FakeVast):
        def search_offers(self, **kw: Any) -> list[Any]:
            if kw.get("type") == "bid":
                self.calls.append(("search_offers", kw))
                raise RuntimeError("bid search down")
            return super().search_offers(**kw)

    fake = _BidDown(offers=[_row(1)])
    vf = _fleet(fake, interruptible=True)
    got = vf.search(gpu_names=["RTX 4090"], disk_gb=30)
    assert [o.offer_id for o in got] == [1] and got[0].bid_dph is None
    assert any("interruptible search failed" in line for line in vf.last_search)


def test_rent_sends_the_bid_only_for_an_interruptible_offer() -> None:
    fake = FakeVast()
    vf = _fleet(fake, interruptible=True)
    boot = BootPayload(script="x", fetch_url=None)
    od = offer_from_vast(_row(1))
    ir = interruptible_offer(_bid(2, 0.10), ondemand_ref=0.40)
    assert od is not None and ir is not None
    vf.rent(od, label="l", image="img", disk_gb=30, boot=boot)
    vf.rent(ir, label="l", image="img", disk_gb=30, boot=boot)
    assert "price" not in fake.calls[0][1]
    assert fake.calls[1][1]["price"] == pytest.approx(0.11)
    assert fake.calls[1][1]["cancel_unavail"] is True  # never a stopped instance at create


# -- the listing ---------------------------------------------------------------------------------


@pytest.mark.parametrize("row, halted", [
    ({"actual_status": "running", "cur_state": "running"}, False),
    ({"actual_status": "loading", "cur_state": "running"}, False),
    ({"actual_status": None, "cur_state": None}, False),
    # a crashed container on a contract still running is no preemption: the normal path
    # (strike, dead-host memo, the attempt counted) takes it (review M-1)
    ({"actual_status": "exited", "cur_state": "running"}, False),
    ({"actual_status": "exited", "cur_state": None}, False),
    ({"actual_status": "stopped", "cur_state": "stopped"}, True),
    ({"actual_status": "loading", "cur_state": "stopped"}, True),
])
def test_listing_reads_a_stopped_instance_as_halted(row: dict[str, Any], halted: bool) -> None:
    inst = instance_from_vast({"id": 5, "label": "x", **row})
    assert (inst.halted is not None) is halted
    if halted:
        assert inst.halted is not None and "actual_status" in inst.halted


def test_halted_reason_says_whether_we_or_vast_stopped_it() -> None:
    """``intended_status`` is what the renter asked for: ``running`` with ``cur_state`` stopped
    is Vast stopping it (outbid), ``stopped`` is a stop someone sent. Both are logged."""
    outbid = instance_from_vast({"id": 5, "label": "x", "actual_status": "running",
                                 "cur_state": "stopped", "intended_status": "running"})
    asked = instance_from_vast({"id": 6, "label": "x", "actual_status": "running",
                                "cur_state": "stopped", "intended_status": "stopped"})
    assert outbid.halted is not None and "intended_status=running" in outbid.halted
    assert asked.halted is not None and "intended_status=stopped" in asked.halted


# -- preemption in the decision core --------------------------------------------------------------


def _interruptible_machine(sp: FleetSpec) -> tuple[Any, str, Any]:
    """One interruptible machine, ready and running t0 attempt 1."""
    from lab.fleet.decide import initial_state

    o = interruptible_offer(_bid(1, 0.10), ondemand_ref=0.40)
    assert o is not None
    st, key = _rent(sp, initial_state(sp), o, T0, instance_id=5000)
    assert st.machines[key].interruptible
    t1 = T0 + timedelta(seconds=120)
    st = apply_observation(st, _obs(alive={5000}, statuses={key: _status(key, "idle", t1)}),
                           sp, t1)
    st = apply_action(sp, st, Assign(key, "t0", 1, reason="test"), t1)
    t2 = t1 + timedelta(seconds=60)
    st = apply_observation(st, _obs(alive={5000}, statuses={
        key: _status(key, "running", t2, "t0", 1, seq=2)}), sp, t2)
    return st, key, t2


def test_halted_interruptible_machine_is_preempted_and_destroyed_without_a_strike() -> None:
    sp = _spec(n_tasks=1, machines=1, max_attempts=1)
    st, key, t2 = _interruptible_machine(sp)
    t3 = t2 + timedelta(seconds=30)
    obs = _obs(alive={5000}, statuses={key: _status(key, "running", t2, "t0", 1, seq=2)})
    obs = type(obs)(**{**obs.__dict__, "halted": {key: "actual_status=exited"}})
    st = apply_observation(st, obs, sp, t3)
    m = st.machines[key]
    assert m.preempted_at == t3 and m.phase is MachinePhase.releasing
    assert m.end_reason is not None and "preempted" in m.end_reason
    a = st.tasks["t0"].attempts[0]
    assert a.outcome == "preempted" and a.ended_at == t3
    # not a failed attempt: with max_attempts=1 the task is pending again, not failed
    assert st.tasks["t0"].state is TaskState.pending
    destroys = [x for x in decide(sp, st, [], t3) if isinstance(x, Destroy)]
    assert [d.machine_key for d in destroys] == [key]
    assert destroys[0].strike is False and "preempted" in destroys[0].reason
    # money: still billed at its price until it is seen gone (storage keeps billing)
    assert st.spent_usd(t3, billing_tail_s=sp.billing_tail_s) > 0


def test_halted_on_demand_machine_is_not_preempted() -> None:
    """An on-demand machine's halted reading changes nothing: its worker's silence decides,
    as it always did."""
    sp = _spec(n_tasks=1, machines=1)
    st, (key,), t1 = _ready_fleet(sp, 1)
    assert not st.machines[key].interruptible
    t2 = t1 + timedelta(seconds=30)
    obs = _obs(alive={5000}, statuses={key: _status(key, "idle", t2)})
    plain = apply_observation(st, obs, sp, t2)
    halted = apply_observation(
        st, type(obs)(**{**obs.__dict__, "halted": {key: "actual_status=exited"}}), sp, t2)
    assert halted == plain


def test_a_new_rental_is_not_preempted_inside_its_grace() -> None:
    from lab.fleet.decide import initial_state

    sp = _spec(n_tasks=1, machines=1)
    o = interruptible_offer(_bid(1, 0.10), ondemand_ref=0.40)
    assert o is not None
    st, key = _rent(sp, initial_state(sp), o, T0, instance_id=5000)
    t = T0 + timedelta(seconds=20)
    obs = _obs(alive={5000}, statuses={})
    st = apply_observation(
        st, type(obs)(**{**obs.__dict__, "halted": {key: "actual_status=exited"}}), sp, t)
    assert st.machines[key].preempted_at is None


def test_preempted_task_reassigned_to_another_machine() -> None:
    sp = _spec(n_tasks=1, machines=2)
    st, key, t2 = _interruptible_machine(sp)
    st, other = _rent(sp, st, _offer(9, 0.5), t2, instance_id=5009)
    t3 = t2 + timedelta(seconds=60)
    obs = _obs(alive={5000, 5009}, statuses={
        key: _status(key, "running", t2, "t0", 1, seq=2), other: _status(other, "idle", t3)})
    st = apply_observation(st, type(obs)(**{**obs.__dict__,
                                            "halted": {key: "cur_state=stopped"}}), sp, t3)
    assigns = [a for a in decide(sp, st, [], t3) if isinstance(a, Assign)]
    assert [(a.machine_key, a.task_id, a.attempt) for a in assigns] == [(other, "t0", 2)]
    # attempt 2 of at most 4: the preempted one is not counted, and the reason says so
    assert assigns[0].reason.endswith("attempt 2 of at most 4 (1 preempted, not counted)")


# -- spec and shells ------------------------------------------------------------------------------


def test_spec_field_defaults_off_and_is_left_out_of_the_digest() -> None:
    sp = _spec()
    assert sp.vast_interruptible is False
    assert DIGEST_DEFAULTS["vast_interruptible"] is False
    on = _spec(vast_interruptible=True)
    assert on.digest() != sp.digest()


def test_build_providers_hands_the_flag_to_the_loops_vast_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lab.fleet import loop
    from lab.fleet.providers import build_providers

    seen: list[tuple[bool, bool]] = []

    def fake(*, interruptible: bool = False, unverified: bool = False) -> VastFleet:
        seen.append((interruptible, unverified))
        return _fleet(FakeVast(), interruptible=interruptible, unverified=unverified)

    monkeypatch.setattr(loop, "loop_vast_fleet", fake)
    off = build_providers(["vast"], salad_priority="batch")
    on = build_providers(["vast"], salad_priority="batch", vast_interruptible=True)
    unv = build_providers(["vast"], salad_priority="batch", vast_unverified=True)
    assert seen == [(False, False), (True, False), (False, True)]
    assert getattr(off["vast"], "interruptible") is False
    assert getattr(on["vast"], "interruptible") is True
    assert getattr(unv["vast"], "unverified") is True


def test_rent_log_line_names_host_speeds_and_the_bid() -> None:
    from lab.fleet.loop import _offer_quality

    od = offer_from_vast(_row(1))
    ir = interruptible_offer(_bid(2, 0.10), ondemand_ref=0.40)
    assert od is not None and ir is not None
    line = _offer_quality(od)
    assert "inet_down=812" in line and "disk_bw=2300" in line and "bid" not in line
    assert "interruptible bid=$0.1100/h" in _offer_quality(ir)



# -- unverified hosts (--vast-unverified) ----------------------------------------------------------


def test_query_keeps_vasts_verified_default_unless_unverified_is_asked() -> None:
    from lab.fleet.vast import offer_query_parts

    base = offer_query_parts(gpu_names=["RTX 4090"], disk_gb=30)
    assert not any(p.startswith("verified") for p in base)  # the SDK adds verified=true
    assert "verified=any" in offer_query_parts(gpu_names=["RTX 4090"], disk_gb=30,
                                               verified=False)


def test_unverified_fleet_searches_both_pools_with_verified_any() -> None:
    fake = FakeVast(offers=[_row(1)], bid_offers=[_bid(1, 0.10)])
    _fleet(fake, unverified=True, interruptible=True).search(gpu_names=["RTX 4090"], disk_gb=30)
    queries = [kw["query"] for name, kw in fake.calls if name == "search_offers"]
    assert len(queries) == 2 and all("verified=any" in q for q in queries)
    fake = FakeVast(offers=[_row(1)])
    _fleet(fake).search(gpu_names=["RTX 4090"], disk_gb=30)
    assert all("verified=any" not in kw["query"]
               for name, kw in fake.calls if name == "search_offers")


@pytest.mark.parametrize("field, verified", [
    # what Vast's offer rows carry (read live 2026-12-21): a ``verification`` string
    ({"verification": "verified"}, True),
    ({"verification": "unverified"}, False),
    ({"verification": "deverified"}, False),
    ({"verified": True}, True),
    ({"verified": False}, False),
    ({}, None),
    ({"verification": 3}, None),
])
def test_offer_carries_whether_its_host_is_verified(
    field: dict[str, Any], verified: bool | None,
) -> None:
    o = offer_from_vast({**_row(1), **field})
    assert o is not None and o.verified is verified


def test_spec_unverified_defaults_off_and_is_left_out_of_the_digest() -> None:
    sp = _spec()
    assert sp.vast_unverified is False
    assert DIGEST_DEFAULTS["vast_unverified"] is False
    assert _spec(vast_unverified=True).digest() != sp.digest()



def test_a_refused_bid_leaves_the_machines_on_demand_offer_eligible() -> None:
    """Review M-2: a bid offer with its own id (Vast lists the bid ask apart from the on-demand
    one on about a third of machines) refused at create: the machine's on-demand offer is
    still there to rent. (Where the two share an id, the refusal holds out both.)"""
    from lab.fleet.decide import Rent, decide, initial_state

    fake = FakeVast(offers=[_row(1, dph_total=0.40)], bid_offers=[_bid(11, 0.15, machine_id=1001)])
    got = _fleet(fake, interruptible=True).search(gpu_names=["RTX 4090"], disk_gb=30)
    assert [(o.offer_id, o.bid_dph is not None) for o in got] == [(11, True), (1, False)]
    spec = _spec(machines=1)
    st = initial_state(spec).model_copy(update={"refused_offer_ids": [11]})
    rents = [a for a in decide(spec, st, got, T0) if isinstance(a, Rent)]
    assert [r.offer.offer_id for r in rents] == [1]
