"""The fleet's cross-run host memo (``lab.fleet.hostmemo``): hosts whose boot was slow and offers
Vast said were gone, remembered user-globally in a ``DeadHostMemo`` with a TTL per kind, and
ranked last when the decision core chooses offers. Advisory like every memo: it orders and never
removes, and a broken memo is ignored."""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from lab.fleet import hostmemo
from lab.fleet.decide import Rent, decide, initial_state
from lab.fleet.model import FleetMode
from lab.placement import DeadHostMemo
from test_fleet_decide import T0, _offer, _spec


def _memo(tmp_path: Path) -> DeadHostMemo:
    return hostmemo.memo_at(tmp_path / "host_memo.json")


def _rents(spec, offers):  # type: ignore[no-untyped-def]
    return [a for a in decide(spec, initial_state(spec), offers, T0) if isinstance(a, Rent)]


# -- the memo: a TTL per kind ---------------------------------------------------------------------


def test_slow_hosts_live_24h_and_gone_offers_30min_whatever_a_record_prunes(
    tmp_path: Path,
) -> None:
    memo = _memo(tmp_path)
    t0 = 1_000_000.0
    hostmemo.record_slow_boot(memo, "vast", 159489, now_s=t0)
    hostmemo.record_gone_offer(memo, "vast", 54090480, now_s=t0)
    assert hostmemo.slow_hosts(memo, now_s=t0 + 60) == {("vast", "159489")}
    assert hostmemo.gone_offers(memo, now_s=t0 + 60) == {("vast", "54090480")}
    assert hostmemo.gone_offers(memo, now_s=t0 + 1801) == set()
    # a record seven hours on prunes with each key's own TTL, not the dead-host 6 h one
    hostmemo.record_slow_boot(memo, "vast", 155117, now_s=t0 + 7 * 3600)
    assert ("vast", "159489") in hostmemo.slow_hosts(memo, now_s=t0 + 7 * 3600)
    assert hostmemo.slow_hosts(memo, now_s=t0 + 24 * 3600 + 1) == {("vast", "155117")}


def test_the_memo_kinds_never_count_as_dead_hosts(tmp_path: Path) -> None:
    """The kinds share the dead-host file's format but not its meaning: two slow boots of one
    host are no dead host to the SkyPilot path's ``dead_keys``."""
    memo = _memo(tmp_path)
    hostmemo.record_slow_boot(memo, "vast", 7, now_s=100.0)
    hostmemo.record_slow_boot(memo, "vast", 7, now_s=200.0)
    assert memo.dead_keys("vast", kind="machine", now_s=300.0) == set()


@pytest.mark.parametrize("content", ["{not json", '{"entries": 5}', '["x"]', ""])
def test_a_broken_memo_reads_as_empty_and_orders_nothing(tmp_path: Path, content: str) -> None:
    path = tmp_path / "host_memo.json"
    path.write_text(content)
    offers = [_offer(1, 0.3), _offer(2, 0.2)]
    assert hostmemo.mark_offers(offers, hostmemo.memo_at(path), now_s=1.0) == offers


def test_an_unwritable_memo_never_raises(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    memo = hostmemo.memo_at(blocker / "sub" / "host_memo.json")  # parent is a file
    hostmemo.record_slow_boot(memo, "vast", 1, now_s=1.0)
    hostmemo.record_gone_offer(memo, "vast", 2, now_s=1.0)


def test_mark_offers_names_why_and_leaves_the_rest_alone(tmp_path: Path) -> None:
    memo = _memo(tmp_path)
    hostmemo.record_slow_boot(memo, "vast", 10_001, now_s=50.0)
    hostmemo.record_gone_offer(memo, "vast", 3, now_s=50.0)
    a, b, c = _offer(1, 0.3), _offer(2, 0.3), _offer(3, 0.3)
    out = hostmemo.mark_offers([a, b, c], memo, now_s=60.0)
    assert out[0].rank_last is not None and "booted slowly" in out[0].rank_last
    assert out[1] is b and out[1].rank_last is None
    assert out[2].rank_last is not None and "gone" in out[2].rank_last
    assert hostmemo.mark_offers([a, b], None, now_s=60.0) == [a, b]  # memo off


def test_switch_and_path_come_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(hostmemo.SWITCH_ENV, "0")
    assert hostmemo.open_memo() is None
    monkeypatch.setenv(hostmemo.SWITCH_ENV, "1")
    monkeypatch.setenv(hostmemo.FILE_ENV, str(tmp_path / "m.json"))
    memo = hostmemo.open_memo()
    assert memo is not None and memo.path == tmp_path / "m.json"


# -- the decision core: ranked last, never refused ------------------------------------------------


def test_a_slow_host_is_ranked_after_an_equal_price_fast_host() -> None:
    spec = _spec(machines=1)
    slow = dataclasses.replace(_offer(1, 0.30), rank_last="its host booted slowly")
    fast = _offer(2, 0.30)
    assert [r.offer.offer_id for r in _rents(spec, [slow, fast])] == [2]
    assert [r.offer.offer_id for r in _rents(spec, [fast, slow])] == [2]


def test_a_marked_offer_is_ranked_last_even_when_cheaper_and_still_taken_when_alone() -> None:
    spec = _spec(machines=2)
    slow = dataclasses.replace(_offer(1, 0.20), rank_last="its host booted slowly")
    fast = _offer(2, 0.30)
    rents = _rents(spec, [slow, fast])
    assert [r.offer.offer_id for r in rents] == [2, 1]  # never refused: second, not dropped
    assert "ranked last" in rents[1].reason and "booted slowly" in rents[1].reason
    assert "ranked last" not in rents[0].reason
    only = _rents(_spec(machines=1), [slow])
    assert [r.offer.offer_id for r in only] == [1]


def test_optimise_mode_takes_the_unmarked_of_two_equal_offers() -> None:
    spec = _spec(mode=FleetMode.optimize, machines=None, max_machines=1)
    slow = dataclasses.replace(_offer(1, 0.30), rank_last="its host booted slowly")
    fast = _offer(2, 0.30)
    assert [r.offer.offer_id for r in _rents(spec, [slow, fast])][:1] == [2]


def test_no_marks_decide_exactly_as_before() -> None:
    """``rank_last=None`` everywhere is the memo absent: decisions byte-identical (the fixed
    and static pins hold the same for whole runs)."""
    spec = _spec(machines=2)
    offers = [_offer(i, p) for i, p in ((1, 0.3), (2, 0.2), (3, 0.3), (4, 0.25))]
    plain = decide(spec, initial_state(spec), offers, T0)
    unmarked = [dataclasses.replace(o, rank_last=None) for o in offers]
    assert decide(spec, initial_state(spec), unmarked, T0) == plain
    assert [r.offer.offer_id for r in plain if isinstance(r, Rent)] == [2, 4]


def test_threshold_is_the_joins_choice() -> None:
    assert hostmemo.SLOW_BOOT_S == 500.0
    assert hostmemo.SLOW_HOST_TTL_S == 24 * 3600.0
    assert hostmemo.GONE_OFFER_TTL_S == 1800.0
    assert json.dumps(hostmemo.KIND_TTL_S, sort_keys=True)  # plain data
