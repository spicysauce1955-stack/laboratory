"""The SaladCloud provider (multi-provider Task 8), against :class:`FakeSalad`: shapes from
the public OpenAPI and docs (``research/19-multi-provider-fleet/salad.md``); nothing here has
been read off a live account -- the Salad spike (G1) is deferred, so ``RESTART_POLICY`` and the
billing tail are provisional.

Search turns GPU classes into by-class offers at the run's priority (capacity copies, bounded by
the availability estimate and the replica quota; fresh ids each search; availability cached per
class); a create makes one container group per machine, named by the run's label, sent once;
Salad's own answers decide refusal, unknown or stopping the provider; a destroy stops then
deletes; the listing is whole or raises. ``watcher_covers`` is the gate the loop applies before
it ranks Salad offers. No call here reaches the network: the session is always the fake, and
``tests/conftest.py`` refuses a real one.

Part B puts Salad behind a covering watcher and pins it to the run (R19): the loop ranks Salad
offers only while a fresh fleet-watcher heartbeat covers the run's bucket and its pinned Salad
org and project (one R2 read per scheduled tick), refuses to start a run whose Salad scope is
unpinned or disagrees with ``SALAD_ORG``/``SALAD_PROJECT``, and the backend's destroy round builds
Salad bounded by its deadline on the same pinned scope. Those run in ``test_fleet_loop``'s
simulated world, with :class:`FakeSalad` behind a real :class:`SaladProvider`.
"""

from __future__ import annotations

import hashlib
import json
import shlex
import shutil
import signal
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from test_fleet_loop import PROJECT as LOOP_PROJECT
from test_fleet_loop import RUN as LOOP_RUN
from test_fleet_loop import T0 as LOOP_T0
from test_fleet_loop import World, _decisions, _offer, _setup, _state
from test_fleet_multi import FakeProvider

import lab.backends.fleet as fleet_backend
import lab.fleet.loop as loop_mod
import lab.fleet.providers.salad as salad_mod
from lab.backends.fleet import SPEC_FILE, BoundedClient, FleetBackend
from lab.fleet import boot
from lab.fleet.coord import FleetStore
from lab.fleet.loop import NEVER_STARTED_PREFIX, run_loop
from lab.fleet.model import DIGEST_DEFAULTS, FleetMode, FleetSpec, FleetTask
from lab.fleet.providers import build_providers
from lab.fleet.providers.base import BootPayload, ListingError, Offer, RentResult
from lab.fleet.providers.salad import (
    ALLOCATE_STALL_S,
    AVAILABILITY_TTL_S,
    CLASS_HOLD_S,
    ESTIMATE_SHARE,
    GROUP_CPU,
    GROUP_MEMORY_MB,
    MAX_OFFERS_PER_CLASS,
    RESTART_POLICY,
    SALAD_API,
    SALAD_TRAITS,
    WATCHER_FRESH_S,
    SaladProvider,
    filter_hazard,
    scope_refusal,
    watcher_covers,
)
from lab.fleet.vast import VastFleet, fleet_label
from lab.models import JobState
from lab.placement import DeadHostMemo
from lab.store import JobStore
from fakes.fake_salad import (
    ORG,
    PROJECT,
    U3090,
    U4080S,
    U4090,
    U4090_LAPTOP,
    U5090,
    UAMD,
    UMULTI,
    USD,
    CreateThenRaise,
    FakeResponse,
    FakeSalad,
    gpu_class,
    heartbeat,
    install_watcher,
    keep_watcher_alive,
)

KEY = "salad-TESTKEY-0123456789abcdefghijklmnopqrstuvwxyz"
RUN = "20261220-130000-abc123"
OTHER = "20261220-090000-ffffff"
PROJ = "laboratory"
T0 = datetime(2026, 12, 20, 13, 0, tzinfo=timezone.utc)
SIG = "5f" * 32
#: A pre-signed R2 GET as the loop mints one: the query is the credential.
URL = ("https://acct.r2.cloudflarestorage.com/bkt/fleet/" + RUN + "/machines/m01/boot.sh"
       "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIAEXAMPLEKEY%2F20261220%2Fauto"
       "%2Fs3%2Faws4_request&X-Amz-Date=20261220T130000Z&X-Amz-Expires=86400"
       "&X-Amz-SignedHeaders=host&X-Amz-Signature=" + SIG)
BOOT = BootPayload(script="#!/bin/bash\nset -eu\nexec sh /tmp/w.sh --run-id x\n", fetch_url=URL)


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


def _sp(fake: FakeSalad, clock: Clock | None = None, *, priority: str = "batch") -> SaladProvider:
    c = clock if clock is not None else Clock()
    return SaladProvider(fake, priority=priority, key=KEY, org=ORG, project=PROJECT, clock=c,
                         sleep=c.sleep, wall=lambda: T0 + timedelta(seconds=c.t))


def _search(sp: SaladProvider, gpu_names: list[str] | None = None, *, disk_gb: int = 50,
            max_s: float | None = None) -> list[Offer]:
    return sp.search(gpu_names=gpu_names, disk_gb=disk_gb, min_cuda=None, dead=None,
                     price_bands=1, max_s=max_s)


def _of(offers: list[Offer], uuid: str = U4090, k: int = 1) -> Offer:
    return next(o for o in offers if o.provider_ref == uuid and str(o.offer_id).endswith(f"#{k}"))


def _label(i: int = 1, run: str = RUN) -> str:
    return fleet_label(run, i, project=PROJ)


def _rent(sp: SaladProvider, offer: Offer, i: int = 1, *, boot_: BootPayload = BOOT,
          disk_gb: int = 60) -> RentResult:
    return sp.rent(offer, label=_label(i), image="img:1", disk_gb=disk_gb, boot=boot_)


# ------------------------------------------------------------------------------------- search


def test_search_classes_prices_and_availability() -> None:
    """AMD, ``Stable Diffusion Compatible`` and multi-model classes are never offers (and are
    never asked about); a laptop class keeps its own canonical name; each kept class is
    ``min(available at the run's priority, replica quota left, 4)`` single offers
    ``salad:<class uuid>:<priority>@<stamp>#<k>`` at the class's price for that priority,
    cheapest first; availability is read once per class per 300 s (one class per call, sized
    as the group will be), the class list and the quota on every search. The copies of a class
    are ``min(ceil(available x ESTIMATE_SHARE), replica quota left, MAX_OFFERS_PER_CLASS)``:
    half of what the estimate shows, rounded up (an estimate, not a reservation)."""
    assert AVAILABILITY_TTL_S == 300 and (GROUP_CPU, GROUP_MEMORY_MB) == (2, 4096)
    assert ESTIMATE_SHARE == 0.5
    fake = FakeSalad(available={U4090: {"batch": 3, "high": 9}, U4090_LAPTOP: {"batch": 1},
                                U4080S: {"batch": 7}, U3090: {"batch": 0},
                                U5090: {"batch": 2}}, quota=10)
    clock = Clock()
    sp = _sp(fake, clock)
    offers = _search(sp)
    stamp = int(T0.timestamp())
    by: dict[str, list[Offer]] = {}
    for o in offers:
        by.setdefault(str(o.provider_ref), []).append(o)
    assert set(by) == {U4090, U4090_LAPTOP, U4080S, U5090}  # 3090: none available
    assert {u: len(v) for u, v in by.items()} == {U4090: 2, U4090_LAPTOP: 1, U4080S: 4,
                                                   U5090: 1}  # half of 3, 1, 7, 2, rounded up
    assert sorted(str(o.offer_id) for o in by[U4090]) == [
        f"salad:{U4090}:batch@{stamp}#{k}" for k in (1, 2)]
    o = by[U4090][0]
    assert (o.provider, o.gpu_name, o.dph_total, o.tier, o.capacity, o.machine_id,
            o.num_gpus) == ("salad", "RTX 4090", 0.16, "batch", 2, None, 1)
    assert by[U4090_LAPTOP][0].gpu_name == "RTX 4090 Laptop"
    assert by[U4080S][0].gpu_name == "RTX 4080S" and by[U4080S][0].capacity == 4
    assert [x.dph_total for x in offers] == sorted(x.dph_total for x in offers)
    avail = fake.calls_to("availability")
    asked = [c["json"]["gpu_classes"] for c in avail]
    assert sorted(a[0] for a in asked) == sorted([U4090, U4090_LAPTOP, U4080S, U3090, U5090])
    assert all(len(a) == 1 for a in asked)
    assert not {UAMD, USD, UMULTI} & {a[0] for a in asked}
    assert all(c["json"] == {"gpu_classes": c["json"]["gpu_classes"], "cpu": 2,
                             "memory": 4096, "storage_amount": 50 * 1024**3} for c in avail)
    assert all(c["path"] == f"/api/public/organizations/{ORG}/availability/sce-gpu-availability"
               for c in avail)

    clock.t += 100.0  # inside the TTL: no new availability read; class list and quota again
    again = _search(sp)
    assert len(fake.calls_to("availability")) == 5
    assert len(fake.calls_to("classes")) == 2 and len(fake.calls_to("quotas")) == 2
    assert not {x.offer_id for x in offers} & {x.offer_id for x in again}  # fresh ids
    clock.t += AVAILABILITY_TTL_S
    _search(sp)
    assert len(fake.calls_to("availability")) == 10  # read again once it is 300 s old

    high = _sp(fake, priority="high")
    hi = _search(high, ["RTX 4090"])
    assert {(x.provider_ref, x.tier, x.dph_total) for x in hi} == {(U4090, "high", 0.44)}
    assert len(hi) == 5  # 9 available, 10 replicas left: half of 9, rounded up
    fake.quota_used_elsewhere = 8  # 2 replicas left: the quota caps below the class's 5
    assert len(_search(_sp(fake, priority="high"), ["RTX 4090"])) == 2


def test_search_honours_the_runs_cards() -> None:
    """``gpu_names`` (the run's cards, in Vast's spelling) keep only those classes -- the
    laptop part is another model -- and only those are asked about; with none of them on
    Salad, nothing past the class list is read. Salad filters by no CUDA version: a minimum
    is said, not sent."""
    fake = FakeSalad()
    sp = _sp(fake)
    assert {o.gpu_name for o in _search(sp, ["RTX_4090"])} == {"RTX 4090"}
    assert [c["json"]["gpu_classes"] for c in fake.calls_to("availability")] == [[U4090]]
    assert {o.gpu_name for o in _search(_sp(fake), ["RTX 4080S", "RTX 3090"])} == {
        "RTX 4080S", "RTX 3090"}
    n = len(fake.calls)
    assert _search(sp, ["H100"]) == [] and len(fake.calls) == n + 1  # the class list only
    got = sp.search(gpu_names=["RTX 4090"], disk_gb=50, min_cuda=12.8, dead=None,
                    price_bands=1, max_s=None)
    assert got and any("CUDA 12.8" in line for line in sp.last_search)
    assert all("cuda" not in str(c["json"]).lower() for c in fake.calls if c["json"])


def test_search_failures_and_unknowns() -> None:
    """Offers are advisory, but a search that read nothing raises: the class list failing, or
    every availability read failing. One class's availability failing leaves out that class;
    an unreadable quota caps by availability alone (Salad refuses a create over quota, creating
    nothing); an availability reply that leaves the run's priority out is *unknown*, never
    zero or plenty -- that class is left out and the search says so."""
    fake = FakeSalad()
    sp = _sp(fake)
    fake.script["classes"] = [500]
    with pytest.raises(RuntimeError, match="GPU classes"):
        _search(sp)
    assert any("500" in line for line in sp.last_search)

    fake.script["availability"] = [503]
    got = _search(_sp(fake), ["RTX 4090", "RTX 3090"])
    assert {o.provider_ref for o in got} == {U3090}
    fake.script["availability"] = [TimeoutError("read timed out"), 500]
    with pytest.raises(RuntimeError, match="availability"):
        _search(_sp(fake), ["RTX 4090", "RTX 3090"])

    fake.script["quotas"] = [500]
    sp2 = _sp(fake)
    assert len(_search(sp2, ["RTX 4090"])) == 3  # half of availability's 5; no quota cap
    assert any("quota" in line for line in sp2.last_search)

    fake.unknown_priorities = {"batch"}
    sp3 = _sp(fake)
    assert _search(sp3, ["RTX 4090"]) == []
    assert any("unknown" in line for line in sp3.last_search)


def test_search_leaves_out_what_a_create_would_refuse() -> None:
    """A class whose bounds exclude the group (more RAM than 4096 MB, a disk past its storage)
    is never an offer and never asked about; a disk over Salad's 250 GB gives no offer at all;
    no quota left gives none."""
    classes = [gpu_class(U4090, "RTX 4090 (24 GB)", {"batch": "0.160"}, min_ram=8192),
               gpu_class(U3090, "RTX 3090 (24 GB)", {"batch": "0.090"},
                         max_storage=40 * 1024**3),
               gpu_class(U5090, "RTX 5090 (32 GB)", {"batch": "0.250"})]
    fake = FakeSalad(classes=classes)
    sp = _sp(fake)
    assert {o.provider_ref for o in _search(sp)} == {U5090}
    assert [c["json"]["gpu_classes"] for c in fake.calls_to("availability")] == [[U5090]]
    assert _search(sp, disk_gb=251) == [] and any("250" in ln for ln in sp.last_search)
    fake.quota_used_elsewhere = fake.quota
    assert _search(_sp(fake)) == []


def test_search_offers_a_share_of_the_estimate_up_to_the_cap() -> None:
    """Live run ``20261221-180908-dacfb4`` asked for 32 x RTX 5080 at batch with 82 available
    and got 4 a search, a search every ~2 min: 14.5 of its 18 minutes went on renting. A class
    now offers half its estimate (rounded up), within the replica quota left and at most
    :data:`MAX_OFFERS_PER_CLASS` (32) a search -- so that run's one search offers all 32."""
    assert MAX_OFFERS_PER_CLASS == 32
    cases = [  # (available at batch, quota left) -> offers
        ((82, 46), 32), ((82, 20), 20), ((200, 100), 32), ((7, 50), 4), ((1, 50), 1),
        ((0, 50), 0), ((60, 50), 30),
    ]
    for (available, quota), want in cases:
        fake = FakeSalad(available={U4090: {"batch": available}}, quota=quota)
        got = _search(_sp(fake), ["RTX 4090"])
        assert len(got) == want, (available, quota, len(got))
        assert all(o.capacity == want for o in got)
        assert len({o.offer_id for o in got}) == want


def test_a_class_whose_groups_stay_allocating_is_held() -> None:
    """Salad's estimate is not a reservation: a create on a class with no node free is still
    answered 201, and its instance stays ``allocating`` (Salad's troubleshooting page) -- that
    is how a create fails for capacity there. A group this client created, never seen placed
    and still with an instance ``allocating`` :data:`ALLOCATE_STALL_S` after its create holds
    its class: searches offer none of it, and a rent of an offer already made is refused
    unsent, until :data:`CLASS_HOLD_S` after the last listing that saw a group of it stalled.
    Other classes are untouched. The hold says what it saw in the search's log, not a cause it
    cannot know."""
    assert (ALLOCATE_STALL_S, CLASS_HOLD_S) == (180.0, 600.0)
    fake = FakeSalad(available={U4090: {"batch": 10}, U3090: {"batch": 10}}, quota=50)
    fake.never_allocate.add(U4090)
    clock = Clock()
    sp = _sp(fake, clock)
    offers = _search(sp, ["RTX 4090", "RTX 3090"])
    assert _rent(sp, _of(offers, U4090, 1), 1).instance_id
    assert _rent(sp, _of(offers, U4090, 2), 2).instance_id
    assert _rent(sp, _of(offers, U3090, 1), 3).instance_id  # allocates (fake: running)

    clock.t += 100.0  # under the stall time: still offered
    sp.instances_for_run(RUN, PROJ)
    assert {o.provider_ref for o in _search(sp, ["RTX 4090", "RTX 3090"])} == {U4090, U3090}

    clock.t += 100.0  # 200 s after the creates, both 4090 groups still allocating
    sp.instances_for_run(RUN, PROJ)
    held = _search(sp, ["RTX 4090", "RTX 3090"])
    assert {o.provider_ref for o in held} == {U3090}
    line = next(ln for ln in sp.last_search if ln.startswith("RTX 4090"))
    assert "held" in line and "2 of this run's groups" in line and "allocating" in line
    assert "estimate" not in line  # a cause it cannot know
    creates = len(fake.calls_to("create"))
    r = _rent(sp, _of(offers, U4090, 3), 4)  # an offer made before the hold
    assert r.instance_id is None and r.refused and not r.refuse_offer
    assert r.status is None and r.stop_provider is None and "held" in str(r.error)
    assert len(fake.calls_to("create")) == creates  # not sent

    clock.t += CLASS_HOLD_S + 10.0  # still stalled: still held
    sp.instances_for_run(RUN, PROJ)
    assert {o.provider_ref for o in _search(sp, ["RTX 4090", "RTX 3090"])} == {U3090}
    for i in (1, 2):
        assert sp.destroy(f"salad:{_label(i)}") == "confirmed"
    sp.instances_for_run(RUN, PROJ)  # none stalled now: the hold runs out from the last one
    assert {o.provider_ref for o in _search(sp, ["RTX 4090", "RTX 3090"])} == {U3090}
    reads = len(fake.calls_to("availability"))
    clock.t += CLASS_HOLD_S
    sp.instances_for_run(RUN, PROJ)
    back = _search(sp, ["RTX 4090", "RTX 3090"])
    assert U4090 in {o.provider_ref for o in back}
    assert len(fake.calls_to("availability")) == reads + 2  # read afresh (older than the TTL)



def _stalled_world() -> tuple[FakeSalad, Clock, SaladProvider]:
    fake = FakeSalad(available={U4090: {"batch": 10}}, quota=50)
    clock = Clock()
    sp = _sp(fake, clock)
    assert _rent(sp, _of(_search(sp, ["RTX 4090"]), U4090, 1), 1).instance_id
    return fake, clock, sp


def _held_after(fake: FakeSalad, clock: Clock, sp: SaladProvider, dt: float) -> bool:
    clock.t += dt
    sp.instances_for_run(RUN, PROJ)
    return _search(sp, ["RTX 4090"]) == []


def test_a_group_that_was_placed_or_is_preparing_or_stopped_holds_nothing() -> None:
    """Only a group never seen placed, with an instance waiting for a node, is a capacity
    stall. Not: a group a node took (``downloading`` and on) that Salad later reallocates (its
    node interrupted, the instance ``allocating`` again, long after the create); a group in
    Salad's image-preparing phase (``pending`` with no instance yet); a stopped group, whatever
    its instance reads; a group this client did not create (a restarted loop cannot know
    whether it was ever placed); another run's group."""
    # reallocation: placed (seen running), then back to allocating 20 min after the create
    fake, clock, sp = _stalled_world()
    fake.set_state(_label(1), status="running", instance_state="running")
    sp.instances_for_run(RUN, PROJ)
    fake.set_state(_label(1), status="pending", instance_state="allocating")
    assert not _held_after(fake, clock, sp, 1200.0)
    assert not _held_after(fake, clock, sp, 600.0)
    # ... and a node seen pulling the image counts as placed too
    fake, clock, sp = _stalled_world()
    fake.set_state(_label(1), instance_state="downloading")
    sp.instances_for_run(RUN, PROJ)
    fake.set_state(_label(1), instance_state="allocating")
    assert not _held_after(fake, clock, sp, 1000.0)
    # Salad preparing the image: pending, no instance yet
    fake, clock, sp = _stalled_world()
    fake.set_state(_label(1), status="pending", instances=0)
    assert not _held_after(fake, clock, sp, ALLOCATE_STALL_S + 60.0)
    # a stopped group with an instance still reading allocating
    fake, clock, sp = _stalled_world()
    fake.set_state(_label(1), status="stopped", instance_state="allocating")
    assert not _held_after(fake, clock, sp, ALLOCATE_STALL_S + 60.0)
    # the control: the same group, never placed, pending with an allocating instance is held
    fake, clock, sp = _stalled_world()
    fake.set_state(_label(1), status="pending", instance_state="allocating")
    assert _held_after(fake, clock, sp, ALLOCATE_STALL_S + 1.0)

    # a restarted loop's client did not create the group: it never holds on it
    fake3 = FakeSalad(available={U4090: {"batch": 10}}, quota=50)
    fake3.add_group(_label(1), uuid=U4090, status="pending", instance_state="allocating",
                    create_time=T0.isoformat().replace("+00:00", "Z"))
    c3 = Clock()
    sp3 = _sp(fake3, c3)
    assert not _held_after(fake3, c3, sp3, ALLOCATE_STALL_S + 600.0)
    # only this run's groups count: another run's stalled group holds nothing here
    fake4 = FakeSalad(available={U4090: {"batch": 10}}, quota=50)
    fake4.add_group(fleet_label(OTHER, 1, project=PROJ), uuid=U4090, status="pending",
                    instance_state="allocating", create_time="2026-12-20T12:00:00Z")
    sp4 = _sp(fake4)
    sp4.instances_for_run(RUN, PROJ)
    assert _search(sp4, ["RTX 4090"])


def test_calls_are_spaced_by_the_politeness_interval() -> None:
    """At least ``min_interval_s`` (0.30 s: Salad allows 240 calls a minute per key, one per
    0.25 s, so 0.30 s keeps a margin under it) between two calls, on the adapter's own clock;
    a wall-time cap stops the availability reads."""
    fake = FakeSalad()
    clock = Clock()
    fake.clock = clock
    sp = _sp(fake, clock)
    assert sp.traits.min_interval_s == 0.30
    _search(sp)
    sp.instances_for_run(RUN, PROJ)
    gaps = [b - a for a, b in zip(fake.call_times, fake.call_times[1:])]
    assert len(gaps) >= 5 and min(gaps) >= 0.30 - 1e-9
    capped = _sp(FakeSalad(), Clock())
    _search(capped, max_s=0.6)
    assert any("cap" in line for line in capped.last_search)


# --------------------------------------------------------------------------------------- rent


def test_rent_creates_one_group_per_machine() -> None:
    """One container group per machine: named by the run's label, one GPU class, one replica,
    the run's priority, ``restart_policy`` :data:`RESTART_POLICY` (provisional), autostart, 2
    vCPU / 4096 MB, the disk in bytes, the fetch-and-run command, and no environment at all (no
    secret goes on a box), with ``image_caching`` on (``container.image_caching``, a boolean in
    Salad's create-container-group schema). Sent once, with the key only in the
    ``Salad-Api-Key`` header. The instance id is ``salad:<group name>``."""
    assert RESTART_POLICY == "never"
    fake = FakeSalad()
    sp = _sp(fake)
    offers = _search(sp)
    r = _rent(sp, _of(offers))
    assert r == RentResult(f"salad:{_label(1)}", None)
    (call,) = fake.calls_to("create")
    assert call["method"] == "POST"
    assert call["path"] == f"/api/public/organizations/{ORG}/projects/{PROJECT}/containers"
    assert SALAD_API + "/organizations" == "https://api.salad.com/api/public/organizations"
    assert call["json"] == {
        "name": _label(1),
        "container": {
            "image": "img:1",
            "command": boot.salad_command(URL),
            "resources": {"cpu": 2, "memory": 4096, "gpu_classes": [U4090],
                          "storage_amount": 60 * 1024**3},
            "priority": "batch",
            "image_caching": True,
        },
        "replicas": 1,
        "restart_policy": "never",
        "autostart_policy": True,
    }
    assert call["headers"]["Salad-Api-Key"] == KEY and "Authorization" not in call["headers"]
    r2 = _rent(sp, _of(offers, U4090, 2), 2)
    assert r2.instance_id == f"salad:{_label(2)}"
    assert fake.listed() == [_label(1), _label(2)]
    assert all(g["replicas"] == 1 for g in fake.groups.values())


def test_rent_answers() -> None:
    """Salad's answer to the one request sent decides: a 429 is a rate limit; over quota is a
    refusal (nothing created) that also stops the offers until the quota is read again;
    ``name_conflict`` is *unknown* (a group of that name exists or existed: the label sweep
    decides); no answer or a 5xx is unknown and never retried (Salad has no idempotency key);
    no credits, a 401/403, a 404 (org/project) or any other 4xx stops Salad for the run; a
    class Salad no longer has, or whose resource options it refuses (``invalid_*_option``: the
    docs tie these to the class), is refused for the run."""
    fake = FakeSalad()
    sp = _sp(fake)
    offers = _search(sp)

    fake.script["create"] = [429]
    r = _rent(sp, _of(offers))
    assert r.refused and r.rate_limited and r.stop_provider is None

    fake.types[400] = "created_replicas_quota_exceeded"
    fake.script["create"] = [400]
    r = _rent(sp, _of(offers))
    assert r.refused and not r.refuse_offer and r.stop_provider is None and "quota" in r.error
    n = len(fake.calls_to("create"))
    r = _rent(sp, _of(offers, U4090, 2), 2)  # known over quota: not sent
    assert r.refused and len(fake.calls_to("create")) == n
    offers = _search(sp)  # the quota is read again

    for item in (TimeoutError("read timed out"), 500, 502,
                 CreateThenRaise(ConnectionError("reset"))):
        n = len(fake.calls_to("create"))
        fake.script["create"] = [item]
        r = _rent(sp, _of(offers), 3)
        assert r.instance_id is None and not r.refused, item
        assert len(fake.calls_to("create")) == n + 1  # one attempt, never a retry
    assert _label(3) in fake.groups  # the lost reply's group exists: adopted by label later

    r = _rent(sp, _of(offers), 3)  # the same name again: Salad says name_conflict
    assert r.instance_id is None and not r.refused and "name_conflict" in (r.error or "")

    for status, type_ in ((400, "no_credits_available"), (401, None), (403, None),
                          (404, None), (400, None), (409, None), (422, None)):
        fake.types.pop(400, None)
        if type_ is not None:
            fake.types[status] = type_
        fake.script["create"] = [status]
        r = _rent(_sp(fake), _of(offers), 9)
        assert r.refused and r.stop_provider, (status, type_)
        if type_:
            assert type_ in r.stop_provider

    fake.types[400] = "gpu_class_no_longer_available"
    fake.script["create"] = [400]
    r = _rent(sp, _of(offers, U4090, 2), 4)
    assert r.refused and r.refuse_offer and r.stop_provider is None
    assert U4090 not in {o.provider_ref for o in _search(sp)}  # refused for the run
    r = _rent(sp, _of(offers, U4090, 3), 5)
    assert r.refused and "refused" in (r.error or "")  # not sent

    fake.types[400] = "https://api.salad.com/errors/invalid_ram_option"  # a URI type
    fake.script["create"] = [400]
    r = _rent(sp, _of(offers, U5090), 6)
    assert r.refused and r.refuse_offer and r.stop_provider is None


def test_rent_refuses_without_sending_what_is_not_salads() -> None:
    """Nothing is sent for an offer that is not Salad's, at another priority than the run's,
    with no fetch URL, with a label Salad cannot name a group by, or a disk over 250 GB."""
    fake = FakeSalad()
    sp = _sp(fake)
    offers = _search(sp)
    o = _of(offers)
    vast = Offer(offer_id=7, machine_id=1, gpu_name="RTX 4090", num_gpus=1, dph_total=0.3,
                 reliability=0.99, cpu_cores=8.0, compute_cap=890, cuda_max_good=12.8,
                 disk_gb=100.0, inet_down_cost_per_gb=0.0, geolocation="US", dlperf=50.0)
    from dataclasses import replace

    for bad, kw in ((vast, {}), (replace(o, tier="high"), {}),
                    (replace(o, provider_ref="not-a-uuid"), {}),
                    (o, {"boot_": BootPayload(script="x", fetch_url=None)}),
                    (o, {"disk_gb": 251})):
        r = _rent(sp, bad, **kw)  # type: ignore[arg-type]
        assert r.refused and r.instance_id is None, (bad.offer_id, kw)
    r = sp.rent(o, label="Lab_Not-A-Name", image="img", disk_gb=50, boot=BOOT)
    assert r.refused and r.stop_provider
    assert fake.calls_to("create") == []


def test_command_fits_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Salad caps each command element at 1,000 characters and the command at 100 elements: the
    boot command (``boot.salad_command``) fits with a 600-character pre-signed URL, and an
    over-long URL is refused before anything is sent. Salad's documented security filter
    rejects a command where ``curl``/``wget``/``perl`` comes right after ``;``, ``|`` or
    ``||``: :func:`filter_hazard` names it. Boot's own command passes that same predicate (and
    the fake's filter), so a rent with it is sent; a command that did not would never be -- the
    rent is refused and Salad stopped for the run with the reason."""
    url600 = "https://acct.r2.cloudflarestorage.com/b/k?X-Amz-Signature=" + "a" * 542
    assert len(url600) == 600
    cmd = boot.salad_command(url600)
    assert len(cmd) <= 100 and max(len(e.encode()) for e in cmd) <= 1000

    for hazardous in ('a; curl x', 'a;wget x', 'a | perl -e 1', 'a||wget -q x', 'a ||  curl x'):
        assert filter_hazard(["bash", "-c", hazardous]) is not None, hazardous
    for fine in ('a && curl x', 'a\ncurl x', 'a; /usr/bin/curl x', 'curl x', 'a; curly',
                 'echo wget'):
        assert filter_hazard(["bash", "-c", fine]) is None, fine

    fake = FakeSalad()
    sp = _sp(fake)
    offers = _search(sp)
    long_url = "https://acct.r2.cloudflarestorage.com/b/k?X-Amz-Signature=" + "a" * 1000
    r = _rent(sp, _of(offers), boot_=BootPayload(script="x", fetch_url=long_url))
    assert r.refused and r.instance_id is None and long_url not in (r.error or "")
    assert fake.calls_to("create") == []

    real = boot.salad_command(URL)
    assert filter_hazard(real) is None and filter_hazard(cmd) is None
    r = _rent(sp, _of(offers), 2)
    assert r == RentResult(f"salad:{_label(2)}", None)
    (call,) = fake.calls_to("create")
    assert call["json"]["container"]["command"] == real

    # A command the filter rejects is never sent: refused, and Salad stopped for the run.
    monkeypatch.setattr(salad_mod, "salad_command", lambda url: [
        "bash", "-c", "u=" + shlex.quote(url) + ';true||wget -q -O- "$u"'])
    r = _rent(sp, _of(offers, U4090, 3), 3)
    assert r.refused and r.stop_provider and "filter" in r.stop_provider
    assert len(fake.calls_to("create")) == 1
    assert URL not in r.stop_provider and SIG not in r.stop_provider


# ------------------------------------------------------------ the boot command on a bare image
# The first live Salad run (2026-12-21, nvidia/cuda:12.8.1-base-ubuntu24.04) booted a container
# that has no curl, no wget and no python3: the command's fetch loop retried forever and no
# worker ever started. These run the real command in bash with a PATH that holds only what the
# test puts there, so "the image has no curl" is literally true.

#: A test's sleep: records how long it was asked to wait and returns at once; on its
#: ``$MAXSLEEP``-th call it ends the command (its parent), so a loop that retries forever stops.
_SLEEP = ('echo "$1" >>"$LOG/sleeps"\n'
          'n=$(($(wc -l <"$LOG/sleeps" 2>/dev/null || echo 0)))\n'
          '[ "$n" -lt "${MAXSLEEP:-99}" ] || kill -TERM "$PPID"\n')
#: What a fetcher writes as the boot script: proves the command execs what it fetched.
_BOOTED = 'echo booted >>"$LOG/booted"'


#: ``timeout`` as coreutils': records what it wraps in ``$LOG/timeouts`` (not ``calls``) and
#: runs it -- or, with ``$TIMEOUT_EXPIRES``, gives up at once as a hung command would (124).
_TIMEOUT = ('echo "timeout $*" >>"$LOG/timeouts"\n'
            '[ -z "$TIMEOUT_EXPIRES" ] || exit 124\n'
            'shift\n'
            'exec "$@"\n')


def _image(tmp_path: Path, tools: dict[str, str], *, timeout: bool = True
           ) -> tuple[Path, dict[str, str]]:
    """A bin dir standing for an image that ships only ``bash``, the test's ``sleep``, a
    ``timeout`` (unless ``timeout=False``) and ``tools`` (name -> a bash body; ``chmod`` is
    there for a stub ``apt-get`` to install with), and the environment that runs the command in
    it. Every stub logs to ``$LOG/calls``."""
    bin_dir, log = tmp_path / "bin", tmp_path / "log"
    bin_dir.mkdir()
    log.mkdir()
    real_bash = shutil.which("bash")
    assert real_bash is not None
    (bin_dir / "bash").symlink_to(real_bash)
    (bin_dir / "wc").symlink_to(shutil.which("wc") or "/usr/bin/wc")
    (bin_dir / "chmod").symlink_to(shutil.which("chmod") or "/bin/chmod")
    stubs = {"sleep": _SLEEP, **({"timeout": _TIMEOUT} if timeout else {}), **tools}
    for name, body in stubs.items():
        (bin_dir / name).write_text(f"#!{real_bash}\n{body}\n")
        (bin_dir / name).chmod(0o755)
    env = {"PATH": str(bin_dir), "LOG": str(log), "TMPDIR": str(tmp_path),
           "BIN": str(bin_dir), "STUB_BASH": real_bash}
    return log, env


def _calls(log: Path, name: str = "calls") -> list[str]:
    f = log / name
    return f.read_text().splitlines() if f.exists() else []


#: ``apt-get`` as on a Debian/Ubuntu image: ``install`` puts a ``python3`` on the PATH (a stub
#: that "fetches" by writing the boot script to its last argument, ``$PY3``).
_APT_GET = (
    'echo "apt-get $* DEBIAN_FRONTEND=$DEBIAN_FRONTEND" >>"$LOG/calls"\n'
    '[ -z "$APT_FAILS" ] || exit 100\n'
    'if [ "$1" = install ] && [ ! -e "$BIN/python3" ]; then\n'
    '  printf "#!%s\\n%s\\n" "$STUB_BASH" "$PY3" >"$BIN/python3"; chmod 755 "$BIN/python3"\n'
    'fi\n'
)
#: ``python3 -c <code> "$u" "$f"``: fails while ``$R2_DOWN`` is set, else writes the boot
#: script to ``$f``.
_PY3 = ('echo "python3 $3" >>"$LOG/calls"\n'
        '[ -z "$R2_DOWN" ] || exit 1\n'
        f"printf '%s\\n' '{_BOOTED}' >\"$4\"\n")
#: ``curl -fsS -m 120 -o "$f" "$u"``: fails (as a 403 or an expired URL would) on its first
#: ``$CURL_FAILS`` calls, then writes the boot script to ``$f``.
_CURL = ('echo "curl $6" >>"$LOG/calls"; echo x >>"$LOG/curls"\n'
         'n=$(($(wc -l <"$LOG/curls")))\n'
         '[ "$n" -gt "${CURL_FAILS:-0}" ] || exit 22\n'
         f"printf '%s\\n' '{_BOOTED}' >\"$5\"\n")
_APT_UPDATE = "apt-get update -qq DEBIAN_FRONTEND=noninteractive"
_APT_INSTALL = ("apt-get install -y -qq --no-install-recommends python3 ca-certificates "
                "DEBIAN_FRONTEND=noninteractive")


def _run_boot(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("has_timeout", [True, False])
def test_boot_command_installs_a_fetcher_on_an_image_with_none(
    tmp_path: Path, has_timeout: bool
) -> None:
    """An image with no curl, no wget and no python3, but apt-get (the CUDA base images): the
    command installs python3 and ca-certificates non-interactively, each apt-get bounded by
    ``timeout 300`` (run bare on an image without ``timeout``), fetches the script with python3
    and execs it -- no retry wait. The pre-signed URL is its own command element (the script's
    element stays under Salad's 1,000 whatever the URL's length), and nothing the command
    prints carries it (``$0``, which bash's own messages lead with, is a name)."""
    log, env = _image(tmp_path, {"apt-get": _APT_GET}, timeout=has_timeout)
    env["PY3"] = _PY3
    cmd = boot.salad_command(URL)
    assert cmd[:2] == ["bash", "-c"] and cmd[-1] == URL and URL not in cmd[2]
    assert len(cmd[2].encode()) <= boot.MAX_BOOT_BYTES["salad"]
    out = _run_boot(cmd, env)
    assert out.returncode == 0, out.stderr
    assert (log / "booted").read_text() == "booted\n"
    assert _calls(log) == [_APT_UPDATE, _APT_INSTALL, f"python3 {URL}"]
    assert _calls(log, "timeouts") == ([
        "timeout 300 apt-get update -qq",
        "timeout 300 apt-get install -y -qq --no-install-recommends python3 ca-certificates",
    ] if has_timeout else [])
    assert not (log / "sleeps").exists()
    assert SIG not in out.stdout + out.stderr and "X-Amz" not in out.stdout + out.stderr


@pytest.mark.parametrize("fetcher", ["curl", "python3"])
def test_boot_command_never_installs_where_python3_is_there(
    tmp_path: Path, fetcher: str
) -> None:
    """python3 is in the image: a fetch that fails (a 403, an expired URL, R2 down) is retried
    on the doubling wait and never sets off an apt-get -- the boot path needs nothing more.
    With curl the fetch works on its third try; with python3 alone it never does."""
    log, env = _image(tmp_path, {"apt-get": _APT_GET, "python3": _PY3,
                                 **({"curl": _CURL} if fetcher == "curl" else {})})
    env.update(CURL_FAILS="2", R2_DOWN="1", MAXSLEEP="3")
    out = _run_boot(boot.salad_command(URL), env)
    assert not [c for c in _calls(log) if c.startswith("apt-get")], _calls(log)
    if fetcher == "curl":
        assert out.returncode == 0, out.stderr
        assert (log / "booted").read_text() == "booted\n"
        assert (log / "sleeps").read_text().split() == ["5", "10"]
    else:
        assert out.returncode == -signal.SIGTERM  # still retrying when the test ended it
        assert (log / "sleeps").read_text().split() == ["5", "10", "20"]
        assert not (log / "booted").exists()


def test_boot_command_uses_curl_and_installs_nothing(tmp_path: Path) -> None:
    """Where curl is in the image the command fetches with it, as before: nothing installed --
    even with no python3 (the boot script's supervisor installs that itself)."""
    log, env = _image(tmp_path, {"curl": _CURL, "apt-get": _APT_GET})
    out = _run_boot(boot.salad_command(URL), env)
    assert out.returncode == 0, out.stderr
    assert (log / "booted").read_text() == "booted\n"
    assert _calls(log) == [f"curl {URL}"]


def test_boot_command_without_apt_get_retries_and_logs(tmp_path: Path) -> None:
    """Nothing to fetch with and nothing to install one with: the command neither crashes nor
    exits -- it logs each failure and retries on a doubling wait (5, 10, 20 s ...)."""
    log, env = _image(tmp_path, {})
    env["MAXSLEEP"] = "3"
    out = _run_boot(boot.salad_command(URL), env)
    assert out.returncode == -signal.SIGTERM  # still retrying when the test ended it
    assert (log / "sleeps").read_text().split() == ["5", "10", "20"]
    assert [ln for ln in out.stdout.splitlines() if "boot fetch failed" in ln] == [
        f"lab-fleet: boot fetch failed, retry in {t} s" for t in (5, 10, 20)]
    assert not (log / "booted").exists() and URL not in out.stdout + out.stderr


@pytest.mark.parametrize("fault", ["none", "apt fails", "apt hangs"])
def test_boot_command_installs_once_and_retries_a_failed_install(
    tmp_path: Path, fault: str
) -> None:
    """No fetcher, and the fetch keeps failing after python3 is installed (R2 down): the
    command installs once, not every round. An install that failed -- apt-get's own error
    (not root, no network) or ``timeout 300`` ending a hung mirror or a held dpkg lock -- is
    logged as such and tried again the next round."""
    log, env = _image(tmp_path, {"apt-get": _APT_GET})
    env.update(PY3=_PY3, R2_DOWN="1", MAXSLEEP="3")
    if fault == "apt fails":
        env["APT_FAILS"] = "1"
    if fault == "apt hangs":
        env["TIMEOUT_EXPIRES"] = "1"
    out = _run_boot(boot.salad_command(URL), env)
    assert out.returncode == -signal.SIGTERM
    apt = [c.split()[1] for c in _calls(log) if c.startswith("apt-get")]
    failed = [ln for ln in out.stdout.splitlines() if "apt-get failed" in ln]
    if fault == "none":
        assert apt == ["update", "install"] and failed == []
        assert len(_calls(log, "timeouts")) == 2
    else:
        assert apt == (["update"] * 3 if fault == "apt fails" else [])
        assert len(failed) == 3 and "not root?" in failed[0]
        assert len(_calls(log, "timeouts")) == 3


def test_boot_command_fits_any_url_up_to_salads_limit() -> None:
    """The URL is an element of its own, so the script's element is the same for every URL and
    a URL of up to 1,000 bytes fits; one byte more is refused before anything is sent."""
    head = "https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com/b/k?X-Amz-Signature="
    for n in (405, 600, 1000):
        url = head + "a" * (n - len(head))
        cmd = boot.salad_command(url)
        assert cmd == [*boot.salad_command(URL)[:-1], url]
        assert len(cmd) <= 100 and max(len(e.encode()) for e in cmd) <= 1000
    with pytest.raises(ValueError, match="1,000"):
        boot.salad_command(head + "a" * (1001 - len(head)))


# ------------------------------------------------------------------------------------ destroy


def test_destroy_stops_then_deletes() -> None:
    """A destroy always sends the stop, then the delete, and the delete's documented answer
    decides -- a stop's 404 is undocumented, so it decides nothing (review Minor 2): 2xx
    ``confirmed``; 404 ``confirmed`` only once this provider has listed the project whole (R19:
    before that a 404 may mean a wrong org or project, not a deleted group), else ``unknown``;
    429, 5xx or no answer ``unknown`` (the next round tries again); any other 4xx ``failed``.
    An id that is not a Salad group's is never sent: ``unknown``."""
    fake = FakeSalad()
    sp = _sp(fake)
    fake.add_group(_label(1))
    assert sp.destroy(f"salad:{_label(1)}") == "confirmed"  # 202 and 202: no listing needed
    routes = [fake._route(c["method"], c["path"]) for c in fake.calls]
    assert routes == ["stop", "delete"]
    base = f"/api/public/organizations/{ORG}/projects/{PROJECT}/containers/{_label(1)}"
    assert [c["path"] for c in fake.calls] == [base + "/stop", base]
    assert fake.listed() == []

    n = len(fake.calls)
    assert sp.destroy(f"salad:{_label(1)}") == "unknown"  # 404, 404 -- and nothing listed yet
    assert [fake._route(c["method"], c["path"]) for c in fake.calls[n:]] == ["stop", "delete"]
    assert sp.instances_for_run(RUN, PROJ) == []  # the project lists whole: it exists
    assert sp.destroy(f"salad:{_label(1)}") == "confirmed"  # now a 404 is a group gone

    for i, (stop, delete, want) in enumerate((
            (500, 403, "failed"), (TimeoutError("t"), 409, "failed"),
            (None, 500, "unknown"), (None, 429, "unknown"),
            (None, TimeoutError("read timed out"), "unknown"),
            (TimeoutError("t"), None, "confirmed"), (429, None, "confirmed"),
            (404, None, "confirmed"), (404, 500, "unknown"))):
        name = _label(10 + i)
        fake.add_group(name)
        fake.script["stop"] = [stop] if stop is not None else []
        fake.script["delete"] = [delete] if delete is not None else []
        assert sp.destroy(f"salad:{name}") == want, (stop, delete)
        assert [fake._route(c["method"], c["path"]) for c in fake.calls[-2:]] == [
            "stop", "delete"]
    n = len(fake.calls)
    for bad in (5, True, None, _label(1), "runpod:abc", "salad:", "salad:Upper",
                "salad:a/b", "salad:../x", "salad:a?b", "salad:" + "a" * 64):
        assert sp.destroy(bad) == "unknown"  # type: ignore[arg-type]
    assert len(fake.calls) == n

    # A project that does not exist (a wrong pin): its listing raises, so a 404 never proves
    # anything there -- every destroy stays ``unknown``.
    lost = SaladProvider(fake, priority="batch", key=KEY, org=ORG, project="gone-proj",
                         sleep=lambda s: None)
    fake.add_group(_label(30))
    assert lost.destroy(f"salad:{_label(30)}") == "unknown"
    with pytest.raises(ListingError):
        lost.instances_for_run(RUN, PROJ)
    assert lost.destroy(f"salad:{_label(30)}") == "unknown"
    assert _label(30) in fake.listed()


def test_renew_is_a_no_op() -> None:
    """Salad has no lease (``traits.lease_s`` is ``None``): nothing to renew, nothing sent."""
    fake = FakeSalad()
    sp = _sp(fake)
    assert sp.traits.lease_s is None
    assert sp.renew(f"salad:{_label(1)}", T0) is True
    assert fake.calls == []


# ------------------------------------------------------------------------------------ listing


def test_list_filters_label_and_raises_on_failure() -> None:
    """R24: the project's groups are read whole, matched on the whole name, and each kept
    group's instances read; anything not readable whole raises -- the group list failing, a
    reply that is not a list of rows, an instance read failing for a group of ours -- never a
    shorter list. Each is ``salad:<name>``, with the class price at the group's priority (once a
    search has read the prices), no host, and its state from its instances."""
    fake = FakeSalad()
    sp = _sp(fake)
    ours = [_label(i) for i in (1, 2, 3)]
    sibling = _label(1, OTHER)
    foreign = "lab-break-hashes-20261216-161551-f8f88d-m01"
    for name in [*ours, sibling, foreign, ours[0] + "0x", "my-notebook", "x" + ours[1]]:
        fake.add_group(name)
    got = sp.instances_for_run(RUN, PROJ)
    assert sorted(i.label for i in got) == ours
    assert all(i.instance_id == f"salad:{i.label}" and i.provider == "salad"
               and i.host_id is None and i.state == "running" and i.bills for i in got)
    assert all(i.billed_dph is None for i in got)  # no prices read yet
    assert len(fake.calls_to("list")) == 1 and len(fake.calls_to("instances")) == 3
    assert sorted(i.label for i in sp.fleet_instances()) == sorted([*ours, sibling, foreign])

    _search(sp)
    fake.groups[ours[1]]["container"]["priority"] = "high"
    del fake.groups[ours[2]]["container"]["priority"]  # and beside it, as an older shape
    fake.groups[ours[2]]["priority"] = "high"
    by = {i.label: i for i in sp.instances_for_run(RUN, PROJ)}
    assert by[ours[0]].billed_dph == 0.16
    assert by[ours[1]].billed_dph == 0.44 and by[ours[2]].billed_dph == 0.44
    assert by[ours[1]].raw["container"]["priority"] == "high"

    for script in ({"list": [500]}, {"list": [TimeoutError("read timed out")]},
                   {"list": [FakeResponse(200, {"items": "nope"})]},
                   {"list": [FakeResponse(200, ["not", "a", "page"])]},
                   {"list": [FakeResponse(200, {"items": ["row"]})]},
                   {"instances": [500]}, {"instances": [None, 404]},
                   {"instances": [TimeoutError("t")]},
                   {"instances": [FakeResponse(200, {"instances": "x"})]},
                   {"instances": [FakeResponse(200, {"instances": ["x"]})]}):
        fake.script = {k: list(v) for k, v in script.items()}
        with pytest.raises(ListingError):
            sp.instances_for_run(RUN, PROJ)
        fake.script = {}
    with pytest.raises(ListingError):
        fake.script = {"list": [503]}
        sp.fleet_instances()


def test_listed_state_and_billing() -> None:
    """A group bills while it has an instance in any state, or is not stopped/succeeded/failed
    (it may yet allocate one); a stopped group with no instance bills nothing. The state is the
    instance's (the furthest along), else the group's. ``raw`` keeps what a report needs and
    never the command (the pre-signed URL) or the environment."""
    fake = FakeSalad()
    sp = _sp(fake)
    fake.add_group(_label(1), status="stopped", instance_state=None)
    fake.add_group(_label(2), status="stopped", instance_state="stopping")
    fake.add_group(_label(3), status="deploying", instance_state="downloading")
    fake.add_group(_label(4), status="pending", instance_state=None)
    fake.add_group(_label(5), status="succeeded", instance_state=None)
    fake.add_group(_label(6), status="mystery", instance_state=None)
    fake.add_group(_label(7), command=["bash", "-c", f"u='{URL}';exec x"])
    fake.groups[_label(7)]["container"]["environment_variables"] = {"X": "secret-ish"}
    by = {i.label: i for i in sp.instances_for_run(RUN, PROJ)}
    assert (by[_label(1)].bills, by[_label(1)].state) == (False, "stopped")
    assert (by[_label(2)].bills, by[_label(2)].state) == (True, "stopping")
    assert (by[_label(3)].bills, by[_label(3)].state) == (True, "downloading")
    assert (by[_label(4)].bills, by[_label(4)].state) == (True, "pending")
    assert by[_label(5)].bills is False
    assert by[_label(6)].bills is True  # an unknown status is never read as "bills nothing"
    for inst in by.values():
        flat = repr(inst.raw)
        assert "command" not in flat and "environment_variables" not in flat
        assert URL not in flat and SIG not in flat
        assert inst.raw["name"] == inst.label
    assert by[_label(3)].raw["instances"][0]["state"] == "downloading"


def test_never_allocated_group_is_billing_and_hostless() -> None:
    """Review Focus 3, at the adapter: a group whose instance never leaves ``allocating`` (no
    capacity for its class) is listed as this run's, state ``allocating``, ``bills`` (it may
    allocate any moment), at its class price -- and with no host, so the loop can only end it at
    the boot allowance and never strike a host for it. Its destroy is the usual stop-then-delete."""
    fake = FakeSalad()
    fake.never_allocate.add(U4090)
    sp = _sp(fake)
    r = _rent(sp, _of(_search(sp)))
    assert r.instance_id == f"salad:{_label(1)}"
    (inst,) = sp.instances_for_run(RUN, PROJ)
    assert (inst.state, inst.bills, inst.host_id, inst.billed_dph) == (
        "allocating", True, None, 0.16)
    assert sp.traits.boot_allowance_s == 2700.0 and sp.traits.self_stop == "none"
    assert sp.destroy(inst.instance_id) == "confirmed" and fake.listed() == []


# --------------------------------------------------------------------------- the watcher gate


def _hb(**kw: Any) -> dict[str, Any]:
    hb: dict[str, Any] = {
        "at": (T0 - timedelta(seconds=30)).isoformat().replace("+00:00", "Z"),
        "lab_version": "0.15.1", "bucket": "bkt", "providers": ["vast", "runpod", "salad"],
        "salad_org": ORG, "salad_project": PROJECT, "watcher_id": "lab-fleet-watcher-1",
    }
    hb.update(kw)
    return hb


def _gate(hb: Any, now: datetime = T0) -> str | None:
    return watcher_covers(hb, now=now, bucket="bkt", salad_org=ORG, salad_project=PROJECT)


def test_watcher_covers() -> None:
    """Salad is ranked only while a watcher covers this run: a heartbeat fresher than 300 s, of
    this bucket, watching Salad in this org and project. Anything else is a reason to leave
    Salad out -- missing, stale (>= 300 s), dated well ahead of now, unreadable, another
    bucket, another org or project, or a watcher that does not watch Salad."""
    assert WATCHER_FRESH_S == 300.0
    assert _gate(_hb()) is None
    assert _gate(_hb(at=(T0 - timedelta(seconds=299)).isoformat())) is None
    assert _gate(_hb(at="2026-12-20T12:59:30")) is None  # naive: read as UTC
    cases = {
        "missing": (None, "no fleet watcher heartbeat"),
        "not a dict": (["x"], "no fleet watcher heartbeat"),
        "stale": (_hb(at=(T0 - timedelta(seconds=300)).isoformat()), "300 s old"),
        "far ahead": (_hb(at=(T0 + timedelta(seconds=900)).isoformat()), "ahead"),
        "no time": (_hb(at=None), "time"),
        "bad time": (_hb(at="yesterday"), "time"),
        "other bucket": (_hb(bucket="other"), "bucket"),
        "no bucket": (_hb(bucket=None), "bucket"),
        "other org": (_hb(salad_org="acme"), "acme"),
        "other project": (_hb(salad_project="prod"), "prod"),
        "no salad": (_hb(providers=["vast", "runpod"]), "does not watch Salad"),
        "providers unreadable": (_hb(providers="salad"), "does not watch Salad"),
        "no providers": (_hb(providers=None), "does not watch Salad"),
    }
    for what, (hb, needle) in cases.items():
        why = _gate(hb)
        assert why is not None and needle in why, (what, why)
    assert _gate(_hb(), now=T0.replace(tzinfo=None)) is None  # a naive now: UTC too


# ----------------------------------------------------------------------------- keys and seams


def test_key_never_in_logs() -> None:
    """Force errors whose texts carry the key or the pre-signed URL: no ``last_search`` line,
    raised text, result text or listed ``raw`` holds either -- the key goes only into the
    ``Salad-Api-Key`` header, the URL only into the create's command."""
    fake = FakeSalad()
    sp = _sp(fake)
    fake.details[500] = f"upstream echoed Salad-Api-Key: {KEY}"
    fake.script["classes"] = [RuntimeError(f"connect failed (Salad-Api-Key={KEY})")]
    with pytest.raises(Exception) as ei:
        _search(sp)
    assert KEY not in str(ei.value) and KEY not in repr(ei.value)
    assert sp.last_search and KEY not in " ".join(sp.last_search)
    fake.script["availability"] = [500]
    _search(sp)
    assert KEY not in " ".join(sp.last_search)

    offers = _search(sp)
    secrets_ = (KEY, URL, SIG, URL.split("?", 1)[1])
    for item in (FakeResponse(400, {"type": "container_group_update_exception",
                                    "detail": f"command ['bash', '-c', \"u='{URL}'\"] with "
                                              f"key {KEY} rejected"}),
                 TimeoutError(f"timed out sending {URL} with {KEY}"),
                 FakeResponse(503, {"detail": f"bad gateway for {URL}"}),
                 FakeResponse(422, {"detail": f"bad {KEY}"})):
        fake.script["create"] = [item]
        r = _rent(_sp(fake), _of(offers))
        text = " ".join(x for x in (r.error, r.stop_provider) if x)
        assert text and not any(s in text for s in secrets_), (item, text)

    fake.script["list"] = [RuntimeError(f"boom {KEY} {URL}")]
    with pytest.raises(ListingError) as li:
        sp.instances_for_run(RUN, PROJ)
    assert not any(s in str(li.value) for s in secrets_)

    r = _rent(sp, _of(offers, U4090, 2), 2)
    assert r.instance_id is not None
    assert URL in " ".join(fake.groups[_label(2)]["container"]["command"])  # it went there...
    (inst,) = [i for i in sp.instances_for_run(RUN, PROJ) if i.label == _label(2)]
    assert not any(s in repr(inst.raw) for s in secrets_)  # ...and nowhere else
    assert not any(s in repr(sp) or s in str(vars(sp).get("last_search")) for s in secrets_)


def test_settings_from_env_or_file_and_never_in_the_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The key from ``SALAD_API_KEY`` or the file ``SALAD_API_KEY_FILE`` names; ``SALAD_ORG`` and
    ``SALAD_PROJECT`` must be set and be Salad names (they go into every path). Missing or bad
    settings raise here, never at the first call, naming the setting -- never the key."""
    for v in ("SALAD_API_KEY", "SALAD_API_KEY_FILE", "SALAD_ORG", "SALAD_PROJECT"):
        monkeypatch.delenv(v, raising=False)
    fake = FakeSalad()
    with pytest.raises(RuntimeError, match="SALAD_API_KEY"):
        SaladProvider(fake, priority="batch")
    (tmp_path / "k").write_text(KEY + "\n")
    monkeypatch.setenv("SALAD_API_KEY_FILE", str(tmp_path / "k"))
    with pytest.raises(RuntimeError, match="SALAD_ORG"):
        SaladProvider(fake, priority="batch")
    monkeypatch.setenv("SALAD_ORG", ORG)
    with pytest.raises(RuntimeError, match="SALAD_PROJECT"):
        SaladProvider(fake, priority="batch")
    monkeypatch.setenv("SALAD_PROJECT", "../other")
    with pytest.raises(RuntimeError, match="SALAD_PROJECT") as ei:
        SaladProvider(fake, priority="batch")
    assert KEY not in str(ei.value)
    monkeypatch.setenv("SALAD_PROJECT", PROJECT)
    with pytest.raises(ValueError, match="priority"):
        SaladProvider(fake, priority="urgent")
    _search(SaladProvider(fake, priority="batch", sleep=lambda s: None))
    assert fake.calls[-1]["headers"]["Salad-Api-Key"] == KEY
    monkeypatch.setenv("SALAD_API_KEY_FILE", str(tmp_path / "missing"))
    with pytest.raises(RuntimeError) as ei:
        SaladProvider(fake, priority="batch")
    assert KEY not in str(ei.value)
    monkeypatch.setenv("SALAD_API_KEY", "salad-FROMENV")
    _search(SaladProvider(fake, priority="batch", sleep=lambda s: None))
    assert fake.calls[-1]["headers"]["Salad-Api-Key"] == "salad-FROMENV"


def test_conftest_refuses_a_real_salad_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """R10: outside ``live_cloud`` no test can build a real Salad HTTP session -- directly, or
    through the provider factory."""
    monkeypatch.setenv("SALAD_API_KEY", KEY)
    monkeypatch.setenv("SALAD_ORG", ORG)
    monkeypatch.setenv("SALAD_PROJECT", PROJECT)
    with pytest.raises(AssertionError, match="Salad"):
        SaladProvider(priority="batch")
    with pytest.raises(AssertionError, match="Salad"):
        build_providers(["salad"], salad_priority="batch")
    with pytest.raises(AssertionError, match="Salad"):
        salad_mod._new_session()


def test_build_providers_makes_a_bounded_salad(monkeypatch: pytest.MonkeyPatch) -> None:
    """``build_providers`` knows Salad: the loop's client, every call bounded, at the run's
    priority, with the provisional traits (billing tail = 900 s stop-to-billing-end + the
    watcher's 960 s reaction; G1 re-measures)."""
    fake = FakeSalad()
    monkeypatch.setattr(salad_mod, "_new_session", lambda: fake)
    monkeypatch.setenv("SALAD_API_KEY", KEY)
    monkeypatch.setenv("SALAD_ORG", ORG)
    monkeypatch.setenv("SALAD_PROJECT", PROJECT)
    sp = build_providers(["salad"], salad_priority="medium")["salad"]
    assert isinstance(sp, SaladProvider) and sp.name == "salad" and sp.priority == "medium"
    assert isinstance(sp._session, BoundedClient)
    assert sp.traits == SALAD_TRAITS
    assert (sp.traits.billing_tail_s, sp.traits.dead_prior, sp.traits.boot_allowance_s,
            sp.traits.min_interval_s, sp.traits.self_stop, sp.traits.lease_s) == (
        1860.0, 0.3, 2700.0, 0.30, "none", None)
    sp.instances_for_run(RUN, PROJ)
    assert fake.calls_to("list")


# ------------------------------------------------------------- the run's Salad scope (R19)


def test_spec_pins_the_salad_scope_and_digests_as_before_without_it() -> None:
    """R19: ``FleetSpec`` carries the run's Salad org and project. At their default (``None``)
    they are left out of ``digest()``, so every spec written before them -- every Vast-only pin
    -- digests as it always did; pinned, they are part of it. They must be Salad names."""
    base = FleetSpec(run_id=RUN, project=PROJ, command="python x.py",
                     tasks=[FleetTask(task_id="t0", overrides=[], seed=0, cycles=1.0)],
                     budget_usd=1.0, mode=FleetMode.fixed, image="img")
    assert (base.salad_org, base.salad_project) == (None, None)
    assert DIGEST_DEFAULTS["salad_org"] is None and DIGEST_DEFAULTS["salad_project"] is None
    canon = base.model_dump(mode="json")
    for name in DIGEST_DEFAULTS:
        del canon[name]
    assert base.digest() == hashlib.sha256(
        json.dumps(canon, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    pinned = base.model_copy(update={"providers": ["salad"], "salad_org": ORG,
                                     "salad_project": PROJECT})
    assert pinned.digest() != base.model_copy(update={"providers": ["salad"]}).digest()
    for bad in ("Bad_Org", "../x", "-x", ""):
        with pytest.raises(ValidationError):
            FleetSpec.model_validate({**base.model_dump(), "salad_org": bad})


def test_scope_is_pinned_to_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """R19: this process's ``SALAD_ORG``/``SALAD_PROJECT`` may agree with the run's pinned pair
    or be unset, never differ -- a wrong project that exists lists whole and empty, and every
    destroy there would read confirmed. No pinned pair, or one that is not Salad names, is a
    refusal too. ``build_providers`` takes the run's pair and checks it before it builds
    anything."""
    for v in ("SALAD_ORG", "SALAD_PROJECT"):
        monkeypatch.delenv(v, raising=False)
    assert scope_refusal(ORG, PROJECT) is None
    for org, project in ((None, None), (ORG, None), (None, PROJECT), ("", PROJECT)):
        why = scope_refusal(org, project)
        assert why is not None and "salad_org" in why and "salad_project" in why, (org, project)
    assert "Salad name" in (scope_refusal("Bad_Org", PROJECT) or "")
    monkeypatch.setenv("SALAD_ORG", ORG)
    monkeypatch.setenv("SALAD_PROJECT", "  ")  # blank is unset
    assert scope_refusal(ORG, PROJECT) is None
    monkeypatch.setenv("SALAD_PROJECT", "other-proj")
    why = scope_refusal(ORG, PROJECT)
    assert why is not None and "SALAD_PROJECT" in why and "other-proj" in why and PROJECT in why
    monkeypatch.setenv("SALAD_PROJECT", PROJECT)
    monkeypatch.setenv("SALAD_ORG", "other-org")
    why = scope_refusal(ORG, PROJECT)
    assert why is not None and "SALAD_ORG" in why and "other-org" in why and ORG in why

    fake = FakeSalad()
    built: list[FakeSalad] = []

    def session() -> FakeSalad:
        built.append(fake)
        return fake

    monkeypatch.setattr(salad_mod, "_new_session", session)
    monkeypatch.setenv("SALAD_API_KEY", KEY)
    with pytest.raises(RuntimeError, match="SALAD_ORG"):
        build_providers(["salad"], salad_priority="batch", salad_org=ORG, salad_project=PROJECT)
    assert built == []
    monkeypatch.delenv("SALAD_ORG")
    monkeypatch.delenv("SALAD_PROJECT")
    sp = build_providers(["salad"], salad_priority="low", salad_org=ORG,
                         salad_project=PROJECT)["salad"]
    assert isinstance(sp, SaladProvider)
    assert (sp.org, sp.project, sp.priority) == (ORG, PROJECT, "low")
    sp.instances_for_run(RUN, PROJ)
    assert fake.calls[-1]["path"] == (
        f"/api/public/organizations/{ORG}/projects/{PROJECT}/containers")


def test_read_path_salad_is_bounded_by_the_rounds_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dead loop's destroy round gets Salad bounded as it gets Vast and RunPod -- every call
    under the round's deadline, requests' own timeout short; past it nothing is sent, a listing
    raises (unreadable, never empty) and a destroy reads ``unknown``."""
    monkeypatch.setattr(fleet_backend, "_SPACING", {})
    fake = FakeSalad()
    monkeypatch.setattr(salad_mod, "_new_session", lambda: fake)
    monkeypatch.setenv("SALAD_API_KEY", KEY)
    fake.add_group(_label(1))
    now = [100.0]
    sp = fleet_backend._salad_fleet(org=ORG, project=PROJECT, priority="batch", deadline=160.0,
                                    clock=lambda: now[0], sleep=lambda s: None)
    assert isinstance(sp._session, BoundedClient) and sp._session._deadline == 160.0
    assert sp._session._bound_s == fleet_backend._SALAD_CALL_BOUND_S
    assert (sp.org, sp.project) == (ORG, PROJECT)
    assert [i.instance_id for i in sp.instances_for_run(RUN, PROJ)] == [f"salad:{_label(1)}"]
    assert fake.calls[-1]["timeout"] == fleet_backend._SALAD_CALL_TIMEOUT_S
    now[0] = 161.0
    n = len(fake.calls)
    with pytest.raises(ListingError, match="deadline"):
        sp.instances_for_run(RUN, PROJ)
    assert sp.destroy(f"salad:{_label(1)}") == "unknown"
    assert len(fake.calls) == n and fake.listed() == [_label(1)]


def test_dead_loop_round_reads_salad_on_its_pinned_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backend's destroy round for a dead loop builds Salad bounded by the round's deadline
    on the run's pinned org and project: it destroys the run's groups there -- only the run's --
    and confirms. Off that scope (no pinned pair, or a ``SALAD_ORG``/``SALAD_PROJECT`` here that
    differs) Salad reads ``unknown`` with the reason -- never confirmed -- and nothing is sent."""
    monkeypatch.setattr(fleet_backend, "_SPACING", {})
    for v in ("SALAD_ORG", "SALAD_PROJECT"):
        monkeypatch.delenv(v, raising=False)
    fake = FakeSalad()
    monkeypatch.setattr(salad_mod, "_new_session", lambda: fake)
    monkeypatch.setenv("SALAD_API_KEY", KEY)
    built: list[dict[str, Any]] = []
    real = fleet_backend._salad_fleet

    def spy(**kw: Any) -> SaladProvider:
        built.append(kw)
        return real(**kw, sleep=lambda s: None)  # politeness waits real time: not here

    monkeypatch.setattr(fleet_backend, "_salad_fleet", spy)
    for name in (_label(1), _label(2), _label(1, OTHER)):
        fake.add_group(name)
    spec = FleetSpec(run_id=RUN, project=PROJ, command="python x.py",
                     tasks=[FleetTask(task_id="t0", overrides=[], seed=0, cycles=1.0)],
                     budget_usd=1.0, mode=FleetMode.fixed, image="img", providers=["salad"],
                     salad_priority="medium", salad_org=ORG, salad_project=PROJECT)
    clock = [1000.0]
    backend = FleetBackend(home=tmp_path / "runs", repo=tmp_path, sleep=lambda s: None,
                           clock=lambda: clock[0])
    verdict, detail = backend._round(RUN, spec)
    assert verdict == "succeeded", detail
    assert fake.listed() == [_label(1, OTHER)]
    assert sorted(detail["outcomes"]) == [f"salad:{_label(1)}", f"salad:{_label(2)}"]
    (kw,) = built
    assert (kw["org"], kw["project"], kw["priority"]) == (ORG, PROJECT, "medium")
    assert kw["deadline"] == 1000.0 + fleet_backend._FINALIZE_BUDGET_S and kw["clock"]() == 1000.0
    assert all(c["timeout"] == fleet_backend._SALAD_CALL_TIMEOUT_S for c in fake.calls)

    fake.add_group(_label(3))
    for update, env, why in (({"salad_org": None, "salad_project": None}, {}, "salad_org"),
                             ({}, {"SALAD_PROJECT": "other-proj"}, "SALAD_PROJECT"),
                             ({}, {"SALAD_ORG": "other-org"}, "SALAD_ORG")):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        n = len(fake.calls)
        verdict, detail = backend._round(RUN, spec.model_copy(update=update))
        assert verdict == "unknown" and detail["remaining"] is None, (why, detail)
        errors = " ".join(detail["errors"])
        assert "Salad" in errors and why in errors, (why, errors)
        assert len(fake.calls) == n and _label(3) in fake.listed()
        for k in env:
            monkeypatch.delenv(k)


# --------------------------------------------------- the loop: the watcher gate (spec 7.4)


def _loop_salad(world: World, *, never: frozenset[str] = frozenset(),
                project: str = PROJECT) -> tuple[FakeSalad, SaladProvider]:
    """A real :class:`SaladProvider` over a :class:`FakeSalad` in ``world`` (its creates start
    simulated workers from the boot script in R2)."""
    fake = FakeSalad(world=world, clock=world.clock)
    fake.never_allocate |= set(never)
    sp = SaladProvider(fake, priority="batch", key=KEY, org=ORG, project=project,
                       clock=world.clock, sleep=lambda s: None,
                       wall=lambda: datetime.fromtimestamp(world.true_wall(), timezone.utc))
    return fake, sp


def _salad_run(root: Path, world: World, **kw: Any) -> JobStore:
    """A fixed run over Vast and Salad (Salad's batch RTX 4090 at $0.16 undercuts Vast's), its
    Salad scope pinned to the fake's org and project; ``kw`` overrides."""
    root.mkdir(parents=True, exist_ok=True)
    fields: dict[str, Any] = {"n_tasks": 4, "machines": 2, "providers": ["vast", "salad"],
                              "salad_org": ORG, "salad_project": PROJECT}
    fields.update(kw)
    store, _ = _setup(root, world, **fields)
    return store


def _run_salad(world: World, store: JobStore, root: Path, sp: SaladProvider, *,
               max_ticks: int, **kw: Any) -> None:
    spec = FleetSpec.model_validate_json(
        (store.job_dir(LOOP_RUN) / SPEC_FILE).read_text())
    providers: dict[str, Any] = {"salad": sp}
    if "vast" in spec.providers:
        providers["vast"] = VastFleet(world, min_interval_s=0.0, sleep=lambda s: None)
    run_loop(LOOP_RUN, home=store.home, repo=root / "repo", providers=providers,
             store=FleetStore(world.r2, LOOP_RUN), clock=world.clock, sleep=world.sleep,
             wall=world.loop_wall, max_ticks=max_ticks, **kw)


def _gate_skips(store: JobStore) -> list[str]:
    return [d["reason"] for d in _decisions(store)
            if d["kind"] == "skip" and "Salad offers" in d["reason"]]


def test_gate_drops_salad_without_a_covering_watcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 7.4: Salad offers are ranked only while a fleet watcher covers the run -- its
    heartbeat fresher than 300 s, in this bucket, watching Salad in the run's pinned org and
    project. Missing, unreadable (not JSON, or the read fails), stale, another bucket, another project, another org or Salad
    not watched: Salad's offers are left out -- of a search's offers, of the cache a tick with
    live machines decides on, and of a hand-off tick's -- with a ``skip`` decision saying why,
    once per cause, not every tick (a stale heartbeat's age grows), while Vast rents as ever
    (here its one offer, so any later rent could only be Salad's). A covering, fresh heartbeat
    lets them through, and a watcher that comes back lets them in again. The heartbeat is read
    once per scheduled tick, never on a hand-off tick."""
    handoffs: list[float] = []
    real = loop_mod.FleetLoop._handoff_tick

    def counted(self: loop_mod.FleetLoop, *a: Any, **kw: Any) -> None:
        handoffs.append(self.clock())
        real(self, *a, **kw)

    monkeypatch.setattr(loop_mod.FleetLoop, "_handoff_tick", counted)

    def doc(**kw: Any) -> Any:
        return lambda now: json.dumps(heartbeat(now, **kw)).encode()

    def r2_down(now: datetime) -> bytes:
        raise RuntimeError("503 Slow Down")

    stale = datetime.fromtimestamp(LOOP_T0, timezone.utc) - timedelta(seconds=400)
    cases: list[tuple[str, Any]] = [
        ("no fleet watcher heartbeat", lambda now: None),
        ("could not be read", r2_down),
        ("unreadable", lambda now: b"{not json"),
        ("400 s old", lambda now: json.dumps(heartbeat(stale)).encode()),  # and older
        ("bucket", doc(bucket="other-bkt")),
        ("other-proj", doc(project="other-proj")),
        ("other-org", doc(org="other-org")),
        ("does not watch Salad", doc(providers=("vast", "runpod"))),
    ]
    for i, (why, make) in enumerate(cases):
        root = tmp_path / f"c{i}"
        world = World(offers=[_offer(1)])
        store = _salad_run(root, world, n_tasks=6)
        fake, sp = _loop_salad(world)
        reads = install_watcher(world, make)
        _run_salad(world, store, root, sp, max_ticks=10)
        assert fake.calls_to("create") == [], why
        assert [m.provider for m in _state(store).machines.values()] == ["vast"], why
        skips = _gate_skips(store)
        assert len(skips) == 1 and why in skips[0], (why, skips)
        assert len(reads) == 10, (why, reads)  # one per scheduled tick
        assert handoffs, why  # ...while hand-off ticks ran between them, reading none
        del handoffs[:]

    # A hand-off tick never rents, but in optimise mode it releases a machine for an upgrade
    # offer: it decides on the last scheduled tick's verdict, so never for a Salad offer the
    # next tick may not rent. The cache keeps Salad's offers meanwhile.
    root = tmp_path / "handoff"
    world = World(offers=[_offer(1)])
    store = _salad_run(root, world, n_tasks=6)
    fake, sp = _loop_salad(world)
    install_watcher(world, lambda now: None)
    loop = loop_mod.FleetLoop(
        LOOP_RUN, home=store.home, repo=root / "repo", store=FleetStore(world.r2, LOOP_RUN),
        providers={"salad": sp, "vast": VastFleet(world, min_interval_s=0.0,
                                                  sleep=lambda s: None)},
        clock=world.clock, sleep=world.sleep, wall=world.loop_wall, memo=None, max_ticks=2)
    loop.run()
    assert loop._offers and any(o.provider == "salad" for o in loop._offers)
    handoff = loop._handoff_offers()
    assert handoff is not None and not any(o.provider == "salad" for o in handoff)

    # covered: Salad rents (its offer is the cheapest); no gate skip; reads only on scheduled
    # ticks while hand-off ticks run between them
    del handoffs[:]
    root = tmp_path / "covered"
    world = World()
    store = _salad_run(root, world, n_tasks=8)
    fake, sp = _loop_salad(world)
    reads = keep_watcher_alive(world)
    _run_salad(world, store, root, sp, max_ticks=12)
    assert fake.calls_to("create")
    assert "salad" in {m.provider for m in _state(store).machines.values()}
    assert _gate_skips(store) == []
    assert handoffs and len(reads) == 12

    # a watcher that comes back: left out while missing, then ranked again (and said so)
    root = tmp_path / "back"
    world = World()
    store = _salad_run(root, world, providers=["salad"])
    fake, sp = _loop_salad(world)
    install_watcher(world, lambda now: None if world.t < 60 else
                    json.dumps(heartbeat(now)).encode())
    _run_salad(world, store, root, sp, max_ticks=4)
    skips = _gate_skips(store)
    assert len(skips) == 2, skips
    assert "no fleet watcher heartbeat" in skips[0] and "ranked again" in skips[1]
    assert fake.calls_to("create")
    first = min(m.rented_at for m in _state(store).machines.values())
    assert first.timestamp() - LOOP_T0 >= 60  # rented only once the watcher was back


def test_fixed_fleet_tops_up_on_salad_past_max_machines_and_takes_the_dearer_runpod(
    tmp_path: Path,
) -> None:
    """Live run ``20261221-172815-265d20`` in the simulated world: a fixed fleet asked for more
    machines than ``max_machines`` (the default 20) over Vast, RunPod and Salad. Vast lists 16
    offers (a real supply limit), RunPod one card dearer than every Vast offer, and Salad, the
    cheapest of all, a few offers a search. The run held 20 for good: Salad's 4 (then its
    per-search cap) + Vast's 16 filled the cap on the first tick, so RunPod's dearer card never
    came up and no later search's fresh Salad copies were rented.

    Each search mints fresh Salad ids (``@<stamp>#1..#k``), so a search's copies are per search,
    never per run: with Salad's estimate at 8 (half of it, 4, on the first search; then half of
    what is left of the cached estimate) the fleet rents RunPod's card on the first tick and
    tops up over later searches until it holds ``--machines``, and never more."""
    machines = 24
    world = World(offers=[_offer(i, 0.20 + 0.01 * i) for i in range(1, 17)], task_s=3000.0)
    store = _salad_run(tmp_path, world, n_tasks=100, machines=machines, budget=40.0,
                       providers=["vast", "runpod", "salad"])
    fake, sp = _loop_salad(world)
    fake.available = {U4090: {"batch": 8, "low": 8, "medium": 8, "high": 8}}
    fake.quota = 50
    keep_watcher_alive(world)
    rp = FakeProvider(world, "runpod", stock=(("RTX 4090", 0.39, 1),))
    run_loop(LOOP_RUN, home=store.home, repo=tmp_path / "repo",
             providers={"vast": VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
                        "runpod": rp, "salad": sp},
             store=FleetStore(world.r2, LOOP_RUN), clock=world.clock, sleep=world.sleep,
             wall=world.loop_wall, max_ticks=24)

    st = _state(store)
    assert len(st.machines) == machines  # every one of --machines, and no more
    assert all(m.ended_at is None for m in st.machines.values())
    by: dict[str, list[str]] = {}
    for m in st.machines.values():
        by.setdefault(m.provider, []).append(str(m.offer_id))
    assert len(by["vast"]) == 16  # all Vast had
    assert len(by["runpod"]) == len(rp.rents) >= 1  # the dearest card, once a search at most
    assert len(by["salad"]) == machines - 16 - len(by["runpod"])
    stamps = Counter(o.split("@")[1].split("#")[0] for o in by["salad"])
    assert len(stamps) >= 2  # topped up over several searches ...
    assert max(stamps.values()) <= 4  # ... at most half the estimate a search
    assert len(fake.calls_to("create")) == len(by["salad"])


def test_salad_fixed_fleet_reaches_its_size_in_one_search(tmp_path: Path) -> None:
    """Live run ``20261221-180908-dacfb4`` in the simulated world: 32 machines on Salad alone,
    Salad's estimate 82 at batch, 46 replicas left. It rented 4 a search, a search every
    ~2 min, and took 14.5 of its 18 minutes to hold 32. Now the first search offers 32 (half
    of 82, within the quota and the cap) and the first tick rents all 32: one availability
    read, 32 creates, every machine rented at the first tick."""
    machines = 32
    world = World(offers=[], task_s=3000.0)
    store = _salad_run(tmp_path, world, n_tasks=100, machines=machines, budget=8.0,
                       providers=["salad"])
    fake, sp = _loop_salad(world)
    fake.available = {U4090: {"batch": 82}}
    fake.quota = 46
    keep_watcher_alive(world)
    _run_salad(world, store, tmp_path, sp, max_ticks=3)
    st = _state(store)
    assert len(st.machines) == machines
    assert len({m.rented_at for m in st.machines.values()}) == 1  # all on the first tick
    assert len(fake.calls_to("create")) == machines
    assert len(fake.calls_to("availability")) == 1


def test_a_rent_on_a_held_class_uploads_no_boot_script(tmp_path: Path) -> None:
    """Review M-2: a class can be held between a search and a rent of one of its offers (the
    offer cache outlives a listing). The loop asks the provider first (``precheck``), so such a
    rent is refused before anything goes anywhere: no boot script in R2, no create, the slice
    released, the refusal recorded."""
    world = World(offers=[], task_s=3000.0)
    store = _salad_run(tmp_path, world, n_tasks=4, machines=2, budget=8.0,
                       providers=["salad"])
    fake, sp = _loop_salad(world)
    fake.available = {U4090: {"batch": 8}}
    keep_watcher_alive(world)
    real_search = sp.search

    def search_then_held(**kw: Any) -> list[Offer]:
        offers = real_search(**kw)
        sp._held[U4090] = (world.clock() + 1e6, 1)  # held between the search and the rent
        return offers

    sp.search = search_then_held  # type: ignore[method-assign]
    _run_salad(world, store, tmp_path, sp, max_ticks=1)
    assert not [k for k in world.s3.blobs if k.endswith("/boot.sh")]
    assert fake.calls_to("create") == []
    st = _state(store)
    assert all(m.instance_id is None for m in st.machines.values())
    refused = [d for d in _decisions(store) if d["kind"] == "rent"]
    assert refused and all("held" in d["reason"] and "nothing created" in d["reason"]
                           for d in refused)


def test_never_allocating_group_is_destroyed_at_boot_allowance_and_not_struck(
    tmp_path: Path,
) -> None:
    """Review Focus 3 in the simulated world: a Salad group whose instance never leaves
    ``allocating`` sends no ready status; the loop destroys it -- stop, then delete -- as a dead
    launch once Salad's 2,700 s boot allowance has passed (not before: Salad's, not the spec's
    1,200 s), and strikes no host: Salad names none, so nothing goes into the dead-host memo."""
    world = World()
    store = _salad_run(tmp_path, world, providers=["salad"], machines=1, n_tasks=2)
    fake, sp = _loop_salad(world, never=frozenset({U4090}))
    keep_watcher_alive(world)
    memo = DeadHostMemo.for_home(store.home)
    struck: list[str] = []
    memo.record = struck.append  # type: ignore[method-assign]
    _run_salad(world, store, tmp_path, sp, max_ticks=100, memo=memo)

    st = _state(store)
    first = st.machines["m01"]
    assert first.provider == "salad" and first.host_id is None and first.ready_at is None
    (destroy,) = [d for d in _decisions(store) if d["kind"] == "destroy" and d["target"] == "m01"]
    assert "dead launch" in destroy["reason"]
    at = datetime.fromisoformat(destroy["at"])
    assert 2700 <= (at - first.rented_at).total_seconds() <= 2700 + 4 * 30
    assert first.ended_at is not None
    assert struck == []
    label = fleet_label(LOOP_RUN, 1, project=LOOP_PROJECT)
    assert label not in fake.listed() and label in fake.used_names
    sent = [fake._route(c["method"], c["path"]) for c in fake.calls
            if c["path"].endswith((f"/containers/{label}", f"/containers/{label}/stop"))]
    assert sent == ["stop", "delete"]


def test_loop_refuses_salad_off_its_pinned_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R19: a run that names Salad must pin its org and project and run on exactly them. No
    pinned pair, a ``SALAD_ORG``/``SALAD_PROJECT`` here that differs, or a Salad client built
    for another project: the loop refuses before anything is listed or rented (R27: ``failed``,
    ``fleet loop never started: ...``, teardown confirmed -- nothing was rented). The same pins
    with agreeing settings start."""
    cases: list[tuple[dict[str, Any], dict[str, str], str | None, str]] = [
        ({"salad_org": None, "salad_project": None}, {}, None, "salad_org"),
        ({}, {"SALAD_ORG": "other-org"}, None, "SALAD_ORG"),
        ({}, {"SALAD_PROJECT": "other-proj"}, None, "SALAD_PROJECT"),
        ({}, {}, "other-proj", "other-proj"),
    ]
    for i, (spec_kw, env, client_project, why) in enumerate(cases):
        for k in ("SALAD_ORG", "SALAD_PROJECT"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        root = tmp_path / f"c{i}"
        world = World()
        store = _salad_run(root, world, **spec_kw)
        fake, sp = _loop_salad(world, project=client_project or PROJECT)
        keep_watcher_alive(world)
        _run_salad(world, store, root, sp, max_ticks=2)
        m = store.read_manifest(LOOP_RUN)
        assert m.status is JobState.failed, why
        assert (m.end_reason or "").startswith(NEVER_STARTED_PREFIX), m.end_reason
        assert why in (m.end_reason or ""), (why, m.end_reason)
        assert m.teardown_status == "succeeded"
        assert fake.calls == [] and world.calls_named("create_instance") == []

    monkeypatch.setenv("SALAD_ORG", ORG)
    monkeypatch.setenv("SALAD_PROJECT", PROJECT)
    root = tmp_path / "ok"
    world = World()
    store = _salad_run(root, world)
    fake, sp = _loop_salad(world)
    keep_watcher_alive(world)
    _run_salad(world, store, root, sp, max_ticks=2)
    assert store.read_manifest(LOOP_RUN).status is JobState.running
    assert fake.calls_to("create")
