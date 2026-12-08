"""The acceptance oracle and the fixture's pure parts (no SDK, no cluster)."""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, rel: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


oracle = _load("acc_oracle", "scripts/acceptance/oracle.py")
fixture = _load("acc_fixture", "experiments/example_workload.py")

Ev = tuple[str, dict[str, Any]]


def _ledger(tmp_path: Path, events: list[Ev], torn: bool = False) -> Path:
    """Events as (kind, data); the n-th event is stamped at 2026-01-01T00:00:<n>."""
    lines = []
    for n, (kind, data) in enumerate(events, 1):
        lines.append(json.dumps({"format": 1, "seq": n, "at": f"2026-01-01T00:00:{n:02d}+00:00",
                                 "kind": kind, "data": data}))
    text = "\n".join(lines) + "\n"
    if torn:
        text += '{"format": 1, "seq": 99, "at": "2026-01-01T00:'
    p = tmp_path / "ledger.jsonl"
    p.write_text(text)
    return p


def _claim(key: str, lease: str, worker: str = "w1") -> Ev:
    return "claimed", {"key": key, "worker_id": worker, "lease_id": lease}


def _end(kind: str, key: str, lease: str) -> Ev:
    return kind, {"key": key, "lease_id": lease}


def _expire(key: str, lease: str, worker: str = "w1") -> Ev:
    return "lease_expired", {"key": key, "lease_id": lease, "worker_id": worker}


def _clear(key: str, worker: str = "w1") -> Ev:
    return "fence_cleared", {"key": key, "worker_id": worker}


def _handed_in(key: str, lease: str) -> Ev:
    return "completion_claimed", {"key": key, "lease_id": lease, "checksums": {"v": "00"}}


def _committed_listing(adir: Path, files: dict[str, bytes]) -> Any:
    """What a worker sends ``complete``: the ``files`` of the ``result.json`` the product's own
    commit writes (P2-R20), read back from the committed file."""
    from lab.openshift.workload import results

    (adir / results.STAGING).mkdir(parents=True)
    for name, data in files.items():
        (adir / results.STAGING / name).write_bytes(data)
    results.commit_staging(adir)
    raw = (adir / results.COMMITTED / results.RESULT_JSON).read_bytes()
    return json.loads(raw)["files"]


def test_records_formula_is_stable() -> None:
    r = oracle.records("g1")
    assert len(r) == 1000 and all(isinstance(x, int) and 0 <= x <= 999 for x in r)
    assert r[:3] == [320, 756, 261]
    assert fixture.records("g1") == r
    assert oracle.expected_value("g1", 3) == 3 * sum(r) == fixture.value("g1", 3)


def test_the_fixtures_hold_keeps_attempt_1_running_and_only_attempt_1(
        tmp_path: Path, monkeypatch: Any) -> None:
    """``hold_s`` makes the live kill's target: attempt 1 holds its lease that long (a worker
    pod killed meanwhile always lands mid-item); the re-run does not, and the value is the
    formula's either way."""
    from types import SimpleNamespace

    slept: list[float] = []
    monkeypatch.setenv("LAB_FIXTURE_ITEM_SLEEP_S", "0")
    monkeypatch.setattr(fixture.time, "sleep", slept.append)
    for attempt, want in ((1, [7.5]), (2, [])):
        slept.clear()
        done: list[int] = []
        out = tmp_path / f"a{attempt}"
        out.mkdir()
        item = SimpleNamespace(params={"k": 5, "hold_s": 7.5}, attempt=attempt, group="g9",
                               param_id="p5", group_dir=tmp_path / "g9", output_dir=out,
                               complete=lambda d=done: d.append(1),
                               commit=lambda: None)
        fixture.process(item)
        assert slept == want and done == [1], (attempt, slept)
        value = json.loads((out / "value.json").read_text())["value"]
        assert value == oracle.expected_value("g9", 5)


def test_overlapping_leases_of_one_group(tmp_path: Path) -> None:
    p = _ledger(tmp_path, [
        ("appended", {"items": [["a", "1"], ["a", "2"]]}),
        _claim("a/1", "L1"), _claim("a/2", "L2", "w2"),
        _end("accepted", "a/1", "L1"), _end("accepted", "a/2", "L2"),
    ])
    a = oracle.audit_ledger(p)
    assert a.same_group_overlaps == 1 and a.max_leases_out == 2
    assert a.accepted == {"a/1": 1, "a/2": 1} and a.duplicate_accepts == 0


def test_sequential_claims_do_not_overlap(tmp_path: Path) -> None:
    p = _ledger(tmp_path, [
        _claim("a/1", "L1"), _end("released", "a/1", "L1"),
        _claim("a/1", "L2"), _end("accepted", "a/1", "L2"),
        _claim("a/2", "L3"), _end("attempt_failed", "a/2", "L3"),
        _claim("a/2", "L4"), _end("superseded", "a/2", "L4"),
    ])
    a = oracle.audit_ledger(p)
    assert a.same_group_overlaps == 0 and a.max_leases_out == 1
    assert a.accepted == {"a/1": 2}


def test_three_leases_out(tmp_path: Path) -> None:
    p = _ledger(tmp_path, [_claim("a/1", "L1"), _claim("b/1", "L2"), _claim("c/1", "L3"),
                           _end("accepted", "a/1", "L1"), _claim("d/1", "L4")])
    a = oracle.audit_ledger(p)
    assert a.max_leases_out == 3 and a.same_group_overlaps == 0


def test_duplicate_accepts(tmp_path: Path) -> None:
    p = _ledger(tmp_path, [_claim("a/1", "L1"), _end("accepted", "a/1", "L1"),
                           _end("accepted", "a/1", "L1")])
    assert oracle.audit_ledger(p).duplicate_accepts == 1


def test_expired_lease_fence_keeps_group_occupied(tmp_path: Path) -> None:
    before = [_claim("a/1", "L1"), _expire("a/1", "L1"),
              _claim("a/2", "L2", "w2"), _clear("a/1")]
    after = [_claim("a/1", "L1"), _expire("a/1", "L1"),
             _clear("a/1"), _claim("a/2", "L2", "w2")]
    bad = oracle.audit_ledger(_ledger(tmp_path, before))
    # the expired lease is no longer a lease out, but its group is still occupied
    assert bad.same_group_overlaps == 1 and bad.max_leases_out == 1
    (tmp_path / "x").mkdir()
    assert oracle.audit_ledger(_ledger(tmp_path / "x", after)).same_group_overlaps == 0


def test_accepted_at_expiry_fence(tmp_path: Path) -> None:
    head: list[Ev] = [_claim("a/1", "L1"), _end("accepted", "a/1", "L1"),
                      ("fence_set", {"key": "a/1", "worker_id": "w1"})]
    before = head + [_claim("a/2", "L2", "w2"), _clear("a/1")]
    after = head + [_clear("a/1"), _claim("a/2", "L2", "w2")]
    assert oracle.audit_ledger(_ledger(tmp_path, before)).same_group_overlaps == 1
    (tmp_path / "x").mkdir()
    assert oracle.audit_ledger(_ledger(tmp_path / "x", after)).same_group_overlaps == 0


def test_accepted_at_expiry_fence_in_one_event(tmp_path: Path) -> None:
    # P2-R12: the service writes the accept and its fence as one `accepted` event
    head: list[Ev] = [_claim("a/1", "L1"),
                      ("accepted", {"key": "a/1", "lease_id": "L1", "fence_worker": "w1"})]
    before = head + [_claim("a/2", "L2", "w2"), _clear("a/1")]
    after = head + [_clear("a/1"), _claim("a/2", "L2", "w2")]
    assert oracle.audit_ledger(_ledger(tmp_path, before)).same_group_overlaps == 1
    (tmp_path / "x").mkdir()
    assert oracle.audit_ledger(_ledger(tmp_path / "x", after)).same_group_overlaps == 0


def test_a_lease_stops_counting_toward_the_limit_at_completion_claimed(tmp_path: Path) -> None:
    """P2-R13: a worker whose complete came back ``pending`` claims its next item while the old
    lease waits to be verified. Two workers doing that are two leases out, not four -- the
    count the claim route enforces (``test_a_completed_lease_does_not_count_against_the_limit``
    in ``test_workload_service_running``)."""
    p = _ledger(tmp_path, [
        _claim("a/1", "L1", "w1"), _claim("b/1", "L2", "w2"),
        _handed_in("a/1", "L1"), _claim("c/1", "L3", "w1"),
        _handed_in("b/1", "L2"), _claim("d/1", "L4", "w2"),
        _end("accepted", "a/1", "L1"), _end("accepted", "b/1", "L2"),
        _end("accepted", "c/1", "L3"), _end("accepted", "d/1", "L4"),
    ])
    a = oracle.audit_ledger(p)
    assert a.max_leases_out == 2 and a.same_group_overlaps == 0
    assert a.accepted == {"a/1": 1, "b/1": 1, "c/1": 1, "d/1": 1}


def test_a_handed_in_lease_ending_later_frees_no_second_slot(tmp_path: Path) -> None:
    # verification failed after the hand-in: L1's own end must not take another lease off
    p = _ledger(tmp_path, [
        _claim("a/1", "L1"), _handed_in("a/1", "L1"), _claim("b/1", "L2"),
        _end("attempt_failed", "a/1", "L1"),
        _claim("c/1", "L3", "w2"), _claim("d/1", "L4", "w3"),
    ])
    assert oracle.audit_ledger(p).max_leases_out == 3


def test_activity_after_the_hand_in_counts_as_computing_again(tmp_path: Path) -> None:
    """A hand-in is final only if nothing else happens on its lease before the verdict. The
    review's ledger: four leases out, one handed in, then checkpointed -- its worker is still
    at it -- then a fifth claim: five leases out, and the checkpoint is flagged."""
    p = _ledger(tmp_path, [
        _claim("a/1", "L1", "w1"), _claim("b/1", "L2", "w2"),
        _claim("c/1", "L3", "w3"), _claim("d/1", "L4", "w4"),
        _handed_in("a/1", "L1"),
        ("checkpointed", {"key": "a/1", "lease_id": "L1"}),  # seq 6
        _claim("e/1", "L5", "w5"),
        _end("accepted", "a/1", "L1"),
    ])
    a = oracle.audit_ledger(p)
    assert a.max_leases_out == 5 and a.activity_after_hand_in == (6,)
    # without the checkpoint, the same ledger is four out and nothing flagged
    (tmp_path / "x").mkdir()
    clean = oracle.audit_ledger(_ledger(tmp_path / "x", [
        _claim("a/1", "L1", "w1"), _claim("b/1", "L2", "w2"),
        _claim("c/1", "L3", "w3"), _claim("d/1", "L4", "w4"),
        _handed_in("a/1", "L1"), _claim("e/1", "L5", "w5"), _end("accepted", "a/1", "L1")]))
    assert clean.max_leases_out == 4 and clean.activity_after_hand_in == ()


def test_activity_on_a_lease_still_computing_is_not_flagged(tmp_path: Path) -> None:
    p = _ledger(tmp_path, [
        _claim("a/1", "L1"), ("checkpointed", {"key": "a/1", "lease_id": "L1"}),
        _handed_in("a/1", "L1"), _end("accepted", "a/1", "L1"),
        ("checkpointed", {"key": "a/1", "lease_id": "L1"}),  # after the verdict: not open
    ])
    a = oracle.audit_ledger(p)
    assert a.max_leases_out == 1 and a.activity_after_hand_in == ()


def test_a_dead_workers_lease_counts_until_it_expires(tmp_path: Path) -> None:
    # never handed in: the slot is held until expiry, as the claim route holds it
    p = _ledger(tmp_path, [
        _claim("a/1", "L1"), _claim("b/1", "L2", "w2"), _claim("c/1", "L3", "w3"),
        _expire("a/1", "L1"), _claim("d/1", "L4", "w4"),
    ])
    assert oracle.audit_ledger(p).max_leases_out == 3


def test_completion_claimed_keeps_its_group_occupied(tmp_path: Path) -> None:
    """Only the limit count ends at the hand-in: the item still runs until it is verified, so
    its group is not free for a second item meanwhile."""
    before = [_claim("a/1", "L1"), _handed_in("a/1", "L1"), _claim("a/2", "L2", "w2"),
              _end("accepted", "a/1", "L1")]
    after = [_claim("a/1", "L1"), _handed_in("a/1", "L1"), _end("accepted", "a/1", "L1"),
             _claim("a/2", "L2", "w2")]
    bad = oracle.audit_ledger(_ledger(tmp_path, before))
    assert bad.same_group_overlaps == 1 and bad.max_leases_out == 1
    (tmp_path / "x").mkdir()
    assert oracle.audit_ledger(_ledger(tmp_path / "x", after)).same_group_overlaps == 0


def test_the_occupancy_rule_is_the_models() -> None:
    """The oracle keeps a handed-in item's group occupied because the model does: the item stays
    ``running`` and its group in ``busy_groups`` until verified. If the model ever frees the
    group at ``completion_claimed``, the oracle's occupancy rule must follow it."""
    import tempfile

    from lab.openshift.workload import results
    from lab.openshift.workload.model import ItemState, busy_groups
    from test_workload_model_running import claim, ev, next_key, populated

    st = populated()
    claim(st, "g1/p", "L1")
    with tempfile.TemporaryDirectory() as d:
        listing = _committed_listing(Path(d), {"a": b"b"})
    ev(st, "completion_claimed", key="g1/p", lease_id="L1",
       result_sha256=results.result_digest(listing), files=len(listing))
    assert st.items["g1/p"].state is ItemState.running
    assert busy_groups(st) == {"g1"} and next_key(st) == "g2/p"
    ev(st, "accepted", key="g1/p", lease_id="L1")
    assert busy_groups(st) == set() and next_key(st) == "g1/q"


def test_a_handed_in_attempt_is_never_expired() -> None:
    """Why the limit count may end at the hand-in: from ``completion_claimed`` on, only a
    verdict ends the attempt -- accepted, or failed once verification gives up -- never an
    expiry, whether its worker is alive or gone. If the service ever expires a handed-in
    attempt (``lease_expired``, or an accept at expiry), the oracle's rule must follow it."""
    import tempfile

    from test_workload_service_running import GONE_LONG_AGO, W1, WID, started, view

    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        s, clock, _ = started(root, max_workers=1)
        lease = s.claim(WID, W1, wait_s=0)["item"]["lease_id"]
        # handed in, its result not visible: pending, as on a store that lags
        sums = _committed_listing(root / "scratch", {"r.txt": b"x"})
        assert s.complete(WID, W1, lease, sums)["pending"] is True
        clock.advance(GONE_LONG_AGO)
        assert lease not in s.tick(WID, clock(), [view(W1)]).expire  # silent, alive
        clock.advance(GONE_LONG_AGO)
        assert lease not in s.tick(WID, clock(), [view(W1, gone=True)]).expire  # gone
        events = [json.loads(ln) for ln in
                  (root / "workloads" / WID / "ledger.jsonl").read_text().splitlines()]
    mine = [(e["kind"], e["data"]) for e in events if e["data"].get("lease_id") == lease]
    kinds = [k for k, _ in mine]
    assert kinds[:2] == ["claimed", "completion_claimed"] and len(kinds) == 3
    assert kinds[-1] in ("accepted", "attempt_failed")  # a verdict (here: never verified)
    assert not any(k == "lease_expired" or "fence_worker" in data for k, data in mine)


def test_recovery_includes_an_accept_at_expiry(tmp_path: Path) -> None:
    # one event (P2-R12): claimed at t=1, accepted at expiry at t=4
    p = _ledger(tmp_path, [
        _claim("a/1", "L1"), _claim("b/1", "L2", "w2"), _end("accepted", "b/1", "L2"),
        ("accepted", {"key": "a/1", "lease_id": "L1", "fence_worker": "w1"}),
        _clear("a/1"),
    ])
    assert oracle.audit_ledger(p).recovery_s == [3.0]
    # older ledgers: accepted, then fence_set
    (tmp_path / "x").mkdir()
    q = _ledger(tmp_path / "x", [
        _claim("a/1", "L1"), _claim("b/1", "L2", "w2"), _end("accepted", "b/1", "L2"),
        _end("accepted", "a/1", "L1"), ("fence_set", {"key": "a/1", "worker_id": "w1"}),
        _clear("a/1"),
    ])
    assert oracle.audit_ledger(q).recovery_s == [3.0]


def test_latency_recovery_and_torn_line(tmp_path: Path) -> None:
    p = _ledger(tmp_path, [
        ("appended", {"items": [["a", "1"]]}),  # t=1
        _claim("a/1", "L1"),                    # t=2
        _expire("a/1", "L1"),                   # t=3
        _clear("a/1"),                          # t=4
        _claim("a/1", "L2", "w2"),              # t=5
        _end("accepted", "a/1", "L2"),          # t=6
    ], torn=True)
    a = oracle.audit_ledger(p)
    assert a.queue_latency_s == [1.0]
    assert a.recovery_s == [4.0]  # lost attempt claimed at t=2, next accepted at t=6
    assert a.accepted == {"a/1": 2}


def test_compare() -> None:
    manifest = {"items": [
        {"key": "a/1", "state": "succeeded"}, {"key": "a/2", "state": "succeeded"},
        {"key": "a/3", "state": "failed"}, {"key": "z/9", "state": "succeeded"}]}
    expected = {"a/1": 10, "a/2": 20, "a/3": 30, "a/4": 40}
    got = {"a/1": 10, "a/2": 21, "z/9": 5}
    res = oracle.compare(manifest, expected, lambda k, _v: got.get(k))
    assert res["missing"] == ["a/4"] and res["unexpected"] == ["z/9"]
    assert [w["key"] for w in res["wrong_values"]] == ["a/2"]
    assert res["not_succeeded"] == ["a/3"]
    assert res["counts"]["expected"] == 4 and res["counts"]["manifest"] == 4


def test_oracle_imports_neither_lab_nor_experiments() -> None:
    tree = ast.parse((ROOT / "scripts/acceptance/oracle.py").read_text())
    mods: list[str] = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods += [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            mods.append(n.module or "")
    assert mods and not [m for m in mods if m.split(".")[0] in {"lab", "experiments"}]
