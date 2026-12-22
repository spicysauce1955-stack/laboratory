from __future__ import annotations

import multiprocessing as mp
import re
import time
from pathlib import Path
from typing import Any

import pytest

from lab.backends.skypilot import cluster_name_for
from lab.fleet.providers.base import BootPayload
from lab.fleet.vast import (
    PaceFile,
    VastFleet,
    fleet_label,
    offer_from_vast,
    run_label_re,
    vast_pace_path,
)
from lab.placement import DeadHostMemo, machine_key
from fakes.fake_vast import FakeVast, FakeVastError, FakeVastLegacy

RUN = "20261217-101500-abc123"
OTHER = "20261217-090000-ffffff"
PROJ = "laboratory"


def _o(i: int, **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "id": i, "machine_id": 1000 + i, "gpu_name": "RTX 4090", "num_gpus": 1,
        "dph_total": 0.30, "reliability": 0.99, "cpu_cores_effective": 16.0, "compute_cap": 890,
        "cuda_max_good": 12.9, "disk_space": 200.0, "inet_down_cost": 0.005,
        "geolocation": "US", "dlperf": 50.0,
    }
    d.update(kw)
    return d


def _fleet(fake: Any) -> VastFleet:
    return VastFleet(fake, min_interval_s=0.0, sleep=lambda s: None)


def test_search_applies_filters_and_sorts() -> None:
    fake = FakeVast(offers=[
        _o(1, dph_total=0.5),
        _o(2, dph_total=0.2),
        _o(3, reliability=0.5),
        _o(4, gpu_name="RTX 3090"),
        _o(5, inet_down_cost=0.5),
        _o(6, cuda_max_good=11.8),
        _o(7, num_gpus=2),
        _o(8, disk_space=10.0),
        _o(9, dph_total=0.1, gpu_name="RTX_4090"),
    ])
    got = _fleet(fake).search(gpu_names=["RTX 4090"], disk_gb=30, min_cuda=12.8)
    assert [o.offer_id for o in got] == [9, 2, 1]
    name, kw = fake.calls[0]
    assert name == "search_offers" and kw["storage"] == 30 and kw["order"] == "dph_total"


def _market_rows() -> list[dict[str, Any]]:
    """400 cheap rows of two models, then six dearer models a few rows each."""
    rows = [_o(i, gpu_name="RTX 3060" if i % 2 else "RTX 3070", dph_total=0.03 + i * 1e-5)
            for i in range(1, 401)]
    dear = [("RTX 3090", 0.12), ("RTX 4080", 0.20), ("RTX 4090", 0.35), ("RTX 5090", 0.60),
            ("A100 PCIE", 0.90), ("H100 SXM", 1.80)]
    for j, (gpu, dph) in enumerate(dear):
        rows += [_o(1000 + 10 * j + k, gpu_name=gpu, dph_total=dph + k * 0.01) for k in range(3)]
    return rows


def test_search_one_query_by_default() -> None:
    """Fixed mode's search: the cheapest ``limit`` rows, one query, as before."""
    fake = FakeVast(offers=_market_rows(), honor_search=True)
    got = _fleet(fake).search(gpu_names=None, disk_gb=30)
    assert len(fake.calls) == 1 and len(got) == 300
    assert {o.gpu_name for o in got} == {"RTX 3060", "RTX 3070"}


def test_search_price_bands_reach_past_the_cheapest_rows() -> None:
    """Optimise mode: the 300 cheapest rows are two popular models, so further queries ask for
    the cheapest rows at or above a rising price floor -- the dearest row seen, or twice the last
    floor when higher -- until one returns fewer than ``limit`` rows. Every model is seen."""
    fake = FakeVast(offers=_market_rows(), honor_search=True)
    got = _fleet(fake).search(gpu_names=None, disk_gb=30, price_bands=8)
    assert {o.gpu_name for o in got} == {
        "RTX 3060", "RTX 3070", "RTX 3090", "RTX 4080", "RTX 4090", "RTX 5090", "A100 PCIE",
        "H100 SXM"}
    # the first page and everything from the second floor up, each once: the 100 rows of the
    # two popular models between the first page's top and that floor are not fetched
    assert len({o.offer_id for o in got}) == len(got) == 300 + 18
    assert [o.dph_total for o in got] == sorted(o.dph_total for o in got)
    queries = [kw["query"] for name, kw in fake.calls if name == "search_offers"]
    assert 2 <= len(queries) <= 8
    assert "dph_total>=" not in queries[0]
    floors = [float(re.search(r"dph_total>=([0-9.]+)", q).group(1))  # type: ignore[union-attr]
              for q in queries[1:]]
    # twice the cheapest ($0.03001), above the first page's dearest ($0.033): the dense
    # band of the two popular models is skipped, not paged through 300 rows at a time
    assert floors == sorted(floors) and floors[0] == pytest.approx(0.06, abs=1e-4)
    # the bands stop as soon as one returns fewer than limit rows
    small = FakeVast(offers=_market_rows()[:200], honor_search=True)
    _fleet(small).search(gpu_names=None, disk_gb=30, price_bands=8)
    assert len(small.calls) == 1


def test_search_price_bands_stop_when_the_feed_ignores_the_floor() -> None:
    """A feed that ignores the price floor serves the same rows again: nothing new, so the
    search stops instead of asking up to ``price_bands`` times for nothing."""
    fake = FakeVast(offers=_market_rows())  # ignores query and limit: 418 rows every time
    got = _fleet(fake).search(gpu_names=None, disk_gb=30, price_bands=8, limit=100)
    assert len(fake.calls) == 2 and len(got) == 418


def test_search_band_failure_keeps_what_was_seen() -> None:
    """Offers are advisory (unlike the listing of our rentals): a later band that fails ends the
    banding with the rows already seen; a first query that fails still raises, as before."""
    fake = FakeVast(offers=_market_rows(), honor_search=True)
    orig = fake.search_offers

    def flaky(**kw: Any) -> list[Any]:
        if "dph_total>=" in str(kw.get("query")):
            raise FakeVastError("429 Too Many Requests", 429)
        return orig(**kw)

    fake.search_offers = flaky  # type: ignore[method-assign]
    got = _fleet(fake).search(gpu_names=None, disk_gb=30, price_bands=8)
    assert len(got) == 300 and {o.gpu_name for o in got} == {"RTX 3060", "RTX 3070"}
    fake.raise_on["search_offers"] = FakeVastError("429 Too Many Requests", 429)
    with pytest.raises(FakeVastError):
        _fleet(fake).search(gpu_names=None, disk_gb=30, price_bands=8)


def test_search_bands_stop_at_their_wall_time_cap() -> None:
    """``max_s`` caps the bands by the search's own clock: once that much time has passed, no
    further band is started (the first query always runs)."""
    t = [0.0]

    def clock() -> float:
        return t[0]

    def sleep(s: float) -> None:
        t[0] += s

    fake = FakeVast(offers=_market_rows() + [
        _o(5000 + i, gpu_name="RTX 3090", dph_total=0.06 + i * 1e-5) for i in range(400)],
        honor_search=True)
    fleet = VastFleet(fake, min_interval_s=2.0, clock=clock, sleep=sleep)
    fleet.search(gpu_names=None, disk_gb=30, price_bands=8)
    uncapped = len(fake.calls)
    fake.calls.clear()
    fleet = VastFleet(fake, min_interval_s=2.0, clock=clock, sleep=sleep)
    fleet.search(gpu_names=None, disk_gb=30, price_bands=8, max_s=3.0)
    assert uncapped >= 3 and len(fake.calls) == 2  # t=0 and t=2; at t=4 the cap has passed
    assert "wall-time cap" in fleet.last_search[-2]


def test_search_reports_each_band() -> None:
    """``last_search`` says, per query, its floor, rows, distinct models and price range, why
    the search stopped, and what passed the filters -- the loop logs it."""
    fake = FakeVast(offers=_market_rows(), honor_search=True)
    fleet = _fleet(fake)
    fleet.search(gpu_names=None, disk_gb=30, price_bands=8)
    first, second, why, kept = fleet.last_search
    assert first == "band 1 (cheapest): 300 rows, 2 models, $0.0300-$0.0330/h"
    assert second == "band 2 (>= $0.0600/h): 18 rows, 6 models, $0.1200-$1.8200/h"
    assert why == "stopped: a short page (18 < 300 rows) held everything above its floor"
    assert kept == "kept 318 offers of 8 models after the filters"
    fleet.search(gpu_names=None, disk_gb=30)
    assert fleet.last_search == ["band 1 (cheapest): 300 rows, 2 models, $0.0300-$0.0330/h",
                                 "stopped: one band asked for",
                                 "kept 300 offers of 2 models after the filters"]


def test_search_names_rows_served_below_the_floor() -> None:
    """The bands trust Vast to honour ``dph_total>=floor``. Rows served below it are counted in
    that band's line, so a live run's log is the evidence either way (Task 8 review)."""
    fake = FakeVast(offers=_market_rows(), honor_search=True)
    orig = fake.search_offers

    def leaky(**kw: Any) -> list[Any]:
        rows = orig(**kw)
        if "dph_total>=" in str(kw.get("query")):
            rows = [_o(1, gpu_name="RTX 3060", dph_total=0.03001), *rows]
        return rows

    fake.search_offers = leaky  # type: ignore[method-assign]
    fleet = _fleet(fake)
    fleet.search(gpu_names=None, disk_gb=30, price_bands=8)
    assert fleet.last_search[1] == (
        "band 2 (>= $0.0600/h): 19 rows, 7 models, $0.0300-$1.8200/h, 1 below its floor")


def test_search_skips_struck_machine_ids(tmp_path: Any) -> None:
    memo = DeadHostMemo(tmp_path / "m.json", strikes=1)
    memo.record(machine_key("vast", 1001))
    fake = FakeVast(offers=[_o(1), _o(2)])
    got = _fleet(fake).search(gpu_names=None, disk_gb=30, dead=memo)
    assert [o.offer_id for o in got] == [2]


@pytest.mark.parametrize("bad", [None, "x", {}, {"id": 1}, _o(1, dph_total="abc"),
                                 _o(1, dph_total=None), _o(1, machine_id=None),
                                 _o(1, gpu_name=None), _o(1, reliability=None)])
def test_offer_from_malformed_dict_is_none(bad: Any) -> None:
    assert offer_from_vast(bad) is None


def test_search_ignores_malformed_rows() -> None:
    fake = FakeVast(offers=[{"junk": 1}, None, _o(2)])
    assert [o.offer_id for o in _fleet(fake).search(gpu_names=None, disk_gb=30)] == [2]


def test_rent_success_passes_ruled_kwargs_and_hides_key() -> None:
    fake = FakeVast()
    offer = offer_from_vast(_o(7))
    assert offer is not None
    r = _fleet(fake).rent(offer, label="l", image="img", disk_gb=30,
                          boot=BootPayload(script="x", fetch_url=None))
    assert r.error is None and r.instance_id == 9001
    assert "k" * 64 not in repr(r)
    assert fake.calls[0][1] == {
        "id": 7, "image": "img", "disk": 30, "label": "l", "onstart_cmd": "x",
        "env": {}, "runtype": "ssh", "cancel_unavail": True,
    }


def test_rent_error_dict_is_error_not_id() -> None:
    fake = FakeVast()
    fake.return_on["create_instance"] = {
        "success": False, "error": "invalid_args", "msg": "no_such_ask", "instance_api_key": "s3cr3t"}
    offer = offer_from_vast(_o(7))
    assert offer is not None
    r = _fleet(fake).rent(offer, label="l", image="i", disk_gb=30,
                          boot=BootPayload(script="", fetch_url=None))
    assert r.instance_id is None and r.error and "s3cr3t" not in r.error


def test_rent_exception_redacts_url_query() -> None:
    fake = FakeVast()
    fake.raise_on["create_instance"] = FakeVastError(
        "400 for url: https://console.vast.ai/api/v0/asks/1/?api_key=SECRETKEY123")
    offer = offer_from_vast(_o(7))
    assert offer is not None
    r = _fleet(fake).rent(offer, label="l", image="i", disk_gb=30,
                          boot=BootPayload(script="", fetch_url=None))
    assert r.instance_id is None and r.error and "SECRETKEY123" not in r.error


def test_destroy_raise_is_unknown() -> None:
    fake = FakeVast()
    fake.raise_on["destroy_instance"] = RuntimeError("boom")
    assert _fleet(fake).destroy(1) == "unknown"


def test_destroy_outcomes() -> None:
    fake = FakeVast(instances=[{"id": 5, "label": "x"}])
    f = _fleet(fake)
    assert f.destroy(5) == "confirmed"
    assert f.destroy(5) == "confirmed"  # 404 -> already gone
    fake.return_on["destroy_instance"] = {"success": False, "error": "nope"}
    assert f.destroy(6) == "failed"


@pytest.mark.parametrize("cls", [FakeVast, FakeVastLegacy])
def test_instances_for_run_never_matches_other_projects(cls: type) -> None:
    ours = [f"lab-laboratory-{RUN}-m01", f"lab-laboratory-{RUN}-m12"]
    labels: list[Any] = [
        "lab-break-hashes-20261216-161551-f8f88d-head",
        f"sky-lab-laboratory-{RUN}-x",
        f"lab-laboratory-{OTHER}-m01",
        f"lab-laboratory-{RUN}-m01-extra",
        f"xlab-laboratory-{RUN}-m01",
        None,
        *ours,
    ]
    insts = [{"id": i, "label": lb, "onstart": "SECRET"} for i, lb in enumerate(labels, 1)]
    insts.append({"id": 99})  # no label key at all
    got = _fleet(cls(instances=insts)).instances_for_run(RUN, PROJ)
    assert [g.label for g in got] == ours
    assert all("onstart" not in g.raw for g in got)


def test_label_helpers_match_cluster_name_including_slug_drop() -> None:
    assert fleet_label(RUN, 3, project=PROJ) == f"{cluster_name_for(RUN, project=PROJ)}-m03"
    assert run_label_re(RUN, PROJ).match(fleet_label(RUN, 3, project=PROJ))
    long_run = "20261217-101500-" + "a" * 30  # no budget left for the slug: legacy shape
    assert cluster_name_for(long_run, project=PROJ) == f"lab-{long_run}"
    lab = fleet_label(long_run, 1, project=PROJ)
    assert lab == f"lab-{long_run}-m01" and run_label_re(long_run, PROJ).match(lab)
    assert not run_label_re(RUN, PROJ).match(f"lab-{RUN}-m01")
    assert isinstance(run_label_re(RUN, PROJ), re.Pattern)


def test_calls_are_spaced_min_interval() -> None:
    now = [100.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    fake = FakeVast(offers=[_o(1)])
    f = VastFleet(fake, min_interval_s=2.0, clock=lambda: now[0], sleep=sleep)
    f.search(gpu_names=None, disk_gb=30)
    assert slept == []  # first call is free
    now[0] += 0.5
    f.destroy(1)
    assert slept == [pytest.approx(1.5)]
    now[0] += 5
    f.instances_for_run(RUN, PROJ)
    assert slept == [pytest.approx(1.5)]  # already >= 2s since last


def test_calls_are_spaced_across_every_page_of_a_listing() -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    insts = [{"id": i, "label": f"lab-laboratory-{RUN}-m{i:02d}"} for i in range(1, 6)]
    fake = FakeVast(instances=insts, page_size=2)  # 5 rows -> 3 pages
    f = VastFleet(fake, min_interval_s=2.0, clock=lambda: now[0], sleep=sleep)
    assert len(f.instances_for_run(RUN, PROJ)) == 5
    assert [n for n, _ in fake.calls] == ["show_instances_v1"] * 3
    assert len(slept) == 2 and all(s >= 2.0 for s in slept)


class _StampedVast(FakeVast):
    """A fake whose listing records when each call reached it (the wall clock)."""

    def __init__(self, stamps: list[float], hold_s: float = 0.0) -> None:
        super().__init__()
        self.stamps, self.hold_s = stamps, hold_s

    def show_instances_v1(self, params: dict[str, Any]) -> dict[str, Any]:
        self.stamps.append(time.time())
        time.sleep(self.hold_s)  # a call takes time: the next must wait for its end
        return {"instances": [], "next_token": None}


def _paced_calls(path: str, n: int, hold_s: float, out: Any) -> None:
    stamps: list[float] = []
    try:
        f = VastFleet(_StampedVast(stamps, hold_s), min_interval_s=2.0, pace=PaceFile(Path(path)))
        for _ in range(n):
            f.instances_for_run(RUN, PROJ)
    finally:
        out.put(stamps)


def test_vast_pacing_spans_processes(tmp_path: Path) -> None:
    """Vast's 2 s spacing holds across processes, not just threads: several fleet loops share
    one account (D=64 programme §8b). Two processes, three paced calls each, against one pace
    file: all six calls are at least ``min_interval_s`` apart -- each starts at least 2 s
    after the previous one *ended*, as within a process."""
    ctx = mp.get_context("fork")
    out = ctx.Queue()
    path = tmp_path / "fleet" / "vast_pace.lock"  # its directory is made on first use
    procs = [ctx.Process(target=_paced_calls, args=(str(path), 3, 0.3, out)) for _ in range(2)]
    for p in procs:
        p.start()
    got = [out.get(timeout=60) for _ in procs]
    for p in procs:
        p.join(timeout=30)
        assert p.exitcode == 0
    assert [len(g) for g in got] == [3, 3]
    times = sorted(t for g in got for t in g)
    gaps = [b - a for a, b in zip(times, times[1:])]
    # a call holds the turn while it runs (0.3 s here), so starts are 2.0 s + that apart
    assert all(g >= 2.0 + 0.3 for g in gaps), gaps
    # interleaved: neither process ran all three of its calls first
    first = sorted(got, key=lambda g: g[0])
    assert first[0][-1] > first[1][0]


def test_vast_pacing_survives_a_bad_pace_file(tmp_path: Path) -> None:
    """Pacing is politeness: a pace file that cannot be opened or holds garbage never fails a
    Vast call (in-process spacing still holds), and a last-call time ahead of the clock (it
    stepped back) costs one ``min_interval_s`` wait at most."""
    stamps: list[float] = []
    blocked = tmp_path / "a-dir"
    blocked.mkdir()
    errors: list[str] = []
    f = VastFleet(_StampedVast(stamps), min_interval_s=0.0,
                  pace=PaceFile(blocked, log=errors.append))
    f.instances_for_run(RUN, PROJ)
    f.instances_for_run(RUN, PROJ)
    assert len(stamps) == 2 and len(errors) == 1  # said once, not per call
    garbage = tmp_path / "garbage.lock"
    garbage.write_text("not a time\n")
    slept: list[float] = []
    pace = PaceFile(garbage, sleep=slept.append)
    VastFleet(_StampedVast(stamps), min_interval_s=2.0, pace=pace).instances_for_run(RUN, PROJ)
    assert slept == []  # garbage is no last call
    future = tmp_path / "future.lock"
    future.write_text(f"{time.time() + 3600:.3f}\n")
    pace = PaceFile(future, sleep=slept.append)
    VastFleet(_StampedVast(stamps), min_interval_s=2.0, pace=pace).instances_for_run(RUN, PROJ)
    assert len(slept) == 1 and 0 < slept[0] <= 2.0
    assert float(future.read_text()) <= time.time()  # the call's end, on the real clock


def test_a_failed_pace_write_keeps_the_last_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Review M2: the new time is written over the old one before the rest is cut, so a write
    that fails leaves the last call's time (the next process still waits for it), never an
    empty file that lets it go at once. A longer old file is replaced whole."""
    import os

    path = tmp_path / "pace.lock"
    path.write_text("123.000000\n")
    errors: list[str] = []

    def fail(*a: Any) -> int:
        raise OSError(28, "No space left on device")

    real_pwrite = os.pwrite
    monkeypatch.setattr(os, "pwrite", fail)
    with PaceFile(path, sleep=lambda s: None, log=errors.append).turn(2.0):
        pass
    assert float(path.read_text()) == 123.0 and len(errors) == 1
    monkeypatch.setattr(os, "pwrite", real_pwrite)
    path.write_text("9" * 200)  # garbage longer than a time
    with PaceFile(path, sleep=lambda s: None).turn(2.0):
        pass
    assert 0 < time.time() - float(path.read_text()) < 60


def test_vast_pace_file_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``~/.lab/fleet/vast_pace.lock`` unless ``LAB_FLEET_VAST_PACE_FILE`` names another (blank
    is unset); the loop's Vast client paces through it."""
    import lab.fleet.loop as loop_mod

    monkeypatch.delenv("LAB_FLEET_VAST_PACE_FILE", raising=False)
    assert vast_pace_path() == Path.home() / ".lab" / "fleet" / "vast_pace.lock"
    monkeypatch.setenv("LAB_FLEET_VAST_PACE_FILE", " ")
    assert vast_pace_path() == Path.home() / ".lab" / "fleet" / "vast_pace.lock"
    mine = tmp_path / "pace.lock"
    monkeypatch.setenv("LAB_FLEET_VAST_PACE_FILE", str(mine))
    assert vast_pace_path() == mine
    monkeypatch.setattr(loop_mod, "_loop_vast_client", lambda: FakeVast())
    fleet = loop_mod.loop_vast_fleet()
    assert fleet.pace is not None and fleet.pace.path == mine
    fleet.instances_for_run(RUN, PROJ)
    assert float(mine.read_text()) <= time.time()


def test_prefix_colliding_run_ids_do_not_claim_each_other() -> None:
    run_a = "20261217-101500-abc123"
    run_b = run_a + "9"  # B's id extends A's
    la, lb = f"lab-laboratory-{run_a}-m01", f"lab-laboratory-{run_b}-m01"
    # A's label with extra "-m01"-like tail also must not leak into either run
    insts = [{"id": 1, "label": la}, {"id": 2, "label": lb}]
    f = _fleet(FakeVast(instances=insts))
    assert [i.label for i in f.instances_for_run(run_a, PROJ)] == [la]
    assert [i.label for i in f.instances_for_run(run_b, PROJ)] == [lb]
    # and the other direction: B's label shape built from A plus "-m" digits only
    assert not run_label_re(run_b, PROJ).fullmatch(la)
    assert not run_label_re(run_a, PROJ).fullmatch(lb)


def test_label_with_trailing_newline_is_not_ours() -> None:
    good = f"lab-laboratory-{RUN}-m01"
    insts = [{"id": 1, "label": good + "\n"}, {"id": 2, "label": good}]
    got = _fleet(FakeVast(instances=insts)).instances_for_run(RUN, PROJ)
    assert [g.instance_id for g in got] == [2]
    assert run_label_re(RUN, PROJ).match(good + "\n") is None


# -- R24: the listing fails closed ---------------------------------------------------------------


class _Pages(FakeVast):
    """A v1 listing whose pages come from ``pager(after_token) -> page``."""

    def __init__(self, pager: Any) -> None:
        super().__init__()
        self.pager = pager

    def show_instances_v1(self, params: dict[str, Any]) -> Any:
        self._rec("show_instances_v1", params=params)
        return self.pager(params.get("after_token"))


def test_listing_fails_closed_on_partial_pagination() -> None:
    from lab.fleet.vast import VastListingError

    ours = {"id": 1, "label": f"lab-laboratory-{RUN}-m01"}

    # a token that never ends: refused at the page cap, never the pages read so far
    endless = _Pages(lambda tok: {"instances": [ours], "next_token": str(int(tok or 0) + 1)})
    with pytest.raises(VastListingError):
        _fleet(endless).instances_for_run(RUN, PROJ)

    # a repeated token (e.g. a page parameter the API ignores) would re-read page one forever
    loop = _Pages(lambda tok: {"instances": [ours], "next_token": "same"})
    with pytest.raises(VastListingError):
        _fleet(loop).instances_for_run(RUN, PROJ)

    # pages that are not lists of rows
    for bad in (None, "oops", 42, {"instances": None}, {"instances": "x"}, {"next_token": None},
                {"instances": [ours, "not-a-row"]}):
        with pytest.raises(VastListingError):
            _fleet(_Pages(lambda tok, b=bad: b)).instances_for_run(RUN, PROJ)

    # the legacy listing too
    legacy = FakeVastLegacy()
    legacy.show_instances = lambda: None  # type: ignore[method-assign]
    with pytest.raises(VastListingError):
        _fleet(legacy).instances_for_run(RUN, PROJ)

    # a whole listing over several pages still reads
    insts = [{"id": i, "label": f"lab-laboratory-{RUN}-m{i:02d}"} for i in range(1, 8)]
    whole = FakeVast(instances=insts, page_size=3)
    assert [r.instance_id for r in _fleet(whole).instances_for_run(RUN, PROJ)] == list(
        range(1, 8))


def test_listing_pages_with_the_api_after_token() -> None:
    insts = [{"id": i, "label": f"lab-laboratory-{RUN}-m{i:02d}"} for i in range(1, 6)]
    fake = FakeVast(instances=insts, page_size=2)
    _fleet(fake).instances_for_run(RUN, PROJ)
    sent = [kw["params"] for name, kw in fake.calls if name == "show_instances_v1"]
    assert [p.get("after_token") for p in sent] == [None, "2", "4"]
    assert all("next_token" not in p for p in sent)


# -- R21(b): bandwidth is never billed by surprise -------------------------------------------------


def test_search_filters_bandwidth_cost() -> None:
    fake = FakeVast(offers=[
        _o(1, inet_up_cost=0.005),
        _o(2, inet_up_cost=0.05),
        _o(3, inet_down_cost=0.05),
        _o(4, inet_up_cost=0.02, inet_down_cost=0.02),
        _o(5, inet_up_cost=None),
    ])
    f = _fleet(fake)
    got = f.search(gpu_names=None, disk_gb=30)
    assert sorted(o.offer_id for o in got) == [1, 4, 5]
    q = fake.calls[-1][1]["query"]
    assert "inet_up_cost<=0.02" in q and "inet_down_cost<=0.02" in q
    loose = f.search(gpu_names=None, disk_gb=30, max_inet_up_cost_per_gb=0.1,
                     max_inet_down_cost_per_gb=0.1)
    assert sorted(o.offer_id for o in loose) == [1, 2, 3, 4, 5]
    strict = f.search(gpu_names=None, disk_gb=30, max_inet_up_cost_per_gb=0.001)
    assert [o.offer_id for o in strict] == [5]  # unknown cost is the feed's to filter
    assert got[0].inet_up_cost_per_gb == pytest.approx(0.005)


# -- rent outcomes: a definite refusal vs an unknown outcome ---------------------------------------


@pytest.mark.parametrize("reply,refused", [
    ({"success": False, "error": "invalid_args", "msg": "no_such_ask"}, True),
    (FakeVastError("400 Client Error: Bad Request", 400), True),
    (FakeVastError("429 Too Many Requests", 429), True),
    (FakeVastError("Read timed out."), False),
    (FakeVastError("502 Bad Gateway", 502), False),
    (TimeoutError("Vast create_instance did not answer within 60s"), False),
    ("not a dict", False),
    ({"success": True}, False),
    ({"success": True, "new_contract": "x"}, False),
])
def test_rent_tells_a_refusal_from_an_unknown_outcome(reply: Any, refused: bool) -> None:
    fake = FakeVast()
    if isinstance(reply, BaseException):
        fake.raise_on["create_instance"] = reply
    else:
        fake.return_on["create_instance"] = reply
    offer = offer_from_vast(_o(7))
    assert offer is not None
    r = _fleet(fake).rent(offer, label="l", image="i", disk_gb=30,
                          boot=BootPayload(script="", fetch_url=None))
    assert r.instance_id is None and r.error
    assert r.refused is refused


@pytest.mark.parametrize("reply,status,offer_refused", [
    (FakeVastError("410 Client Error: Gone", 410), 410, True),  # Task 13-live, run 2
    (FakeVastError("400 Client Error: Bad Request", 400), 400, True),
    (FakeVastError("429 Too Many Requests", 429), 429, False),  # a rate limit, not the offer
    ({"success": False, "error": "invalid_args", "msg": "no_such_ask"}, None, False),
    (FakeVastError("502 Bad Gateway", 502), 502, False),
    (FakeVastError("Read timed out."), None, False),
])
def test_rent_result_says_whether_vast_refused_the_offer_itself(
        reply: Any, status: int | None, offer_refused: bool) -> None:
    """Task 14 pre-review: a refusal the run memoises (never rents that offer again) is only an
    HTTP 4xx other than 429. A rate limit created nothing too, but says nothing about the
    offer; a refusal that carries no status is not memoised either (fail open: the worst case
    is one more try)."""
    fake = FakeVast()
    if isinstance(reply, BaseException):
        fake.raise_on["create_instance"] = reply
    else:
        fake.return_on["create_instance"] = reply
    offer = offer_from_vast(_o(7))
    assert offer is not None
    r = _fleet(fake).rent(offer, label="l", image="i", disk_gb=30,
                          boot=BootPayload(script="", fetch_url=None))
    assert r.status == status
    assert r.offer_refused is offer_refused
    assert r.rate_limited is (status == 429)
    assert not r.offer_refused or r.refused  # memoised only what created nothing


def test_vast_gpu_name_spelling() -> None:
    from lab.fleet.vast import vast_gpu_name

    assert vast_gpu_name("RTX_4090") == "RTX 4090"
    assert vast_gpu_name("RTX_4090:1") == "RTX 4090"
    assert vast_gpu_name("RTX4090") == "RTX 4090"
    assert vast_gpu_name("rtx3090") == "rtx 3090"
    assert vast_gpu_name("A100_SXM4") == "A100 SXM4"
    assert vast_gpu_name("H100 SXM") == "H100 SXM"
    assert vast_gpu_name("L40S") == "L40S"
