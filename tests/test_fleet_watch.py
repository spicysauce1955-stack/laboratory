"""The fleet watcher (``lab.fleet.watch``), the loop's heartbeat and its fold-in of the watcher's log.

The watcher runs once a minute on its own droplet and ends the billing machines of any fleet run
whose loop has been silent for more than 15 min. It may act only on an instance whose label is a
fleet machine label of a run with a ``spec.json`` in this bucket, only while that run is silent,
and a listing or read it cannot trust is "nothing known this minute", never "gone". The pure
planner (``plan_watch``) is tested on its own; the I/O shell (``watch_once``) on a fake bucket,
fake providers and an injected clock; the loop's side in the simulated world of
``test_fleet_loop`` (a fake Vast account, a fake bucket, simulated workers). Nothing touches real
infrastructure.
"""

from __future__ import annotations

import json
import re
import socket
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import pytest
from fakes.fake_runpod import FakeRunPod
from fakes.fake_vast import FakeVast
from helpers import vast_pace_held
from fakes.fake_s3 import FakeS3
from test_fleet_loop import (
    FOREIGN_ID,
    PROJECT,
    RUN,
    SIBLING_ID,
    T0,
    World,
    _assert_foreign_untouched,
    _decisions,
    _setup,
    _state,
)
from typer.testing import CliRunner

import lab
import lab.fleet.watch as watch
from lab.cli import app
from lab.core import Lab
from lab.fleet.coord import WATCHER_HEARTBEAT_KEY, FleetStore
from lab.fleet.loop import run_loop
from lab.fleet.model import Assignment
from lab.fleet.providers.base import Id, Instance, ListingError
from lab.fleet.providers.runpod import RunPodProvider
from lab.fleet.vast import VastFleet, fleet_label
from lab.fleet.watch import RunView, parse_fleet_label, plan_watch, watch_once
from lab.models import JobState
from lab.storage import R2Store

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
RUN_A = "20261220-100000-aaaaaa"
RUN_B = "20261220-100500-bbbbbb"
SKYPILOT_NAME = "lab-break-hashes-20261217-101010-abc123"
COVERAGE = {"watcher_id": "lab-fleet-watcher-test", "bucket": "bkt", "providers": ["vast"],
            "salad_org": None, "salad_project": None}


def _label(run: str, i: int = 1, project: str = PROJECT) -> str:
    return fleet_label(run, i, project=project)


def _inst(provider: str, iid: Id, label: str, *, bills: bool = True,
          created_at: datetime | None = None) -> Instance:
    return Instance(provider=provider, instance_id=iid, label=label, billed_dph=0.3,
                    host_id=None, state="running" if bills else "EXITED", bills=bills, raw={},
                    created_at=created_at)


def _ago(s: float, at: datetime = NOW) -> datetime:
    return at - timedelta(seconds=s)


# ---------------------------------------------------------------------------------- fakes


class Bucket:
    """A fake bucket whose writes are stamped with :attr:`t` (S3's ``LastModified``)."""

    def __init__(self) -> None:
        self.t = NOW
        self.s3 = FakeS3()
        self.s3.now = lambda: self.t
        self.r2 = R2Store("https://r2.fake.test", "bkt", client=self.s3)
        self.reads: list[str] = []  # every key read (GET or HEAD), in order
        real_get, real_head = self.s3.get_object, self.s3.head_object

        def get_object(Bucket: str, Key: str) -> Any:  # noqa: N803 — boto3's names
            self.reads.append(Key)
            return real_get(Bucket=Bucket, Key=Key)

        def head_object(Bucket: str, Key: str) -> Any:  # noqa: N803
            self.reads.append(Key)
            return real_head(Bucket=Bucket, Key=Key)

        self.s3.get_object = get_object  # type: ignore[method-assign]
        self.s3.head_object = head_object  # type: ignore[method-assign]

    def write(self, key: str, text: str, at: datetime) -> None:
        self.t = at
        self.r2.put_text(key, text)

    def spec(self, run: str, at: datetime) -> None:
        self.write(FleetStore(self.r2, run).spec_key(), json.dumps({"run_id": run}), at)

    def loop_heartbeat(self, run: str, at: datetime) -> None:
        self.write(FleetStore(self.r2, run).loop_heartbeat_key(),
                   json.dumps({"at": at.isoformat(), "run_id": run}), at)

    def assignment(self, run: str, key: str, heartbeat: datetime) -> None:
        a = Assignment(seq=1, action="idle", bundle_url="https://b", command="python x.py",
                       uv_project=".", loop_heartbeat_at=heartbeat,
                       deadline_at=heartbeat + timedelta(hours=1))
        self.write(FleetStore(self.r2, run).assign_key(key), a.model_dump_json(), heartbeat)

    def log_lines(self, run: str) -> list[dict[str, Any]]:
        text = self.r2.get_text(FleetStore(self.r2, run).watcher_log_key()) or ""
        return [json.loads(ln) for ln in text.splitlines()]

    def heartbeat(self) -> dict[str, Any]:
        return json.loads(self.r2.get_text(WATCHER_HEARTBEAT_KEY) or "null")


class Listed:
    """A provider as the watcher uses it: one account-wide listing of fleet-shaped labels and a
    destroy by id. ``outcomes``: what a destroy of an id answers (an exception is raised); a
    confirmed destroy takes the instance off the listing. ``on_call`` runs before every call
    (a test's clock)."""

    def __init__(self, name: str, instances: list[Instance], *,
                 outcomes: dict[Id, Any] | None = None, list_error: Exception | None = None,
                 on_call: Callable[[str], None] | None = None) -> None:
        self.name = name
        self.instances = list(instances)
        self.outcomes = dict(outcomes or {})
        self.list_error = list_error
        self.on_call = on_call
        self.listings = 0
        self.destroys: list[Id] = []

    def fleet_instances(self) -> list[Instance]:
        if self.on_call:
            self.on_call("list")
        self.listings += 1
        if self.list_error is not None:
            raise self.list_error
        return list(self.instances)

    def destroy(self, instance_id: Id) -> Literal["confirmed", "failed", "unknown"]:
        if self.on_call:
            self.on_call("destroy")
        self.destroys.append(instance_id)
        out = self.outcomes.get(instance_id, "confirmed")
        if isinstance(out, BaseException):
            raise out
        if out == "confirmed":
            self.instances = [i for i in self.instances if i.instance_id != instance_id]
        return out  # type: ignore[no-any-return]

    def instances_for_run(self, run_id: str, project: str) -> list[Instance]:
        raise AssertionError("the watcher lists once per provider, never per run")


def _watch(bucket: Bucket, providers: dict[str, Any], *, at: datetime = NOW,
           coverage: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    return watch_once(bucket.r2, providers, now=lambda: at,
                      coverage=dict(coverage if coverage is not None else COVERAGE), **kw)


# ---------------------------------------------------------------------------------- the plan


def test_acts_only_after_15_min() -> None:
    """A heartbeat 899 s old is a live loop: nothing. 901 s: the run's billing instances are
    destroyed -- on every provider -- and nothing else."""
    vast = _inst("vast", 101, _label(RUN_A, 1))
    pod = _inst("runpod", "runpod:abc", _label(RUN_A, 2))
    other = _inst("vast", 102, _label(RUN_B, 1))
    for age, acts in ((899.0, False), (901.0, True)):
        runs = {
            RUN_A: RunView(RUN_A, spec_exists=True, heartbeat_at=_ago(age),
                           spec_written_at=_ago(7200)),
            RUN_B: RunView(RUN_B, spec_exists=True, heartbeat_at=_ago(30),
                           spec_written_at=_ago(7200)),
        }
        plan = plan_watch(NOW, runs, [vast, pod, other])
        assert plan.destroy == ([vast, pod] if acts else []), age
        assert plan.unattributed == []

    # ... and the shell does the same from what the bucket holds
    for age, acts in ((899.0, False), (901.0, True)):
        b = Bucket()
        b.spec(RUN_A, _ago(7200))
        b.loop_heartbeat(RUN_A, _ago(age))
        p = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))])
        out = _watch(b, {"vast": p})
        assert p.destroys == ([101] if acts else []), age
        assert [d["instance_id"] for d in out["destroyed"]] == p.destroys


def test_missing_heartbeat_with_old_spec_is_silent() -> None:
    """No heartbeat object: the loop writes one before its first rent, so a run with listed
    machines and none is silent only once its ``spec.json`` is older than 15 min. A spec whose
    age cannot be told proves nothing."""
    inst = _inst("vast", 101, _label(RUN_A, 1))
    for spec_age, acts in ((899.0, False), (901.0, True)):
        view = RunView(RUN_A, spec_exists=True, heartbeat_at=None, spec_written_at=_ago(spec_age))
        assert plan_watch(NOW, {RUN_A: view}, [inst]).destroy == ([inst] if acts else [])
    unknown_age = RunView(RUN_A, spec_exists=True, heartbeat_at=None, spec_written_at=None)
    assert plan_watch(NOW, {RUN_A: unknown_age}, [inst]).destroy == []

    for spec_age, acts in ((899.0, False), (901.0, True)):
        b = Bucket()
        b.spec(RUN_A, _ago(spec_age))
        p = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))])
        _watch(b, {"vast": p})
        assert p.destroys == ([101] if acts else []), spec_age


def test_a_laptop_clock_behind_never_reads_a_live_loop_as_silent() -> None:
    """Final review, minor 4: the loop writes its heartbeat's ``at`` (and its assignments'
    ``loop_heartbeat_at``) by the laptop's clock, the watcher ages it by its own. A laptop
    clock 20 min behind wrote a fresh heartbeat that read 20 min old -- a live run read as
    silent. The watcher now takes the later of that time and the object's ``LastModified`` (the
    store's clock): the live run is left alone, while a truly silent one (both times old) is
    still acted on. The heartbeat's ``LastModified`` is asked (a HEAD) only when the time it
    carries is stale."""
    behind = 1200.0  # the laptop's clock is 20 min slow
    hb_key = FleetStore(Bucket().r2, RUN_A).loop_heartbeat_key()
    for written_ago, acts in ((30.0, False), (1000.0, True)):
        b = Bucket()
        b.spec(RUN_A, _ago(7200))
        b.write(hb_key, json.dumps({"at": _ago(written_ago + behind).isoformat(),
                                    "run_id": RUN_A}), _ago(written_ago))
        b.t = NOW
        p = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))])
        out = _watch(b, {"vast": p})
        assert p.destroys == ([101] if acts else []), written_ago
        assert out["runs"][RUN_A]["heartbeat_at"] == _ago(written_ago).isoformat()
        assert out["runs"][RUN_A]["silent"] is acts

    # the assignments' times: the same rule, from their listing (no extra read)
    for written_ago, acts in ((30.0, False), (1000.0, True)):
        b = Bucket()
        b.spec(RUN_A, _ago(7200))
        b.assignment(RUN_A, "m01", _ago(written_ago + behind))
        b.s3.mtimes[FleetStore(b.r2, RUN_A).assign_key("m01")] = _ago(written_ago)
        b.t = NOW
        p = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))])
        _watch(b, {"vast": p})
        assert p.destroys == ([101] if acts else []), written_ago

    # a fresh heartbeat costs no HEAD of it
    b = Bucket()
    b.spec(RUN_A, _ago(7200))
    b.loop_heartbeat(RUN_A, _ago(30))
    b.t = NOW
    b.reads.clear()
    _watch(b, {"vast": Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))])})
    assert b.reads.count(hb_key) == 1


def test_missing_heartbeat_reads_the_assignments_heartbeat() -> None:
    """Ruling R6: a loop from before the heartbeat object writes none, so with none the
    watcher reads ``loop_heartbeat_at`` off the run's assignments (``machines/*``) -- a fresh one
    is a live loop. It does the same when the heartbeat object is stale (a live loop whose
    heartbeat write failed must not lose its machines), and only for a run with something that
    bills. Every assignment counts, not only the listed machines': a machine just rented has none
    yet, while one the loop still rewrites may already be off the listing."""
    for loop_hb, assign_age, acts in (
        (None, 60.0, False),  # an old-version loop, alive
        (None, 1000.0, True),  # an old-version loop, silent
        (1000.0, 60.0, False),  # a stale heartbeat object, but the loop is writing assignments
        (1000.0, 1000.0, True),
    ):
        for listed_key in ("m02", "m03"):  # m03: just rented, no assignment yet
            b = Bucket()
            b.spec(RUN_A, _ago(7200))
            if loop_hb is not None:
                b.loop_heartbeat(RUN_A, _ago(loop_hb))
            b.assignment(RUN_A, "m01", _ago(5000))  # an old machine's, long gone
            b.assignment(RUN_A, "m02", _ago(assign_age))
            b.t = NOW
            idx = int(listed_key[1:])
            p = Listed("vast", [_inst("vast", 100 + idx, _label(RUN_A, idx))])
            _watch(b, {"vast": p})
            assert p.destroys == ([100 + idx] if acts else []), (loop_hb, assign_age, listed_key)

    # a long run: one listing, then only the newest few assignments are read, newest first
    b = Bucket()
    b.spec(RUN_A, _ago(7200))
    for i in range(1, 21):
        b.assignment(RUN_A, f"m{i:02d}", _ago(5000 - 10 * i))
    b.reads.clear()
    p = Listed("vast", [_inst("vast", 120, _label(RUN_A, 20))])
    out = _watch(b, {"vast": p})
    read = [k.split("/")[-2] for k in b.reads if k.endswith("/assignment.json")]
    assert read == ["m20", "m19", "m18"] and p.destroys == [120]
    assert out["runs"][RUN_A]["heartbeat_at"] == _ago(4800).isoformat()
    # ... but one the listing gives no time for is always read (it may be the newest)
    b.s3.mtimes.pop(FleetStore(b.r2, RUN_A).assign_key("m05"))
    b.reads.clear()
    _watch(b, {"vast": Listed("vast", [_inst("vast", 120, _label(RUN_A, 20))])})
    assert [k.split("/")[-2] for k in b.reads if k.endswith("/assignment.json")] == [
        "m05", "m20", "m19", "m18"]

    # a fresh heartbeat object: no assignment is read
    b = Bucket()
    b.spec(RUN_A, _ago(7200))
    b.loop_heartbeat(RUN_A, _ago(30))
    b.assignment(RUN_A, "m02", _ago(30))
    b.reads.clear()
    _watch(b, {"vast": Listed("vast", [_inst("vast", 102, _label(RUN_A, 2))])})
    assert not [k for k in b.reads if k.endswith("/assignment.json")]

    # nothing that bills: the run is not read at all
    b = Bucket()
    b.spec(RUN_A, _ago(7200))
    b.reads.clear()
    p = Listed("runpod", [_inst("runpod", "runpod:x", _label(RUN_A, 1), bills=False)])
    _watch(b, {"runpod": p})
    assert b.reads == [] and p.destroys == []


def test_never_destroys_a_machine_younger_than_the_silence_window() -> None:
    """Ruling R20: a truly silent loop cannot have rented in the last 15 min, so a billing
    instance the provider says was created less than ``silent_after_s`` ago is never destroyed
    -- reported as ``too_young`` (neither destroyed nor unattributed) -- even when the run reads
    as silent: its heartbeat PUT failed, or the laptop slept between the heartbeat and the
    create. The same instance 901 s after its creation is destroyed. With no creation time the
    watcher acts as before; a creation time in the future reads as young."""
    silent = {RUN_A: RunView(RUN_A, spec_exists=True, heartbeat_at=_ago(3600),
                             spec_written_at=_ago(7200))}

    def plan(*insts: Instance, at: datetime = NOW) -> Any:
        return plan_watch(at, silent, list(insts))

    created = _ago(60)
    young = _inst("vast", 101, _label(RUN_A, 1), created_at=created)
    p = plan(young)
    assert p.destroy == [] and p.too_young == [young] and p.unattributed == []
    assert plan(young, at=created + timedelta(seconds=899)).too_young == [young]
    p = plan(young, at=created + timedelta(seconds=901))
    assert p.destroy == [young] and p.too_young == []
    unknown = _inst("vast", 102, _label(RUN_A, 2))  # created_at None: as before
    assert plan(unknown).destroy == [unknown]
    ahead = _inst("vast", 103, _label(RUN_A, 3), created_at=NOW + timedelta(seconds=30))
    assert plan(ahead).too_young == [ahead]

    # the run's older machines are still ended; a stopped pod goes with them but never alone
    old = _inst("runpod", "runpod:old", _label(RUN_A, 4), created_at=_ago(5000))
    stopped = _inst("runpod", "runpod:st", _label(RUN_A, 5), bills=False, created_at=_ago(30))
    p = plan(young, old, stopped)
    assert p.destroy == [old, stopped] and p.too_young == [young]
    p = plan(young, stopped)
    assert p.destroy == [] and p.too_young == [young]
    # a live loop's young machine is nothing to report
    live = {RUN_A: RunView(RUN_A, spec_exists=True, heartbeat_at=_ago(30),
                           spec_written_at=_ago(7200))}
    assert plan_watch(NOW, live, [young]).too_young == []

    # the pass: left alone and said so; the next minutes act once it is old enough
    b = Bucket()
    b.spec(RUN_A, _ago(7200))
    b.loop_heartbeat(RUN_A, _ago(3600))
    for at, acts in ((NOW, False), (created + timedelta(seconds=899), False),
                     (created + timedelta(seconds=901), True)):
        lst = Listed("vast", [young])
        out = _watch(b, {"vast": lst}, at=at)
        assert lst.destroys == ([101] if acts else []), at
        assert [(r["run_id"], r["instance_id"], r["created_at"]) for r in out["too_young"]] == (
            [] if acts else [(RUN_A, 101, created.isoformat())])
        assert out["unattributed"] == [] and b.heartbeat()["at"] == at.isoformat()


def test_adapters_read_each_instances_creation_time() -> None:
    """Each adapter's :class:`Instance` carries the provider's own creation time (UTC): Vast's
    ``start_date`` (epoch seconds), RunPod's ``createdAt`` and Salad's ``create_time`` (ISO
    8601). Anything unreadable is ``None`` -- "not known", never a made-up time."""
    from fakes.fake_salad import ORG as SALAD_ORG
    from fakes.fake_salad import PROJECT as SALAD_PROJECT
    from fakes.fake_salad import FakeSalad

    from lab.fleet.providers.runpod import instance_from_runpod
    from lab.fleet.providers.salad import SaladProvider
    from lab.fleet.vast import instance_from_vast

    row = {"id": 5, "label": _label(RUN_A, 1), "start_date": 1766232000.25}
    assert instance_from_vast(row).created_at == datetime.fromtimestamp(1766232000.25,
                                                                        timezone.utc)
    for bad in ("soon", "1766232000", True, None, -1, float("nan"), [1]):
        assert instance_from_vast({**row, "start_date": bad}).created_at is None, bad

    fake = FakeRunPod()
    fake.add_pod("p1", _label(RUN_A, 1))
    [pod] = RunPodProvider(fake, key="rp-test-key", sleep=lambda s: None).fleet_instances()
    assert pod.created_at == datetime(2026, 12, 20, 11, 23, 21, tzinfo=timezone.utc)
    pod_row = {"id": "p1abc", "name": _label(RUN_A, 1), "status": "RUNNING"}
    assert instance_from_runpod({**pod_row, "createdAt": "2026-12-20T12:00:00.5+01:00"}
                                ).created_at == datetime(2026, 12, 20, 11, 0, 0, 500000,
                                                         tzinfo=timezone.utc)
    for bad in ("2026-12-20 11:23:21.123 +0000 UTC", "", 7, None):
        assert instance_from_runpod({**pod_row, "createdAt": bad}).created_at is None, bad

    sfake = FakeSalad()
    sfake.add_group(_label(RUN_A, 1))
    sp = SaladProvider(sfake, priority="batch", key="salad-TESTKEY-0123456789abcdef",
                       org=SALAD_ORG, project=SALAD_PROJECT, clock=lambda: 0.0,
                       sleep=lambda s: None, wall=lambda: NOW)
    [group] = sp.fleet_instances()
    assert group.created_at == datetime(2026, 12, 20, 13, 0, tzinfo=timezone.utc)
    sfake.groups[_label(RUN_A, 1)]["create_time"] = "yesterday"
    assert sp.fleet_instances()[0].created_at is None


def test_never_touches_unproven_labels() -> None:
    """A fleet-shaped label with no ``spec.json`` in this bucket is reported (``unattributed``)
    and never destroyed, silent or not; a SkyPilot cluster name is neither -- it is not a fleet
    machine label at all."""
    assert parse_fleet_label(_label(RUN_A, 7)) == (RUN_A, 7)
    assert parse_fleet_label(_label(RUN_A, 12, project="tempotron-capacity")) == (RUN_A, 12)
    for name in (SKYPILOT_NAME, f"{SKYPILOT_NAME}-head", f"{SKYPILOT_NAME}-m1",
                 f"{SKYPILOT_NAME}-mx1", "lab-notebook-m01", f"{_label(RUN_A, 1)}-m02",
                 _label(RUN_A, 1).upper(), f" {_label(RUN_A, 1)}", "", "m01"):
        assert parse_fleet_label(name) is None, name

    foreign = _inst("vast", 201, _label(RUN_B, 1, project="break-hashes"))
    sky = _inst("vast", 202, SKYPILOT_NAME)
    runs = {RUN_B: RunView(RUN_B, spec_exists=False, heartbeat_at=None, spec_written_at=None)}
    plan = plan_watch(NOW, runs, [foreign, sky])
    assert plan.destroy == [] and plan.unattributed == [foreign]

    b = Bucket()  # no spec.json for RUN_B
    p = Listed("vast", [foreign, sky])
    out = _watch(b, {"vast": p})
    assert p.destroys == []
    assert [u["instance_id"] for u in out["unattributed"]] == [201]
    assert not any(k.startswith(f"fleet/{SKYPILOT_NAME}") for k in b.reads)


def test_watcher_ignores_its_own_prefix() -> None:
    """``fleet/_watcher/`` is not a run: no label names it, the watcher never reads under it,
    and the only thing it writes there is its heartbeat."""
    assert parse_fleet_label("lab-laboratory-_watcher-m01") is None
    assert parse_fleet_label("lab-_watcher-m01") is None
    b = Bucket()
    b.write("fleet/_watcher/spec.json", "{}", _ago(7200))
    b.write("fleet/_watcher/loop_heartbeat.json", json.dumps({"at": _ago(7200).isoformat()}),
            _ago(7200))
    p = Listed("vast", [_inst("vast", 301, "lab-laboratory-_watcher-m01"),
                        _inst("vast", 302, "lab-_watcher-m01")])
    before = set(b.s3.blobs)
    out = _watch(b, {"vast": p})
    assert p.destroys == [] and out["unattributed"] == []
    assert not any(k.startswith("fleet/_watcher/") for k in b.reads)
    assert set(b.s3.blobs) - before == {WATCHER_HEARTBEAT_KEY}


def test_stopped_runpod_pod_does_not_trigger_but_is_cleaned() -> None:
    """A stopped (EXITED) RunPod pod bills nothing: alone it never makes a run actionable --
    the run is not even read. When the run is actionable for a pod that bills, its stopped pods
    are terminated too."""
    stopped = _inst("runpod", "runpod:s1", _label(RUN_A, 1), bills=False)
    live = _inst("runpod", "runpod:r2", _label(RUN_A, 2))
    silent = RunView(RUN_A, spec_exists=True, heartbeat_at=_ago(3600), spec_written_at=_ago(7200))
    assert plan_watch(NOW, {RUN_A: silent}, [stopped]).destroy == []
    assert plan_watch(NOW, {RUN_A: silent}, [stopped, live]).destroy == [live, stopped]

    # on the real RunPod adapter over a fake account: what bills goes first
    fake = FakeRunPod()
    fake.add_pod("s1", _label(RUN_A, 1), status="EXITED")
    fake.add_pod("s2", _label(RUN_B, 1), status="EXITED")
    fake.add_pod("r2", _label(RUN_A, 2), status="RUNNING")
    rp = RunPodProvider(fake, key="rp-test-key", sleep=lambda s: None)
    b = Bucket()
    for run in (RUN_A, RUN_B):
        b.spec(run, _ago(7200))
        b.loop_heartbeat(run, _ago(3600))
    b.reads.clear()
    out = _watch(b, {"runpod": rp})
    deleted = [c["path"] for c in fake.calls_to("delete")]
    assert deleted == ["/v2/pods/r2", "/v2/pods/s1"]
    assert sorted(fake.pods) == ["s2"]  # RUN_B: only a stopped pod, never read, never touched
    assert not any(f"fleet/{RUN_B}/" in k for k in b.reads)
    assert [(d["instance_id"], d["outcome"]) for d in out["destroyed"]] == [
        ("runpod:r2", "confirmed"), ("runpod:s1", "confirmed")]


def test_unreadable_r2_or_provider_does_nothing_this_minute() -> None:
    """A provider whose listing is not whole is nothing known on that provider this minute --
    never "gone", and its machines are never destroyed on a guess; the others are watched as
    usual. A run whose ``spec.json``, heartbeat or assignments cannot be read (or reads as
    nonsense) is not acted on this minute. The pass still writes its heartbeat."""
    b = Bucket()
    for run in (RUN_A, RUN_B):
        b.spec(run, _ago(7200))
        b.loop_heartbeat(run, _ago(3600))
    vast = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))],
                  list_error=ListingError("page 2 did not answer"))
    rp = Listed("runpod", [_inst("runpod", "runpod:b1", _label(RUN_B, 1))])
    out = _watch(b, {"vast": vast, "runpod": rp},
                 coverage={**COVERAGE, "providers": ["vast", "runpod"]})
    assert vast.destroys == [] and rp.destroys == ["runpod:b1"]
    assert "page 2 did not answer" in out["unreadable_providers"]["vast"]
    # the heartbeat vouches only for what this pass listed whole: Vast, which it could not
    # list, is configured but not covered
    hb = b.heartbeat()
    assert hb["providers"] == ["runpod"] and hb["configured"] == ["vast", "runpod"]
    assert out["covered"] == ["runpod"]

    # a listing that names another provider's instance, or one with no usable id, is not whole
    for bad in (_inst("runpod", 101, _label(RUN_A, 1)), _inst("vast", True, _label(RUN_A, 1))):
        p = Listed("vast", [bad, _inst("vast", 102, _label(RUN_A, 2))])
        out = _watch(b, {"vast": p})
        assert p.destroys == [] and "vast" in out["unreadable_providers"]

    def failing(what: str, key: str) -> Callable[..., Any]:
        real = getattr(b.s3, what)

        def call(Bucket: str, Key: str) -> Any:  # noqa: N803
            if Key == key:
                raise ConnectionError("R2 did not answer")
            return real(Bucket=Bucket, Key=Key)
        return call

    fs = FleetStore(b.r2, RUN_A)
    for what, key in (("head_object", fs.spec_key()), ("get_object", fs.loop_heartbeat_key())):
        real = getattr(b.s3, what)
        setattr(b.s3, what, failing(what, key))
        p = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))])
        out = _watch(b, {"vast": p})
        assert p.destroys == [], key
        assert "R2 did not answer" in out["unreadable_runs"][RUN_A]
        setattr(b.s3, what, real)

    # nonsense where a time should be: unreadable, never "no heartbeat"
    b.write(fs.loop_heartbeat_key(), "{not json", _ago(3600))
    p = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))])
    out = _watch(b, {"vast": p})
    assert p.destroys == [] and RUN_A in out["unreadable_runs"]
    # an assignment that cannot be read while the heartbeat is missing: nothing proven
    b.s3.blobs.pop(fs.loop_heartbeat_key())
    b.write(fs.assign_key("m01"), "{}", _ago(3600))
    p = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))])
    out = _watch(b, {"vast": p})
    assert p.destroys == [] and RUN_A in out["unreadable_runs"]
    # a spec with no readable time (and no heartbeat): unreadable
    b.s3.blobs.pop(fs.assign_key("m01"))
    b.s3.mtimes.pop(fs.spec_key())
    p = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1))])
    out = _watch(b, {"vast": p})
    assert p.destroys == [] and RUN_A in out["unreadable_runs"]
    assert b.heartbeat()["at"]


def test_a_salad_listing_failure_leaves_salad_uncovered() -> None:
    """Final review, Important 2: the watcher's heartbeat names only the providers its pass
    listed whole. A Salad listing that fails drops ``"salad"`` from ``providers`` (it stays in
    ``configured``), so the loop's Salad gate (``watcher_covers``) reads the run as not
    covered and names why -- no Salad machine is rented under a watcher that could not end it.
    The next pass that lists Salad whole covers it again."""
    from fakes.fake_salad import ORG as SALAD_ORG
    from fakes.fake_salad import PROJECT as SALAD_PROJECT

    from lab.fleet.providers.salad import watcher_covers

    cov = {**COVERAGE, "providers": ["vast", "runpod", "salad"], "salad_org": SALAD_ORG,
           "salad_project": SALAD_PROJECT}
    b = Bucket()
    salad = Listed("salad", [], list_error=ListingError("Salad answered 503"))
    out = _watch(b, {"vast": Listed("vast", []), "runpod": Listed("runpod", []),
                     "salad": salad}, coverage=cov)
    assert "Salad answered 503" in out["unreadable_providers"]["salad"]
    hb = b.heartbeat()
    assert hb["providers"] == ["vast", "runpod"]
    assert hb["configured"] == ["vast", "runpod", "salad"]
    why = watcher_covers(hb, now=NOW, bucket="bkt", salad_org=SALAD_ORG,
                         salad_project=SALAD_PROJECT)
    assert why is not None and "could not list Salad" in why

    salad.list_error = None
    _watch(b, {"vast": Listed("vast", []), "runpod": Listed("runpod", []), "salad": salad},
           coverage=cov)
    hb = b.heartbeat()
    assert hb["providers"] == ["vast", "runpod", "salad"]
    assert watcher_covers(hb, now=NOW, bucket="bkt", salad_org=SALAD_ORG,
                          salad_project=SALAD_PROJECT) is None


def test_destroy_outcomes_are_three_state_and_logged() -> None:
    """Each destroy's outcome is appended to the run's ``watcher_log.jsonl`` as
    ``{at, instance_id, provider, label, outcome}``: ``confirmed``, ``failed`` or ``unknown`` --
    a destroy that raises, or answers anything else, is ``unknown``. Earlier lines are kept."""
    b = Bucket()
    b.spec(RUN_A, _ago(7200))
    b.loop_heartbeat(RUN_A, _ago(3600))
    insts = [_inst("vast", i, _label(RUN_A, i)) for i in (1, 2, 3, 4)]
    p = Listed("vast", insts, outcomes={2: "failed", 3: RuntimeError("boom"), 4: "gone?"})
    _watch(b, {"vast": p})
    lines = b.log_lines(RUN_A)
    assert [(ln["instance_id"], ln["outcome"]) for ln in lines] == [
        (1, "confirmed"), (2, "failed"), (3, "unknown"), (4, "unknown")]
    assert all(set(ln) == {"at", "instance_id", "provider", "label", "outcome"} for ln in lines)
    assert lines[0]["label"] == _label(RUN_A, 1) and lines[0]["provider"] == "vast"
    assert datetime.fromisoformat(lines[0]["at"]) == NOW
    _watch(b, {"vast": p}, at=NOW + timedelta(minutes=1))  # the next minute: tried again
    assert [ln["instance_id"] for ln in b.log_lines(RUN_A)] == [1, 2, 3, 4, 2, 3, 4]


def test_a_pass_starts_nothing_past_its_deadline() -> None:
    """Past its deadline a pass starts no destroy and no read; it still writes its heartbeat
    and what it did. What it left is picked up the next minute."""
    t = [0.0]

    def tick(what: str) -> None:
        t[0] += {"list": 10.0, "destroy": 35.0}[what]

    b = Bucket()
    for run in (RUN_A, RUN_B):
        b.spec(run, _ago(7200))
        b.loop_heartbeat(run, _ago(3600))
    p = Listed("vast", [_inst("vast", 101, _label(RUN_A, 1)), _inst("vast", 201, _label(RUN_B, 1))],
               on_call=tick)
    out = _watch(b, {"vast": p}, clock=lambda: t[0], deadline_s=40.0)
    assert p.destroys == [101]
    assert [d["instance_id"] for d in out["deferred"]] == [201]
    assert out["deadline_passed"] is True
    assert [ln["instance_id"] for ln in b.log_lines(RUN_A)] == [101]
    assert b.heartbeat()["at"]

    # a listing that ends past the deadline: no run is read, nothing destroyed
    t[0] = 0.0
    slow = Listed("vast", [_inst("vast", 201, _label(RUN_B, 1))],
                  on_call=lambda w: t.__setitem__(0, t[0] + 45.0))
    b.reads.clear()
    out = _watch(b, {"vast": slow}, clock=lambda: t[0], deadline_s=40.0)
    assert slow.destroys == [] and b.reads == []
    assert out["unreadable_runs"] and b.heartbeat()


def test_watcher_heartbeat_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ruling R16, the deploy's contract: ``fleet/_watcher/heartbeat.json`` carries ``at`` (ISO
    8601, UTC), ``lab_version`` (the installed lab's) and ``watcher_id`` (``$LAB_FLEET_WATCHER_ID``,
    else the host name) -- and what it covers: the bucket, the providers it holds keys for and the
    Salad org and project."""
    b = Bucket()
    out = _watch(b, {"vast": Listed("vast", [])})
    hb = b.heartbeat()
    at = datetime.fromisoformat(hb["at"].replace("Z", "+00:00"))
    assert at == NOW and at.utcoffset() == timedelta(0)
    assert hb["lab_version"] == lab.__version__
    for k, v in COVERAGE.items():
        assert hb[k] == v
    assert hb["configured"] == COVERAGE["providers"]
    assert out["heartbeat_written"] is True
    # a provider in the coverage that this pass did not list (no client for it) is not covered
    _watch(b, {})
    assert b.heartbeat()["providers"] == [] and b.heartbeat()["configured"] == ["vast"]

    monkeypatch.setenv("LAB_FLEET_WATCHER_ID", "lab-fleet-watcher-20261220-120000")
    assert watch.watcher_id() == "lab-fleet-watcher-20261220-120000"
    monkeypatch.delenv("LAB_FLEET_WATCHER_ID")
    assert watch.watcher_id() == socket.gethostname()


# ------------------------------------------------------------------------ building the pass


def _no_vast_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("VAST_API_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def test_watcher_builds_only_providers_it_holds_keys_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ruling R7: of the providers asked for, only those whose keys are present -- and that can
    be built (here Salad's cannot: conftest refuses a real session) -- are watched; the rest
    are named on stderr, without a secret, and left out of the heartbeat's coverage. Never
    fatal."""
    _no_vast_key(monkeypatch, tmp_path)
    monkeypatch.setenv("RUNPOD_API_KEY", "rp-secret-0123456789abcdef")
    monkeypatch.setenv("SALAD_API_KEY", "salad-secret-0123456789abcdef")
    monkeypatch.setenv("SALAD_ORG", "org")
    monkeypatch.setenv("SALAD_PROJECT", "proj")
    rp = Listed("runpod", [])
    built = watch.build_watch_providers(
        ["vast", "runpod", "salad"], deadline=40.0, clock=lambda: 0.0,
        factories={"runpod": lambda: rp})
    assert built == {"runpod": rp}
    err = capsys.readouterr().err
    assert "Vast" in err and "Salad" in err
    assert "secret" not in err
    cov = watch.coverage_for("bkt", built)
    assert cov["providers"] == ["runpod"] and cov["bucket"] == "bkt"
    assert cov["salad_org"] is None and cov["salad_project"] is None

    # a Vast key in the file vastai-sdk reads counts; a RunPod key file that cannot be read
    # leaves RunPod out
    key_file = tmp_path / "xdg" / "vastai" / "vast_api_key"
    key_file.parent.mkdir(parents=True)
    key_file.write_text("vast-secret\n")
    monkeypatch.delenv("RUNPOD_API_KEY")
    monkeypatch.setenv("RUNPOD_API_KEY_FILE", str(tmp_path / "missing"))
    vast = Listed("vast", [])
    built = watch.build_watch_providers(
        ["vast", "runpod"], deadline=40.0, clock=lambda: 0.0,
        factories={"vast": lambda: vast, "runpod": lambda: rp})
    assert built == {"vast": vast}
    assert "RUNPOD_API_KEY_FILE" in capsys.readouterr().err

    # a client that cannot be built is left out, like a missing key
    def broken() -> Any:
        raise ImportError("no vastai-sdk")

    assert watch.build_watch_providers(["vast"], deadline=40.0, clock=lambda: 0.0,
                                       factories={"vast": broken}) == {}
    assert "no vastai-sdk" in capsys.readouterr().err

    with pytest.raises(ValueError, match="unknown provider"):
        watch.build_watch_providers(["vast", "aws"], deadline=40.0, clock=lambda: 0.0)


def test_watcher_clients_are_bounded_by_the_pass_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The real clients are the read path's bounded ones (one attempt a request, every call
    bounded, none started past the pass's deadline): the backend's ``_vast_fleet`` and
    ``_runpod_fleet``, given the pass's deadline and clock."""
    import lab.backends.fleet as fleet_backend

    monkeypatch.setenv("VAST_API_KEY", "x" * 32)
    monkeypatch.setenv("RUNPOD_API_KEY", "y" * 32)
    seen: dict[str, dict[str, Any]] = {}

    def fake(name: str) -> Callable[..., Any]:
        def build(**kw: Any) -> Any:
            seen[name] = kw
            return Listed(name, [])
        return build

    monkeypatch.setattr(fleet_backend, "_vast_fleet", fake("vast"))
    monkeypatch.setattr(fleet_backend, "_runpod_fleet", fake("runpod"))

    def clock() -> float:
        return 1.0

    built = watch.build_watch_providers(["vast", "runpod"], deadline=41.0, clock=clock)
    assert sorted(built) == ["runpod", "vast"]
    assert seen == {"vast": {"deadline": 41.0, "clock": clock},
                    "runpod": {"deadline": 41.0, "clock": clock}}


def test_watcher_salad_client_is_bounded_by_the_pass_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Salad too is built through the read path's bounded builder (``_salad_fleet``), given
    the pass's deadline and clock, on ``SALAD_ORG``/``SALAD_PROJECT`` (the watcher's scope:
    no pinned pair) -- never ``build_providers``' loop client, which has no deadline."""
    import lab.backends.fleet as fleet_backend

    monkeypatch.setenv("SALAD_API_KEY", "z" * 32)
    monkeypatch.setenv("SALAD_ORG", "lab-org")
    monkeypatch.setenv("SALAD_PROJECT", "lab-proj")
    seen: list[dict[str, Any]] = []

    def build(**kw: Any) -> Any:
        seen.append(kw)
        return Listed("salad", [])

    monkeypatch.setattr(fleet_backend, "_salad_fleet", build)

    def clock() -> float:
        return 1.0

    built = watch.build_watch_providers(["salad"], deadline=41.0, clock=clock)
    assert list(built) == ["salad"]
    assert seen == [{"org": None, "project": None, "deadline": 41.0, "clock": clock}]


def test_lab_fleet_watch_once_runs_a_pass(monkeypatch: pytest.MonkeyPatch,
                                          tmp_path: Path) -> None:
    """``Lab.fleet_watch_once`` builds the pass from the environment (bounded R2, the providers
    it holds keys for, its coverage) and runs it; with no R2 it refuses; an unknown provider is
    a ``ValueError``."""
    import lab.backends.fleet as fleet_backend

    _no_vast_key(monkeypatch, tmp_path)
    monkeypatch.setenv("RUNPOD_API_KEY", "rp-secret-0123456789abcdef")
    monkeypatch.setenv("LAB_FLEET_WATCHER_ID", "lab-fleet-watcher-x")
    b = Bucket()
    monkeypatch.setattr(watch, "_watch_r2", lambda hard, clock: b.r2)
    monkeypatch.setattr(fleet_backend, "_runpod_fleet", lambda **kw: Listed("runpod", []))
    out = Lab.fleet_watch_once(["vast", "runpod", "salad"])
    assert out["heartbeat_written"] is True and out["providers"] == ["runpod"]
    hb = b.heartbeat()
    assert hb["providers"] == ["runpod"] and hb["watcher_id"] == "lab-fleet-watcher-x"
    assert hb["bucket"] == "bkt"
    with pytest.raises(ValueError, match="unknown provider"):
        Lab.fleet_watch_once(["vast", "gcp"])
    monkeypatch.setattr(watch, "_watch_r2", lambda hard, clock: None)
    with pytest.raises(RuntimeError, match="R2"):
        Lab.fleet_watch_once(["vast"])


# ---------------------------------------------------------------------------------- the CLI


def test_cli_fleet_watch_reaches_the_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """The exact command line the watcher's systemd unit runs parses and reaches
    ``Lab.fleet_watch_once``; stdout is the pass's JSON alone."""
    seen: list[list[str]] = []

    def fake(providers: list[str]) -> dict[str, Any]:
        seen.append(providers)
        return {"heartbeat_written": True, "destroyed": []}

    monkeypatch.setattr(Lab, "fleet_watch_once", fake)
    res = CliRunner().invoke(
        app, ["fleet", "watch", "--once", "--providers", "vast,runpod,salad"])
    assert res.exit_code == 0, (res.stdout, res.stderr)
    assert seen == [["vast", "runpod", "salad"]]
    assert json.loads(res.stdout) == {"heartbeat_written": True, "destroyed": []}


def test_cli_fleet_watch_needs_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only one pass is in scope: without ``--once`` it is a usage error (exit 2, nothing on
    stdout), and nothing is watched. An unknown provider is a usage error too; a heartbeat that
    could not be written exits 1."""
    calls: list[list[str]] = []

    def fake(providers: list[str]) -> dict[str, Any]:
        calls.append(providers)
        if "aws" in providers:
            raise ValueError("unknown provider 'aws'")
        return {"heartbeat_written": False}

    monkeypatch.setattr(Lab, "fleet_watch_once", fake)
    runner = CliRunner()
    res = runner.invoke(app, ["fleet", "watch", "--providers", "vast"])
    # Under GitHub Actions rich colours the usage panel, and the ANSI codes split `--once`.
    assert res.exit_code == 2 and res.stdout == ""
    assert "--once" in re.sub(r"\x1b\[[0-9;]*m", "", res.stderr)
    assert calls == []
    res = runner.invoke(app, ["fleet", "watch", "--once", "--providers", "vast,aws"])
    assert res.exit_code == 2 and res.stdout == "" and "aws" in res.stderr
    res = runner.invoke(app, ["fleet", "watch", "--once", "--providers", "vast"])
    assert res.exit_code == 1 and json.loads(res.stdout) == {"heartbeat_written": False}


def test_cli_fleet_watch_refusal_is_only_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass that cannot run (``WatchRefused``: no R2) exits 1 with its reason on stderr and
    nothing on stdout; any other error is not dressed up as a refusal -- it propagates."""
    def refuse(providers: list[str]) -> dict[str, Any]:
        raise watch.WatchRefused("R2 is not configured")

    def bug(providers: list[str]) -> dict[str, Any]:
        raise RuntimeError("a bug in the pass")

    runner = CliRunner()
    monkeypatch.setattr(Lab, "fleet_watch_once", refuse)
    res = runner.invoke(app, ["fleet", "watch", "--once", "--providers", "vast"])
    assert res.exit_code == 1 and res.stdout == "" and "R2 is not configured" in res.stderr
    monkeypatch.setattr(Lab, "fleet_watch_once", bug)
    res = runner.invoke(app, ["fleet", "watch", "--once", "--providers", "vast"])
    assert isinstance(res.exception, RuntimeError) and "a bug in the pass" in str(res.exception)


# --------------------------------------------------------------------------- the loop's side


def _wall(world: World) -> datetime:
    return datetime.fromtimestamp(world.true_wall(), timezone.utc)


def _heartbeat_key() -> str:
    return f"fleet/{RUN}/loop_heartbeat.json"


def test_heartbeat_written_before_first_rent(tmp_path: Path) -> None:
    """The loop writes ``fleet/<run>/loop_heartbeat.json`` at the start of every scheduled tick,
    so before its first rent: a run with listed machines and no heartbeat is then one whose loop
    died before it ever ticked."""
    world = World()
    store, _ = _setup(tmp_path, world)
    events: list[tuple[str, float]] = []
    real_put = world.s3.put_object

    def put_object(Bucket: str, Key: str, Body: Any) -> None:  # noqa: N803
        if Key == _heartbeat_key():
            events.append(("heartbeat", world.t))
        real_put(Bucket=Bucket, Key=Key, Body=Body)

    world.s3.put_object = put_object  # type: ignore[method-assign]
    world.on_create.append(lambda kw: events.append(("rent", world.t)))
    run_loop(RUN, home=store.home, repo=tmp_path / "repo",
             vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
             store=FleetStore(world.r2, RUN), clock=world.clock, sleep=world.sleep,
             wall=world.loop_wall, max_ticks=4, result_poll_s=None)
    kinds = [k for k, _ in events]
    assert "rent" in kinds and kinds.index("heartbeat") < kinds.index("rent")
    assert kinds.count("heartbeat") == 4  # one a scheduled tick
    hb = json.loads(world.s3.blobs[_heartbeat_key()])
    assert hb["run_id"] == RUN and hb["lab_version"] == lab.__version__
    last = [t for k, t in events if k == "heartbeat"][-1]
    assert datetime.fromisoformat(hb["at"]).timestamp() == pytest.approx(T0 + last)


def _nap_run(tmp_path: Path, *, watcher: bool, stuck: bool) -> tuple[Any, World, list[Any], list[int]]:
    """A Vast-only run whose loop freezes for 20 min of world time (a laptop nap) at t=300 s.
    Its workers' dead-man ends them meanwhile; with ``stuck`` the first one's own DELETE fails,
    so its rental stays listed and billing. With ``watcher`` a watcher pass runs 16 min into the
    nap, on the same fake account and bucket."""
    world = World()
    world.s3.now = lambda: _wall(world)
    store, spec = _setup(tmp_path, world, n_tasks=10, budget=3.0, machines=2)
    fs = FleetStore(world.r2, RUN)
    world.r2.put_text(fs.spec_key(), spec.model_dump_json())  # what the backend ships
    passes: list[dict[str, Any]] = []
    stuck_ids: list[int] = []
    napped: list[bool] = []

    def sleep(s: float) -> None:
        world.sleep(s)
        if napped or world.t < 300.0:
            return
        napped.append(True)
        if stuck:
            w = next(w for _, w in sorted(world.workers.items()) if w.alive)
            stuck_ids.append(w.iid)

            def end(reason: str, w: Any = w) -> None:  # its DELETE failed: still listed
                w.alive, w.end_reason = False, reason

            w.end = end  # type: ignore[method-assign]
        world.sleep(960.0)
        if watcher:
            passes.append(watch_once(
                world.r2, {"vast": VastFleet(world, min_interval_s=0.0, sleep=lambda s: None)},
                now=lambda: _wall(world), coverage=dict(COVERAGE)))
        world.sleep(240.0)

    run_loop(RUN, home=store.home, repo=tmp_path / "repo",
             vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
             store=fs, clock=world.clock, sleep=sleep, wall=world.loop_wall, max_ticks=300)
    assert napped
    return store, world, passes, stuck_ids


def _comparable(store: Any) -> tuple[Any, ...]:
    st = _state(store)
    return (st.model_dump(mode="json"),
            [(d["kind"], d["target"], d["reason"], d["numbers"]) for d in _decisions(store)])


def test_loop_folds_watcher_log_and_carries_on(tmp_path: Path) -> None:
    """Review Focus 4. A laptop nap past 15 min on a Vast-only run: the workers end themselves,
    the watcher's pass finds nothing of the run to destroy (another project's rental and a
    sibling run are reported, never touched), and the loop wakes and carries on exactly as it
    does without a watcher -- ``succeeded``, every machine charged once."""
    store, world, passes, _ = _nap_run(tmp_path / "w", watcher=True, stuck=False)
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    assert m.teardown_status == "succeeded", m.teardown_detail
    [p] = passes
    assert p["destroyed"] == [] and p["deferred"] == []
    assert sorted(u["instance_id"] for u in p["unattributed"]) == [FOREIGN_ID, SIBLING_ID]
    assert world.r2.get_text(FleetStore(world.r2, RUN).watcher_log_key()) is None
    _assert_foreign_untouched(world)
    st = _state(store)
    created = [kw for kw in world.calls_named("create_instance")]
    assert len(st.machines) == len(created) > 2  # it rented again after the nap
    assert len({mr.instance_id for mr in st.machines.values()}) == len(st.machines)
    assert all(mr.ended_at is not None for mr in st.machines.values())
    # ... and exactly what the same nap does with no watcher at all: the same decisions, the
    # same state, the same money
    base, _, _, _ = _nap_run(tmp_path / "b", watcher=False, stuck=False)
    assert _comparable(store) == _comparable(base)
    mb = base.read_manifest(RUN)
    assert m.fleet is not None and mb.fleet is not None
    assert m.fleet.spent_usd == mb.fleet.spent_usd


def test_loop_records_a_machine_the_watcher_destroyed(tmp_path: Path) -> None:
    """The same nap, but one worker's own DELETE fails, so its rental stays listed and billing:
    the watcher destroys it, the loop records it as ``destroyed by the fleet watcher`` (and ends
    it at its first listing without it) and carries on to ``succeeded``."""
    store, world, passes, stuck = _nap_run(tmp_path, watcher=True, stuck=True)
    [iid] = stuck
    [p] = passes
    assert [(d["run_id"], d["instance_id"], d["outcome"]) for d in p["destroyed"]] == [
        (RUN, iid, "confirmed")]
    assert world.calls_named("destroy_instance")[0] == {"id": iid}
    m = store.read_manifest(RUN)
    assert m.status is JobState.succeeded, m.end_reason
    _assert_foreign_untouched(world)
    st = _state(store)
    [mr] = [mr for mr in st.machines.values() if mr.instance_id == iid]
    assert mr.ended_at is not None and mr.destroy_outcome == "confirmed"
    folds = [d for d in _decisions(store)
             if d["kind"] == "destroy" and d["target"] == mr.key
             and d["reason"].startswith(f"{mr.key} was destroyed by the fleet watcher")]
    assert len(folds) == 1
    assert len(st.machines) > 2  # it rented again


def test_loop_folds_only_confirmed_watcher_lines(tmp_path: Path) -> None:
    """A ``failed`` or ``unknown`` line is left to the loop's own teardown and checks: nothing is
    recorded for it, nor for a ``confirmed`` line that is not exactly one of this run's machines
    (another label, another provider, an id that is ``true``) or is not a line at all -- and
    none of them fails a tick. A ``confirmed`` line is recorded once, however many ticks read
    it."""
    world = World()
    store, _ = _setup(tmp_path, world, n_tasks=10, machines=2)
    fs = FleetStore(world.r2, RUN)
    wrote: list[str] = []

    def line(iid: Any, outcome: str, label: Any = None, provider: str = "vast") -> str:
        return json.dumps({"at": _wall(world).isoformat(), "instance_id": iid,
                           "provider": provider, "outcome": outcome,
                           "label": fleet_label(RUN, 1, project=PROJECT) if label is None
                           else label})

    def sleep(s: float) -> None:
        world.sleep(s)
        iid = next((i["id"] for i in world.ours() if i["label"].endswith("-m01")), None)
        if iid is None:
            return
        if not wrote and world.t >= 200:
            wrote.append("doubtful")
            world.r2.put_text(fs.watcher_log_key(), "\n".join([
                line(iid, "failed"), line(iid, "unknown"), "{not json", "[1, 2]",
                line(iid, "confirmed", label="nodash"), line(iid, "confirmed", label=7),
                line(iid, "confirmed", label=fleet_label(RUN, 2, project=PROJECT)),
                line(iid, "confirmed", label=fleet_label(RUN, 1, project="break-hashes")),
                line(iid, "confirmed", provider="runpod"), line(True, "confirmed"),
                line(str(iid), "confirmed"),
            ]) + "\n")
        elif wrote == ["doubtful"] and world.t >= 400:
            wrote.append("confirmed")
            old = world.r2.get_text(fs.watcher_log_key()) or ""
            world.r2.put_text(fs.watcher_log_key(), old + line(iid, "confirmed") + "\n")
            world.destroy_instance(id=iid)  # what the watcher did

    run_loop(RUN, home=store.home, repo=tmp_path / "repo",
             vast=VastFleet(world, min_interval_s=0.0, sleep=lambda s: None),
             store=fs, clock=world.clock, sleep=sleep, wall=world.loop_wall, max_ticks=300)
    assert wrote == ["doubtful", "confirmed"]
    folds = [d for d in _decisions(store) if "destroyed by the fleet watcher" in d["reason"]]
    assert len(folds) == 1 and folds[0]["reason"].startswith("m01 was")
    # not before the confirmed line was written
    assert datetime.fromisoformat(folds[0]["at"]).timestamp() >= T0 + 400
    assert store.read_manifest(RUN).status is JobState.succeeded


def test_watcher_vast_client_paces_through_the_pace_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task 4 fix round 1 (I1): ``lab fleet watch`` run on this machine lists Vast inside a turn
    of the machine-wide pace file, so it keeps 2 s from the loops here too. (On its own droplet
    the watcher's file is that machine's: nothing paces it against the laptop.)"""
    import time

    import lab.backends.fleet as fleet_backend
    from lab.fleet.vast import PaceFile, vast_pace_path

    held: list[bool] = []

    class _Seen(FakeVast):
        def show_instances_v1(self, params: dict[str, Any]) -> dict[str, Any]:
            held.append(vast_pace_held())
            return super().show_instances_v1(params)

    monkeypatch.setattr(fleet_backend, "_vast_client", lambda: _Seen())
    monkeypatch.setattr(fleet_backend, "_VAST_MIN_INTERVAL_S", 0.0)
    client = watch._default_factories(time.monotonic() + 60, time.monotonic)["vast"]()
    assert isinstance(client.pace, PaceFile) and client.pace.path == vast_pace_path()
    assert client.fleet_instances() == []
    assert held == [True]
