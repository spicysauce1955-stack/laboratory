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


def test_records_formula_is_stable() -> None:
    r = oracle.records("g1")
    assert len(r) == 1000 and all(isinstance(x, int) and 0 <= x <= 999 for x in r)
    assert r[:3] == [320, 756, 261]
    assert fixture.records("g1") == r
    assert oracle.expected_value("g1", 3) == 3 * sum(r) == fixture.value("g1", 3)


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
