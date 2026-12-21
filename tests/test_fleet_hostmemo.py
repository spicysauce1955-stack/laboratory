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


# -- review round 2 --------------------------------------------------------------------------------

from datetime import timedelta  # noqa: E402

from lab.fleet.decide import Destroy, StopAll, apply_observation  # noqa: E402
from lab.fleet.loop import FleetLoop  # noqa: E402
from lab.placement import MAX_MEMO_KEYS  # noqa: E402
from test_fleet_decide import _obs, _rent, _status  # noqa: E402


def _boot(reads_booting: list[int], ready_at: int):  # type: ignore[no-untyped-def]
    """A machine read booting at ``reads_booting`` (s after rental), first read ready at
    ``ready_at``; the state before and after that ready read."""
    sp = _spec(n_tasks=2, machines=1)
    st = initial_state(sp)
    st, key = _rent(sp, st, _offer(1, 0.5), T0, instance_id=5000)
    for s_ in reads_booting:
        t = T0 + timedelta(seconds=s_)
        st = apply_observation(st, _obs(alive={5000}, statuses={
            key: _status(key, "booting", t, seq=s_)}), sp, t)
    t = T0 + timedelta(seconds=ready_at)
    before = st
    st = apply_observation(st, _obs(alive={5000}, statuses={
        key: _status(key, "idle", t, seq=10_000)}), sp, t)
    return before, st


def _note(tmp_path: Path, before, after, memo=None):  # type: ignore[no-untyped-def]
    loop = FleetLoop.__new__(FleetLoop)
    loop.host_memo = memo if memo is not None else hostmemo.memo_at(tmp_path / "memo.json")
    loop._boots_noted = set()
    loop._status_ok_at, loop._unready_ok_at = {}, {}
    loop.state = after
    loop._note_slow_hosts(before)
    return loop.host_memo


def test_a_boot_slow_only_because_of_a_loop_gap_marks_nothing(tmp_path: Path) -> None:
    """Review round 2, I-1: read booting at 90 s, then the laptop slept 20 min: ready_at says
    1,290 s, but all that is proved is >= 90 s. Nothing is marked."""
    before, after = _boot([30, 60, 90], 90 + 1200)
    memo = _note(tmp_path, before, after)
    assert hostmemo.slow_hosts(memo) == set()


def test_a_boot_slow_by_its_last_booting_read_is_marked(tmp_path: Path) -> None:
    before, after = _boot(list(range(30, 541, 30)), 570)  # booting at 540 s, ready at 570 s
    memo = _note(tmp_path, before, after)
    assert hostmemo.slow_hosts(memo) == {("vast", "10001")}


def test_a_boot_without_a_read_proving_500s_marks_nothing(tmp_path: Path) -> None:
    """Ready at 600 s, but the last read before it (a status outage) was at 60 s."""
    before, after = _boot([30, 60], 600)
    assert hostmemo.slow_hosts(_note(tmp_path, before, after)) == set()


def test_a_restarted_loop_does_not_restamp_a_host_already_marked(tmp_path: Path) -> None:
    """Minor (a): the noted set is per process; a host already marked inside its TTL is not
    stamped again (that would extend its 24 h every restart)."""
    memo = hostmemo.memo_at(tmp_path / "memo.json")
    before, after = _boot(list(range(30, 541, 30)), 570)
    _note(tmp_path, before, after, memo)
    _note(tmp_path, before, after, memo)  # a second process, same state
    assert memo.strikes("vast|slowboot:10001") == 1


def test_optimise_marks_only_break_ties_never_move_a_cheaper_model() -> None:
    """Review round 2, I-2: optimise mode's paths take a model's first offer as its cheapest,
    so a mark there may only break a tie: every RTX 3090 host marked, the 3090s (half the
    price) still open the run exactly as unmarked."""
    spec = _spec(n_tasks=40, mode=FleetMode.optimize, machines=None, max_machines=8,
                 budget_usd=8.0, accelerators=None)
    offers = [_offer(i, 0.20, "RTX 3090") for i in range(1, 5)]
    offers += [_offer(10 + i, 0.40, "RTX 4090") for i in range(1, 5)]
    marked = [dataclasses.replace(o, rank_last="slow") if o.gpu_name == "RTX 3090" else o
              for o in offers]
    plain = [(r.offer.offer_id, r.offer.gpu_name) for r in _rents(spec, offers)]
    got = [(r.offer.offer_id, r.offer.gpu_name) for r in _rents(spec, marked)]
    assert any(g == "RTX 3090" for _, g in plain)
    assert got == plain


def test_dead_launch_whose_status_was_unreadable_strikes_nothing(tmp_path: Path) -> None:
    """Minor (b): a box never seen ready while its status reads failed (a store outage) may
    have come up unseen: no dead-host strike and no slow-host mark. One whose reads worked
    takes both."""
    from lab.fleet.decide import decide as dec

    for failed in (False, True):
        sp = _spec(n_tasks=2, machines=1)
        st = initial_state(sp)
        st, key = _rent(sp, st, _offer(1, 0.5), T0, instance_id=5000)
        t = T0 + timedelta(seconds=sp.boot_allowance_s + 60)
        st = apply_observation(st, _obs(alive={5000}), sp, t)
        destroys = [a for a in dec(sp, st, [], t) if isinstance(a, Destroy)]
        assert destroys and destroys[0].reason.startswith("dead launch") and destroys[0].strike
        loop = FleetLoop.__new__(FleetLoop)
        loop.memo = DeadHostMemo.for_home(tmp_path / str(failed))
        loop.host_memo = hostmemo.memo_at(tmp_path / str(failed) / "host.json")
        loop._rows = {}
        loop._status_failed_keys = {key} if failed else set()
        loop._strike(st.machines[key])
        assert (loop.memo.strikes("vast|machine:10001") == 1) is not failed
        assert (hostmemo.slow_hosts(loop.host_memo) == {("vast", "10001")}) is not failed


def test_budget_exhausted_names_the_cheapest_offer_not_the_first() -> None:
    """Minor (c): with marked offers sorted last, the first eligible offer is not the cheapest."""
    sp = _spec(n_tasks=2, machines=1, budget_usd=0.01)
    cheap = dataclasses.replace(_offer(1, 0.20), rank_last="slow")
    acts = decide(sp, initial_state(sp), [cheap, _offer(2, 0.30)], T0)
    stops = [a for a in acts if isinstance(a, StopAll)]
    assert stops and "budget exhausted" in stops[0].reason and "$0.200/h" in stops[0].reason


def test_one_kind_never_evicts_another(tmp_path: Path) -> None:
    """Minor (f): a burst of 410s cannot push slow-host marks out of the memo."""
    memo = hostmemo.memo_at(tmp_path / "memo.json")
    hostmemo.record_slow_boot(memo, "vast", 1, now_s=1000.0)
    for i in range(MAX_MEMO_KEYS + 20):
        hostmemo.record_gone_offer(memo, "vast", 10_000 + i, now_s=1001.0 + i)
    assert ("vast", "1") in hostmemo.slow_hosts(memo, now_s=1500.0)
    assert len(hostmemo.gone_offers(memo, now_s=1500.0)) == MAX_MEMO_KEYS


def test_a_failed_read_followed_by_a_good_one_spares_no_dead_launch(tmp_path: Path) -> None:
    """Review round 3, M-1: one early transient status-read failure must not spare a real dead
    launch its strike: a later read that did not raise clears it."""
    from lab.fleet.decide import decide as dec

    class _Store:
        def __init__(self) -> None:
            self.fail = True

        def read_status(self, key: str):  # type: ignore[no-untyped-def]
            if self.fail:
                raise RuntimeError("R2 read timed out")
            return None

    sp = _spec(n_tasks=2, machines=1)
    st = initial_state(sp)
    st, key = _rent(sp, st, _offer(1, 0.5), T0, instance_id=5000)
    t = T0 + timedelta(seconds=sp.boot_allowance_s + 60)
    st = apply_observation(st, _obs(alive={5000}), sp, t)
    assert any(isinstance(a, Destroy) and a.strike for a in dec(sp, st, [], t))
    loop = FleetLoop.__new__(FleetLoop)
    import threading
    loop._io_lock = threading.Lock()
    loop._status_read_failures = 0
    loop._status_failed_keys, loop._status_ok_at, loop._unready_ok_at = set(), {}, {}
    loop.now = lambda: t  # type: ignore[method-assign]
    store = _Store()
    loop.fs = store  # type: ignore[assignment]
    loop._read_status(key)  # fails once
    store.fail = False
    loop._read_status(key)  # then reads (no object: the box is not up)
    loop.memo = DeadHostMemo.for_home(tmp_path)
    loop.host_memo = hostmemo.memo_at(tmp_path / "host.json")
    loop._rows = {}
    loop._strike(st.machines[key])
    assert loop.memo.strikes("vast|machine:10001") == 1
    assert hostmemo.slow_hosts(loop.host_memo) == {("vast", "10001")}
