"""The RunPod provider (multi-provider Task 5), against :class:`FakeRunPod`: REST v2 shapes from the
OpenAPI spec and the live L1 spike (research/19-multi-provider-fleet/runpod-l1-spike.md).

Search turns the catalog into by-type offers (capacity copies by stock bucket, a price of 0 never
an offer, fresh ids each search); a create carries the run's label, the lease and an
idempotency key, and is retried once with the same key when its reply is lost; RunPod's own
answers decide refusal, a cool-down or stopping the provider; destroys, renewals and the
whole-or-raise listing follow the Vast adapter's rules. No call here reaches the network: the
session is always the fake, and ``tests/conftest.py`` refuses a real one.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from test_fleet_loop import RUN as LOOP_RUN
from test_fleet_loop import World, _assert_foreign_untouched, _setup

import lab.backends.fleet as fleet_backend
import lab.fleet.providers.runpod as runpod_mod
from lab.backends.fleet import BoundedClient
from lab.fleet.coord import FleetStore
from lab.fleet.loop import run_loop
from lab.fleet.providers import build_providers
from lab.fleet.providers.base import BootPayload, ListingError, Offer
from lab.fleet.providers.runpod import (
    CAPACITY,
    OUT_OF_STOCK_DETAIL,
    RUNPOD_API,
    RunPodProvider,
    instance_from_runpod,
)
from lab.fleet.vast import VastFleet, fleet_label
from lab.models import JobState
from lab.store import JobStore
from fakes.fake_runpod import (
    OUT_OF_STOCK,
    CreateThenRaise,
    FakeResponse,
    FakeRunPod,
    gpu_row,
)

KEY = "rpa_TESTKEY0123456789ABCDEFGHIJKLMNOPQRSTUVWX"
RUN = "20261220-130000-abc123"
OTHER = "20261220-090000-ffffff"
PROJ = "laboratory"
T0 = datetime(2026, 12, 20, 13, 0, tzinfo=timezone.utc)
R4090 = "NVIDIA GeForce RTX 4090"
BOOT = BootPayload(script="#!/bin/bash\nset -eu\nexec sh /tmp/w.sh --run-id x\n", fetch_url=None)


class Clock:
    """A monotonic clock that only moves when slept on (the adapter's politeness spacing)."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def _rp(fake: FakeRunPod, clock: Clock | None = None) -> RunPodProvider:
    c = clock if clock is not None else Clock()
    return RunPodProvider(fake, key=KEY, clock=c, sleep=c.sleep,
                          wall=lambda: T0 + timedelta(seconds=c.t))


def _search(rp: RunPodProvider, gpu_names: list[str] | None = None,
            min_cuda: float | None = None) -> list[Offer]:
    return rp.search(gpu_names=gpu_names, disk_gb=50, min_cuda=min_cuda, dead=None,
                     price_bands=1, max_s=None)


def _offer(offers: list[Offer], cloud: str, gid: str = R4090, k: int = 1) -> Offer:
    return next(o for o in offers if o.tier == cloud and o.provider_ref == gid
                and str(o.offer_id).endswith(f"#{k}"))


def _label(i: int = 1) -> str:
    return fleet_label(RUN, i, project=PROJ)


def _rent(rp: RunPodProvider, offer: Offer, i: int = 1) -> Any:
    return rp.rent(offer, label=_label(i), image="img:1", disk_gb=60, boot=BOOT)


# ------------------------------------------------------------------------------------- search


def test_search_skips_zero_price_none_stock_and_amd() -> None:
    """A price of 0 is "not sold in that cloud" (RTX 3070 Secure), NONE is no stock, AMD and
    the catalog's ``unknown`` row are not CUDA cards, and a cloud whose flag says the type is
    not sold there, or a row with no price for it, is no offer either."""
    fake = FakeRunPod()
    fake.catalog["SECURE"] += [
        gpu_row("NVIDIA GeForce RTX 4080", community=0.27, secure=0.5, availability="LOW",
                in_secure=False),
        {**gpu_row("NVIDIA GeForce RTX 3090", community=0.22, secure=0.5, availability="HIGH"),
         "price": {"community": 0.22}},
    ]
    offers = _search(_rp(fake))
    kinds = {(o.tier, o.provider_ref) for o in offers}
    assert kinds == {
        ("COMMUNITY", "NVIDIA GeForce RTX 3070"),  # Community LOW at $0.13
        ("COMMUNITY", R4090),
        ("SECURE", R4090),
        ("SECURE", "NVIDIA GeForce RTX 5090"),
        ("SECURE", "NVIDIA L4"),
    }
    assert ("SECURE", "NVIDIA GeForce RTX 3070") not in kinds  # Secure price 0
    assert ("COMMUNITY", "NVIDIA GeForce RTX 5090") not in kinds  # NONE
    assert not any("AMD" in str(ref) or ref == "unknown" for _, ref in kinds)
    assert all(o.dph_total > 0 for o in offers)
    assert [o.dph_total for o in offers] == sorted(o.dph_total for o in offers)  # cheapest first


def test_search_expands_capacity() -> None:
    """Each (type, cloud) in stock is ``CAPACITY[stock]`` offers: Community RTX 4090 LOW is one,
    Secure HIGH is four, ``runpod:<CLOUD>:<gpu id>@<stamp>#<k>``, priced at that cloud's list
    price, named as Vast names the card, with no host. A later search mints fresh ids."""
    assert CAPACITY == {"LOW": 1, "MEDIUM": 2, "HIGH": 4}
    clock = Clock()
    rp = _rp(FakeRunPod(), clock)
    offers = _search(rp)
    stamp = int(T0.timestamp())
    community = [o for o in offers if o.tier == "COMMUNITY" and o.provider_ref == R4090]
    secure = [o for o in offers if o.tier == "SECURE" and o.provider_ref == R4090]
    assert [o.offer_id for o in community] == [f"runpod:COMMUNITY:{R4090}@{stamp}#1"]
    assert sorted(str(o.offer_id) for o in secure) == [
        f"runpod:SECURE:{R4090}@{stamp}#{k}" for k in (1, 2, 3, 4)]
    for o in secure:
        assert (o.dph_total, o.gpu_name, o.machine_id, o.num_gpus, o.provider, o.capacity) == (
            0.89, "RTX 4090", None, 1, "runpod", 4)
    assert community[0].dph_total == 0.34
    assert len([o for o in offers if o.provider_ref == "NVIDIA L4"]) == 2  # MEDIUM
    again = _search(rp)  # the same second: still fresh ids
    assert not {o.offer_id for o in offers} & {o.offer_id for o in again}
    clock.t += 300.0
    later = _search(rp)
    assert all(f"@{stamp + 300}#" in str(o.offer_id) or f"@{stamp + 301}#" in str(o.offer_id)
               for o in later)


def test_search_line_names_each_cards_price_and_stock() -> None:
    """Live run ``20261221-172815-265d20``'s RunPod line said only "COMMUNITY: 48 GPU types, 1
    in stock and wanted -> 1 offers": whether its card lost to cheaper offers on price could
    only be inferred. Each cloud's line names every card it offers, its stock and its price."""
    rp = _rp(FakeRunPod())
    _search(rp, ["RTX 4090"])
    community = next(ln for ln in rp.last_search if ln.startswith("COMMUNITY:"))
    secure = next(ln for ln in rp.last_search if ln.startswith("SECURE:"))
    assert community.endswith("-> 1 offers (RTX 4090 LOW at $0.34/h)"), community
    assert secure.endswith("-> 4 offers (RTX 4090 HIGH at $0.89/h)"), secure


def test_search_honours_the_runs_cards_and_min_cuda() -> None:
    """``gpu_names`` (the run's accelerators, in Vast's spelling) keep only those cards; a
    minimum CUDA version goes to both catalog reads and into the create's ``gpu``, so the pod
    lands only on a host that can start the image."""
    fake = FakeRunPod()
    fake.catalog["SECURE"].append(gpu_row("NVIDIA GeForce RTX 4080 SUPER", community=0.28,
                                          secure=0.5, availability="LOW"))
    rp = _rp(fake)
    assert {o.gpu_name for o in _search(rp, ["RTX 4090"])} == {"RTX 4090"}
    assert {o.gpu_name for o in _search(rp, ["RTX_4090"])} == {"RTX 4090"}
    assert {o.gpu_name for o in _search(rp, ["RTX 4080S", "L4"])} == {"RTX 4080S", "L4"}
    assert all("minCudaVersion" not in c["params"] for c in fake.calls_to("catalog"))

    fake.calls.clear()
    offers = _search(rp, ["RTX 4090"], min_cuda=12.8)
    cats = fake.calls_to("catalog")
    assert sorted(c["params"]["cloud"] for c in cats) == ["COMMUNITY", "SECURE"]
    for c in cats:
        assert c["params"] == {"include": "AVAILABILITY", "product": "POD",
                               "cloud": c["params"]["cloud"], "minCudaVersion": "12.8"}
        assert c["headers"]["Authorization"] == f"Bearer {KEY}"
    r = _rent(rp, _offer(offers, "SECURE"))
    assert r.instance_id is not None
    assert fake.calls_to("create")[-1]["json"]["gpu"] == {
        "id": R4090, "count": 1, "minCudaVersion": "12.8"}


def test_search_keeps_one_cloud_when_the_other_fails_and_raises_when_both_do() -> None:
    """Offers are advisory: a cloud whose read fails leaves out only its own offers (and says
    so); the search fails only when both do."""
    fake = FakeRunPod()
    fake.script["catalog"] = [None, 503]
    rp = _rp(fake)
    offers = _search(rp)
    assert offers and {o.tier for o in offers} == {"SECURE"}
    assert any("503" in line for line in rp.last_search)
    fake.script["catalog"] = [TimeoutError("read timed out"), 500]
    with pytest.raises(RuntimeError, match="catalog"):
        _search(rp)


def test_calls_are_spaced_by_the_politeness_interval() -> None:
    """At least ``min_interval_s`` (0.35 s: RunPod allows 180 calls a minute) between two
    calls, on the adapter's own clock."""
    fake = FakeRunPod()
    clock = Clock()
    fake.clock = clock
    rp = _rp(fake, clock)
    assert rp.traits.min_interval_s == 0.35
    _search(rp)
    rp.instances_for_run(RUN, PROJ)
    _search(rp)
    gaps = [b - a for a, b in zip(fake.call_times, fake.call_times[1:])]
    assert len(gaps) == 4 and min(gaps) >= 0.35 - 1e-9


# --------------------------------------------------------------------------------------- rent


def test_rent_body() -> None:
    """The create: the run's label as the pod's name, the offer's cloud and card, one GPU, the
    spec's image and disk, the boot script run by bash as the container's main process (its
    ENTRYPOINT overridden, no CMD), no SSH, no env and no mounts (a stopped pod keeps nothing
    that bills), ``restarts {NEVER, terminateOnExit}``, a ``stopAt`` lease 900 s ahead, and an
    ``Idempotency-Key`` of ``<label>-<token>`` with a fresh token per ``rent()``."""
    fake = FakeRunPod()
    clock = Clock()
    rp = _rp(fake, clock)
    offers = _search(rp)
    r = _rent(rp, _offer(offers, "SECURE"))
    assert r.instance_id == "runpod:pod00000000001" and r.error is None and not r.refused
    (call,) = fake.calls_to("create")
    body = call["json"]
    assert call["path"] == "/v2/pods" and call["method"] == "POST"
    assert RUNPOD_API + "/pods" == "https://api.runpod.io/v2/pods"
    assert body["name"] == _label(1) and body["image"] == "img:1" and body["cloud"] == "SECURE"
    assert body["gpu"] == {"id": R4090, "count": 1}
    assert body["restarts"] == {"policy": "NEVER", "terminateOnExit": True}
    assert body["entrypoint"] == ["bash", "-c", BOOT.script]
    assert "cmd" not in body and "args" not in body
    assert body["disk"] == 60 and body["startSsh"] is False
    assert "mounts" not in body and "env" not in body
    assert body["stopAt"].endswith("Z")
    stop_at = datetime.fromisoformat(body["stopAt"].replace("Z", "+00:00"))
    sent_at = T0 + timedelta(seconds=fake.call_times[-1] if fake.call_times else clock.t)
    assert abs((stop_at - sent_at).total_seconds() - 900.0) <= 1.0
    head = call["headers"]
    assert head["Authorization"] == f"Bearer {KEY}"
    key1 = head["Idempotency-Key"]
    assert key1.startswith(_label(1) + "-") and len(key1) > len(_label(1)) + 1
    assert len(key1) <= 128
    r2 = _rent(rp, _offer(offers, "SECURE", k=2))
    key2 = fake.calls_to("create")[-1]["headers"]["Idempotency-Key"]
    assert r2.instance_id == "runpod:pod00000000002"
    assert key2.startswith(_label(1) + "-") and key2 != key1  # a fresh token per rent()


def test_rent_retries_once_with_same_key_after_timeout() -> None:
    """The first create times out after RunPod made the pod: the one retry sends the same key
    and body and gets the same pod -- exactly one exists. A second timeout leaves the outcome
    unknown (``refused=False``, no id): the slice stays committed until the label sweep."""
    fake = FakeRunPod()
    rp = _rp(fake)
    offers = _search(rp)
    fake.script["create"] = [CreateThenRaise(TimeoutError("Read timed out. (read timeout=30)"))]
    r = _rent(rp, _offer(offers, "SECURE"))
    first, retry = fake.calls_to("create")
    assert r.instance_id == "runpod:pod00000000001" and r.error is None
    assert first["headers"]["Idempotency-Key"] == retry["headers"]["Idempotency-Key"]
    assert first["json"] == retry["json"]
    assert list(fake.pods) == ["pod00000000001"]

    fake.script["create"] = [CreateThenRaise(TimeoutError("read timed out")),
                             TimeoutError("read timed out again")]
    r = _rent(rp, _offer(offers, "SECURE", k=2), i=2)
    assert r.instance_id is None and r.refused is False and r.stop_provider is None
    assert r.error and "timed out" in r.error
    assert len(fake.calls_to("create")) == 4
    assert len(fake.pods) == 2  # made by the first attempt: adopted by its label later

    fake.script["create"] = [ConnectionError("connection reset by peer")]  # before RunPod acted
    r = _rent(rp, _offer(offers, "SECURE", k=3), i=3)
    assert r.instance_id == "runpod:pod00000000003"
    assert len(fake.calls_to("create")) == 6


def test_out_of_stock_cools_down() -> None:
    """RunPod's out-of-stock 400 refuses nothing for good and stops nothing: that (type, cloud)
    is left out of the next two searches (a rent of it meanwhile is refused without a call),
    each repeat doubles that, and no cool-down outlasts 1800 s."""
    fake = FakeRunPod()
    clock = Clock()
    rp = _rp(fake, clock)
    fake.out_of_stock.add((R4090, "COMMUNITY"))

    def listed(offers: list[Offer]) -> bool:
        return any(o.tier == "COMMUNITY" and o.provider_ref == R4090 for o in offers)

    offers = _search(rp)
    r = _rent(rp, _offer(offers, "COMMUNITY"))
    assert OUT_OF_STOCK_DETAIL == OUT_OF_STOCK
    assert (r.instance_id, r.refused, r.refuse_offer, r.stop_provider, r.status) == (
        None, True, False, None, 400)
    assert not r.rate_limited
    posts = len(fake.calls_to("create"))
    r = _rent(rp, _offer(offers, "COMMUNITY"))  # cooling: refused here, nothing sent
    assert r.refused and r.instance_id is None and r.stop_provider is None
    assert len(fake.calls_to("create")) == posts
    first, second = _search(rp), _search(rp)
    assert not listed(first) and not listed(second)
    assert listed(first) is False and any(o.tier == "SECURE" for o in first)  # only that pair
    third = _search(rp)
    assert listed(third)

    _rent(rp, _offer(third, "COMMUNITY"))  # a repeat: four searches now
    assert [listed(_search(rp)) for _ in range(5)] == [False, False, False, False, True]

    for _ in range(2):  # repeats 3 and 4 (8, then 16 searches)
        offers = _search(rp)
        while not listed(offers):
            offers = _search(rp)
        _rent(rp, _offer(offers, "COMMUNITY"))
    started = clock.t
    assert not listed(_search(rp))
    clock.t = started + 1790.0
    assert not listed(_search(rp))
    clock.t = started + 1801.0  # 16 searches not yet done, but the cap has passed
    assert listed(_search(rp))

    fake.out_of_stock.clear()  # in stock again: a create succeeds and the strikes reset
    offers = _search(rp)
    assert _rent(rp, _offer(offers, "COMMUNITY")).instance_id is not None
    fake.out_of_stock.add((R4090, "COMMUNITY"))
    _rent(rp, _offer(offers, "COMMUNITY", k=1))
    assert [listed(_search(rp)) for _ in range(3)] == [False, False, True]


def test_other_400_and_422_stop_provider() -> None:
    """Any other 400, and any 422, is a request bug: nothing created, and RunPod is stopped for
    the run with RunPod's own words. One request each."""
    fake = FakeRunPod()
    rp = _rp(fake)
    offers = _search(rp)
    fake.script["create"] = [400]
    fake.details[400] = "gpu.count must not exceed maxCount"
    r = _rent(rp, _offer(offers, "SECURE"))
    assert (r.instance_id, r.refused, r.refuse_offer, r.status) == (None, True, False, 400)
    assert r.stop_provider == "RunPod 400: gpu.count must not exceed maxCount"
    assert len(fake.calls_to("create")) == 1

    bogus = Offer(offer_id="runpod:SECURE:NVIDIA GeForce RTX 9999@1#1", machine_id=None,
                  gpu_name="RTX 9999", num_gpus=1, dph_total=0.5, reliability=1.0,
                  cpu_cores=None, compute_cap=None, cuda_max_good=None, disk_gb=None,
                  inet_down_cost_per_gb=None, geolocation=None, dlperf=None,
                  provider="runpod", tier="SECURE", provider_ref="NVIDIA GeForce RTX 9999")
    r = _rent(rp, bogus)
    assert (r.instance_id, r.refused, r.status) == (None, True, 422)
    assert r.stop_provider == "RunPod 422: Unknown GPU type: NVIDIA GeForce RTX 9999"
    assert len(fake.calls_to("create")) == 2


def test_402_and_409_stop_provider() -> None:
    """No balance (402) or the account's GPU cap (409): RunPod is stopped for the run."""
    fake = FakeRunPod()
    rp = _rp(fake)
    offers = _search(rp)
    fake.details[402] = "Insufficient balance"
    fake.details[409] = "Usage tier limit reached: 8 concurrent GPUs"
    for status in (402, 409):
        fake.script["create"] = [status]
        r = _rent(rp, _offer(offers, "SECURE"))
        assert (r.instance_id, r.refused, r.status) == (None, True, status)
        assert r.stop_provider == f"RunPod {status}: {fake.details[status]}"
    assert len(fake.calls_to("create")) == 2


def test_429_is_rate_limited() -> None:
    """A rate limit created nothing and says nothing of the offer or the provider."""
    fake = FakeRunPod()
    rp = _rp(fake)
    offers = _search(rp)
    fake.script["create"] = [429]
    r = _rent(rp, _offer(offers, "SECURE"))
    assert r.rate_limited and r.refused and not r.refuse_offer and r.stop_provider is None
    assert any(o.tier == "SECURE" and o.provider_ref == R4090 for o in _search(rp))


def test_403_cools_one_pool_and_a_second_pool_stops_runpod() -> None:
    """Task 5 review: a 403 on create is read per pool first -- RunPod's create table says
    "your account cannot access the requested pool, skip this candidate" -- so that (type,
    cloud) cools down and RunPod is kept, and the same pool answering 403 again changes
    nothing more. But RunPod answers a key-scope denial with 403 too (L1: a key without the
    scope got 403 on every write), and a key that can read but not create would otherwise cool
    every pool in turn and never stop: the 403 that makes it two distinct pools stops RunPod,
    with RunPod's words (redacted) and the likely cause."""
    fake = FakeRunPod()
    clock = Clock()
    rp = _rp(fake, clock)
    fake.details[403] = f"Access to the requested resource was denied. ({KEY})"
    offers = _search(rp)

    def secure_4090(found: list[Offer]) -> bool:
        return any(o.tier == "SECURE" and o.provider_ref == R4090 for o in found)

    fake.script["create"] = [403]
    r = _rent(rp, _offer(offers, "SECURE"))
    assert (r.refused, r.status, r.stop_provider, r.refuse_offer) == (True, 403, None, False)
    assert r.error and "403" in r.error and "cannot use" in r.error and KEY not in r.error
    assert not secure_4090(_search(rp))
    held = _rent(rp, _offer(offers, "SECURE"))  # cooling: refused here, nothing sent, says why
    assert held.refused and held.stop_provider is None and held.error
    assert "403" in held.error and "out of stock" not in held.error
    assert len(fake.calls_to("create")) == 1

    clock.t += 1801.0  # the cool-down is over: the same pool answers 403 again
    again = _search(rp)
    assert secure_4090(again)
    fake.script["create"] = [403]
    r = _rent(rp, _offer(again, "SECURE"))
    assert (r.refused, r.status, r.stop_provider) == (True, 403, None)  # one pool, still

    fake.script["create"] = [403]  # a second, distinct pool: the key, most likely
    r = _rent(rp, _offer(again, "COMMUNITY"))
    assert (r.instance_id, r.refused, r.status, r.refuse_offer) == (None, True, 403, False)
    assert r.stop_provider == (
        "RunPod 403 on create for 2 pools: Access to the requested resource was denied. "
        "(…REDACTED…) — the API key may lack pods:write")
    assert KEY not in (r.error or "") and KEY not in r.stop_provider


def test_out_of_stock_refusals_say_so() -> None:
    """The refusal and the cool-down name their cause: out of stock is not a 403."""
    fake = FakeRunPod()
    rp = _rp(fake)
    fake.out_of_stock.add((R4090, "SECURE"))
    offers = _search(rp)
    r = _rent(rp, _offer(offers, "SECURE"))
    assert r.error and "out of stock" in r.error and r.stop_provider is None
    held = _rent(rp, _offer(offers, "SECURE"))
    assert held.error and "out of stock" in held.error and "403" not in held.error
    fake.out_of_stock.add((R4090, "COMMUNITY"))
    r = _rent(rp, _offer(offers, "COMMUNITY"))  # out of stock on a second pool: no stop
    assert r.refused and r.stop_provider is None


def test_5xx_and_timeout_are_unknown() -> None:
    """A 5xx or a lost reply on the create and on its one same-key retry: the outcome is
    unknown (``refused=False``, no id) -- a pod may exist and bill. Once the first reply is
    lost, only a 2xx on the retry settles it: the retry's 4xx may answer a request racing the
    first, so it is unknown too. A 5xx then a 201 is the pod."""
    fake = FakeRunPod()
    rp = _rp(fake)
    offers = _search(rp)
    for script in ([503, 502], [TimeoutError("timed out"), 500],
                   [TimeoutError("timed out"), TimeoutError("timed out")],
                   [TimeoutError("timed out"), 400]):
        fake.calls.clear()
        fake.script["create"] = list(script)
        r = _rent(rp, _offer(offers, "SECURE"))
        assert (r.instance_id, r.refused, r.stop_provider, r.refuse_offer) == (
            None, False, None, False), script
        a, b = fake.calls_to("create")
        assert a["headers"]["Idempotency-Key"] == b["headers"]["Idempotency-Key"]
    fake.script["create"] = [500]
    assert _rent(rp, _offer(offers, "SECURE")).instance_id == "runpod:pod00000000001"
    fake.script["create"] = [FakeResponse(201, {"name": "no id"})]
    r = _rent(rp, _offer(offers, "SECURE", k=2))
    assert r.instance_id is None and r.refused is False  # created, but unnamed: unknown


def test_rent_refuses_an_offer_that_is_not_runpods() -> None:
    fake = FakeRunPod()
    rp = _rp(fake)
    o = _offer(_search(rp), "SECURE")
    for bad in (replace(o, provider="vast"), replace(o, tier="SPOT"),
                replace(o, provider_ref=None)):
        r = _rent(rp, bad)
        assert r.refused and r.instance_id is None
    assert fake.calls_to("create") == []


# --------------------------------------------------------------------------- destroy / renew


def test_destroy_204_and_404_confirmed_else_failed_or_unknown() -> None:
    fake = FakeRunPod()
    rp = _rp(fake)
    fake.add_pod("abc123", _label(1))
    assert rp.destroy("runpod:abc123") == "confirmed"  # 204
    assert fake.calls_to("delete")[-1]["path"] == "/v2/pods/abc123"
    assert rp.destroy("runpod:abc123") == "confirmed"  # 404: already gone
    fake.add_pod("def456", _label(2))
    for item, want in ((403, "failed"), (409, "failed"), (401, "failed"),
                       (500, "unknown"), (503, "unknown"), (429, "unknown"),
                       (TimeoutError("read timed out"), "unknown"),
                       (FakeResponse(200, None), "confirmed")):
        fake.script["delete"] = [item]
        assert rp.destroy("runpod:def456") == want, item
    n = len(fake.calls)
    for bad in (5, True, "abc123", "vast:abc", "runpod:", "runpod:a/b", "runpod:../x",
                "runpod:a?b", None):
        assert rp.destroy(bad) == "unknown"  # type: ignore[arg-type]
    assert len(fake.calls) == n  # nothing sent for an id that is not a RunPod pod's


def test_renew_patches_stop_at() -> None:
    """The lease: ``PATCH /v2/pods/<id>`` with only ``stopAt`` (RFC 3339, UTC). A pod that is
    gone has no lease to renew (False); any other answer, or none, raises -- the loop logs it
    and tries again next tick."""
    fake = FakeRunPod()
    rp = _rp(fake)
    fake.add_pod("abc123", _label(1))
    until = datetime(2026, 12, 20, 13, 15, tzinfo=timezone.utc)
    assert rp.renew("runpod:abc123", until) is True
    (call,) = fake.calls_to("patch")
    assert call["path"] == "/v2/pods/abc123" and call["json"] == {"stopAt": "2026-12-20T13:15:00Z"}
    assert fake.pods["abc123"]["stopAt"] == "2026-12-20T13:15:00Z"
    later = datetime(2026, 12, 20, 15, 15, tzinfo=timezone(timedelta(hours=2)))
    assert rp.renew("runpod:abc123", later) is True
    assert fake.calls_to("patch")[-1]["json"] == {"stopAt": "2026-12-20T13:15:00Z"}
    for item in (500, TimeoutError("read timed out")):
        fake.script["patch"] = [item]
        with pytest.raises(RuntimeError):
            rp.renew("runpod:abc123", until)
    assert rp.renew("runpod:gone99", until) is False  # 404
    n = len(fake.calls)
    assert rp.renew(7, until) is False and rp.renew("vast:1", until) is False
    assert len(fake.calls) == n


# ------------------------------------------------------------------------------------ listing


def test_list_paginates_and_filters_label_and_raises_on_partial() -> None:
    """R24: the account's pods are read page by page (``pagination.nextCursor``) and matched on
    the whole name; a listing that cannot be read whole raises -- a failed page, a repeated
    cursor, a next page with no cursor, a page that is not a page, or a pod of ours with no
    readable id -- never a shorter list."""
    fake = FakeRunPod(page_size=2)
    rp = _rp(fake)
    ours = [_label(i) for i in (1, 2, 3)]
    sibling = fleet_label(OTHER, 1, project=PROJ)
    foreign = "lab-break-hashes-20261216-161551-f8f88d-m01"
    for i, name in enumerate([*ours, sibling, foreign, ours[0] + "x", "my-notebook",
                              "x" + ours[1]]):
        fake.add_pod(f"pod{i:03d}", name)
    got = rp.instances_for_run(RUN, PROJ)
    assert sorted(i.label for i in got) == ours
    assert all(isinstance(i.instance_id, str) and str(i.instance_id).startswith("runpod:pod")
               and i.provider == "runpod" for i in got)
    assert len(fake.calls_to("list")) == 4  # 8 pods, 2 a page
    assert all(c["params"]["limit"] == 1000 for c in fake.calls_to("list"))
    assert sorted(i.label for i in rp.fleet_instances()) == sorted([*ours, sibling, foreign])

    page = {"pods": [], "pagination": {"nextCursor": "c1", "hasNextPage": True}}
    for script in ([None, 500], [None, TimeoutError("read timed out")],
                   [None, FakeResponse(200, {"pods": "nope", "pagination": {}})],
                   [FakeResponse(200, page), FakeResponse(200, page)],
                   [FakeResponse(200, {"pods": [], "pagination": {"nextCursor": None,
                                                                  "hasNextPage": True}})],
                   [FakeResponse(200, {"pods": []})],
                   [FakeResponse(200, ["not", "a", "page"])]):
        fake.script["list"] = list(script)
        with pytest.raises(ListingError):
            rp.instances_for_run(RUN, PROJ)
        fake.script["list"] = []

    fake.pods["pod005"]["id"] = None  # not ours ("...-m01x"): never named, so no matter
    assert len(rp.instances_for_run(RUN, PROJ)) == 3
    fake.pods["pod001"]["id"] = None  # ours: it cannot be named, so the listing is unreadable
    with pytest.raises(ListingError):
        rp.instances_for_run(RUN, PROJ)


def test_stopped_pod_bills_false() -> None:
    """An EXITED pod (a lease that ran out) is listed with ``bills=False`` -- it was made with
    no mounts, so it keeps nothing that bills; every other state bills. Its billed price is the
    pod's ``cost``; there is no host to name; and nothing from its command or env is kept."""
    fake = FakeRunPod()
    rp = _rp(fake)
    fake.add_pod("ex1", _label(1), status="EXITED", cost=0.34)
    fake.add_pod("ru1", _label(2), status="RUNNING", cost=0.89)
    fake.add_pod("er1", _label(3), status="ERROR", cost=0.89)
    by = {i.instance_id: i for i in rp.instances_for_run(RUN, PROJ)}
    assert by["runpod:ex1"].bills is False and by["runpod:ex1"].state == "EXITED"
    assert by["runpod:ru1"].bills is True and by["runpod:er1"].bills is True
    ru = by["runpod:ru1"]
    assert (ru.billed_dph, ru.host_id, ru.state, ru.provider) == (0.89, None, "RUNNING", "runpod")
    for inst in by.values():
        assert not {"args", "env", "entrypoint", "cmd", "ssh"} & set(inst.raw)
        assert inst.raw["id"] == str(inst.instance_id).removeprefix("runpod:")
    assert instance_from_runpod({"id": "x1", "name": "n", "cost": "n/a"}).billed_dph is None
    assert instance_from_runpod({"id": "x1", "name": "n", "cost": 0}).billed_dph is None
    assert instance_from_runpod({"id": "x1", "name": "n"}).billed_dph is None
    for bad in ({"name": "n"}, {"id": 5, "name": "n"}, {"id": "a/b", "name": "n"},
                {"id": "x1"}, {"id": "x1", "name": 3}):
        with pytest.raises(ValueError):
            instance_from_runpod(bad)


# ----------------------------------------------------------------------------- keys and seams


def test_key_never_in_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force errors whose texts carry the key: no ``last_search`` line, raised text or result
    text holds it -- the key goes only into the ``Authorization`` header."""
    fake = FakeRunPod()
    rp = _rp(fake)
    fake.details[500] = f"upstream echoed {KEY}"
    fake.script["catalog"] = [RuntimeError(f"connect failed (Authorization: Bearer {KEY})"), 500]
    with pytest.raises(Exception) as ei:
        _search(rp)
    assert KEY not in str(ei.value) and KEY not in repr(ei.value)
    assert rp.last_search and KEY not in " ".join(rp.last_search)

    offers = _search(rp)
    fake.details[400] = f"bad key {KEY}"
    fake.script["create"] = [400]
    r = _rent(rp, _offer(offers, "SECURE"))
    assert r.error and KEY not in r.error and KEY not in (r.stop_provider or "")
    fake.script["create"] = [TimeoutError(f"timed out {KEY}"), ConnectionError(f"reset {KEY}")]
    r = _rent(rp, _offer(offers, "SECURE"))
    assert r.error and KEY not in r.error

    fake.script["list"] = [RuntimeError(f"boom {KEY}")]
    with pytest.raises(ListingError) as li:
        rp.instances_for_run(RUN, PROJ)
    assert KEY not in str(li.value)
    fake.add_pod("abc123", _label(1))
    fake.script["patch"] = [500]
    with pytest.raises(RuntimeError) as pi:
        rp.renew("runpod:abc123", T0)
    assert KEY not in str(pi.value)
    assert KEY not in repr(rp) and KEY not in str(vars(rp).get("last_search"))


def test_key_from_env_or_file_and_never_in_the_missing_key_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for v in ("RUNPOD_API_KEY", "RUNPOD_API_KEY_FILE"):
        monkeypatch.delenv(v, raising=False)
    fake = FakeRunPod()
    with pytest.raises(RuntimeError, match="RUNPOD_API_KEY"):
        RunPodProvider(fake)
    (tmp_path / "k").write_text(KEY + "\n")
    monkeypatch.setenv("RUNPOD_API_KEY_FILE", str(tmp_path / "k"))
    _search(RunPodProvider(fake, sleep=lambda s: None))
    assert fake.calls[-1]["headers"]["Authorization"] == f"Bearer {KEY}"
    monkeypatch.setenv("RUNPOD_API_KEY_FILE", str(tmp_path / "missing"))
    with pytest.raises(RuntimeError) as ei:
        RunPodProvider(fake)
    assert KEY not in str(ei.value)
    monkeypatch.setenv("RUNPOD_API_KEY", "rpa_FROMENV")
    _search(RunPodProvider(fake, sleep=lambda s: None))
    assert fake.calls[-1]["headers"]["Authorization"] == "Bearer rpa_FROMENV"


def test_conftest_refuses_a_real_runpod_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """R10: outside ``live_cloud`` no test can build a real RunPod HTTP session -- directly, or
    through the provider factory."""
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    with pytest.raises(AssertionError, match="RunPod"):
        RunPodProvider()
    with pytest.raises(AssertionError, match="RunPod"):
        build_providers(["runpod"], salad_priority="batch")
    with pytest.raises(AssertionError, match="RunPod"):
        runpod_mod._new_session()


def test_build_providers_makes_a_bounded_runpod(monkeypatch: pytest.MonkeyPatch) -> None:
    """``build_providers`` knows RunPod: the loop's client, every call bounded."""
    fake = FakeRunPod()
    monkeypatch.setattr(runpod_mod, "_new_session", lambda: fake)
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    rp = build_providers(["runpod"], salad_priority="batch")["runpod"]
    assert isinstance(rp, RunPodProvider) and rp.name == "runpod"
    assert isinstance(rp._session, BoundedClient)
    assert rp.traits.lease_s == 900.0 and rp.traits.self_stop == "own_delete"
    assert (rp.traits.billing_tail_s, rp.traits.dead_prior, rp.traits.boot_allowance_s) == (
        300.0, 0.15, 900.0)
    rp.instances_for_run(RUN, PROJ)
    assert fake.calls_to("list")


def test_read_path_runpod_is_bounded_by_the_rounds_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task 3 review: a dead loop's destroy round gets RunPod bounded as it gets Vast -- every
    call under the round's deadline; past it nothing is sent, a listing raises (unreadable,
    never empty) and a destroy reads ``unknown``."""
    fake = FakeRunPod()
    monkeypatch.setattr(runpod_mod, "_new_session", lambda: fake)
    monkeypatch.setenv("RUNPOD_API_KEY", KEY)
    fake.add_pod("abc123", _label(1))
    now = [100.0]
    rp = fleet_backend._runpod_fleet(deadline=160.0, clock=lambda: now[0])
    assert isinstance(rp._session, BoundedClient) and rp._session._deadline == 160.0
    assert rp._session._bound_s == fleet_backend._RUNPOD_CALL_BOUND_S
    assert [i.instance_id for i in rp.instances_for_run(RUN, PROJ)] == ["runpod:abc123"]
    assert fake.calls[-1]["timeout"] == fleet_backend._RUNPOD_CALL_TIMEOUT_S
    now[0] = 161.0
    n = len(fake.calls)
    with pytest.raises(ListingError, match="deadline"):
        rp.instances_for_run(RUN, PROJ)
    assert rp.destroy("runpod:abc123") == "unknown"
    assert len(fake.calls) == n and fake.listed() == ["abc123"]


def test_billed_usd_sums_the_pods_billing_records() -> None:
    """For the evaluation report: what RunPod billed these pods since a time, from
    ``/v2/billing/pods``; ``None`` when it cannot be read."""
    fake = FakeRunPod()
    rp = _rp(fake)
    fake.billing = [
        {"podId": "a1", "totalAmount": 0.12, "startTime": "2026-12-20T13:00:00Z"},
        {"podId": "a1", "totalAmount": 0.30, "startTime": "2026-12-20T14:00:00Z"},
        {"podId": "b2", "totalAmount": 0.05, "startTime": "2026-12-20T13:00:00Z"},
        {"podId": "zz", "totalAmount": 9.99, "startTime": "2026-12-20T13:00:00Z"},
    ]
    got = rp.billed_usd(["runpod:a1", "runpod:b2"], T0)
    assert got == pytest.approx(0.47)
    (call,) = fake.calls_to("billing")
    assert call["params"]["startTime"] == "2026-12-20T13:00:00Z"
    assert rp.billed_usd([], T0) == 0.0
    fake.script["billing"] = [500]
    assert rp.billed_usd(["runpod:a1"], T0) is None
    fake.script["billing"] = [FakeResponse(200, {"records": [{"podId": "a1"}]})]
    assert rp.billed_usd(["runpod:a1"], T0) is None  # an amount it cannot read


# ------------------------------------------------------------------------- the loop, end to end


def test_two_provider_loop_run_over_the_runpod_adapter(tmp_path: Path) -> None:
    """The loop over the real adapter and the fake account: a Vast + RunPod run rents the
    cheaper RunPod card through a create carrying its label, renews its lease each scheduled
    tick, and ends ``succeeded`` with every pod gone and nothing of anyone else's touched."""
    world = World()
    catalog = {"COMMUNITY": [gpu_row(R4090, community=0.20, secure=0.89, availability="LOW")],
               "SECURE": []}
    fake = FakeRunPod(catalog=catalog, world=world, clock=world.clock)
    rp = RunPodProvider(fake, key=KEY, clock=world.clock, sleep=lambda s: None,
                        wall=lambda: datetime.fromtimestamp(world.true_wall(), timezone.utc))
    store, spec = _setup(tmp_path, world, n_tasks=6, machines=2, providers=["vast", "runpod"])
    run_loop(
        LOOP_RUN, home=store.home, repo=tmp_path / "repo",
        providers={"vast": VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
                   "runpod": rp},
        store=FleetStore(world.r2, LOOP_RUN), clock=world.clock, sleep=world.sleep,
        wall=world.loop_wall, max_ticks=200,
    )
    m = JobStore(store.home).read_manifest(LOOP_RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    creates = fake.calls_to("create")
    assert creates and all(c["json"]["name"].startswith(
        fleet_label(LOOP_RUN, 1, project=spec.project)[:-3]) for c in creates)
    assert all(c["json"]["gpu"].get("minCudaVersion") == "12.8" for c in creates)
    assert fake.calls_to("patch")  # the lease, renewed
    assert fake.listed() == []
    _assert_foreign_untouched(world)
