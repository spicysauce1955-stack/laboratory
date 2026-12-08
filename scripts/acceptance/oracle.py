"""Independent oracle for the workload acceptance run.

Deliberately imports nothing from ``lab`` or ``experiments``: it re-derives every expected value
from the group id and ``k`` alone (the documented formula) and audits ``ledger.jsonl`` as plain
JSON lines, so a bug shared with the code under test cannot cancel out.

Group data: record ``i`` of group ``g`` (``i`` in 0..999) is
``int.from_bytes(sha256(f"{g}:{i}").digest()[:4], "big") % 1000``; an item's value is
``sum(x * k for x in records)``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

RECORDS_PER_GROUP = 1000


def records(group: str) -> list[int]:
    return [int.from_bytes(hashlib.sha256(f"{group}:{i}".encode()).digest()[:4], "big") % 1000
            for i in range(RECORDS_PER_GROUP)]


def expected_value(group: str, k: int) -> int:
    return sum(x * k for x in records(group))


class Audit(NamedTuple):
    max_leases_out: int
    same_group_overlaps: int
    duplicate_accepts: int
    accepted: dict[str, int]
    queue_latency_s: list[float]
    recovery_s: list[float]
    #: Seqs of lease activity (a ``checkpointed``, ...) after that lease's ``completion_claimed``
    #: and before its verdict: a worker still working on an item it had handed in.
    activity_after_hand_in: tuple[int, ...] = ()


#: The events that end an attempt's lease (its verdict, or its loss).
LEASE_ENDS = ("accepted", "released", "attempt_failed", "superseded", "lease_expired")


def _read_events(path: Path) -> list[dict[str, Any]]:
    """Every parseable line; a torn *last* line (a crash mid-write) is tolerated."""
    lines = [ln for ln in path.read_text().splitlines() if ln.strip()]
    out: list[dict[str, Any]] = []
    for n, ln in enumerate(lines):
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            if n != len(lines) - 1:
                raise
    return out


def _ts(ev: dict[str, Any]) -> float:
    return datetime.fromisoformat(str(ev["at"]).replace("Z", "+00:00")).timestamp()


def audit_ledger(path: Path) -> Audit:
    """Concurrency and latency facts, computed from the event kinds alone.

    A group is *occupied* from a ``claimed`` until that attempt ends. An attempt that ended in
    ``lease_expired`` -- or was accepted at expiry (``accepted`` naming a ``fence_worker``; older
    ledgers: ``accepted`` then ``fence_set``) -- keeps its group occupied until the matching
    ``fence_cleared``: the worker may still be alive. A ``completion_claimed`` does *not* free
    its group: the item is still running until its result is verified (the model's
    ``busy_groups`` keeps it busy), so a second item of that group in the meantime is an overlap.

    *Leases out* -- the worker limit -- counts a lease from its ``claimed`` until the worker
    stopped computing: its ``completion_claimed`` (the result is handed in, only verification is
    left) or, without one, its lease-ending event (expiry included, so a dead worker's lease
    counts until it expires). That is the limit the claim route enforces (ruling P2-R13): the
    SDK treats a ``pending`` complete as resolved and claims its next item while the old lease
    waits to be verified -- seconds on a store where a result is not visible at once -- and
    counting that lease would report N+1 with N workers computing. The hand-in is final only
    if nothing else happens on the lease before its verdict: any other activity on it (a
    ``checkpointed``) puts it back among the leases out from then on, and its seq is listed in
    ``activity_after_hand_in``.

    *Recovery* is listed for every attempt whose worker was lost -- its lease expired, or its
    committed result was accepted when its lease expired -- as the seconds from that attempt's
    claim to the item's accepted result (the accept itself, for an accept at expiry).

    Reads event kinds, seqs, lease ids, keys and times only -- never checksums or file lists.
    """
    group_of: dict[str, str] = {}
    occupied: dict[str, set[tuple[str, str]]] = {}  # group -> {(key, lease_or_fence_token)}
    computing: dict[str, str] = {}                  # lease_id -> key, until its result is in
    handed_in: set[str] = set()                     # completion_claimed, verdict not yet in
    activity: list[int] = []
    lease_attempt: dict[str, int] = {}
    lease_claimed_at: dict[str, float] = {}
    attempts: dict[str, int] = {}
    appended_at: dict[str, float] = {}
    first_claim: dict[str, float] = {}
    accepted: dict[str, int] = {}
    accept_count: dict[str, int] = {}
    lost_pending: dict[str, list[float]] = {}       # key -> claim times of lost attempts
    last_accept: dict[str, str] = {}                # key -> the lease its last accept named
    accept_at: dict[str, float] = {}                # lease -> when it was accepted
    recovery: list[float] = []
    max_out = overlaps = 0

    def grp(key: str) -> str:
        return group_of.get(key) or key.split("/", 1)[0]

    def fence(key: str, worker: object) -> None:
        nonlocal overlaps
        g = grp(key)
        if any(k != key for k, _ in occupied.get(g, set())):
            overlaps += 1
        occupied.setdefault(g, set()).add((key, "fence:" + str(worker)))

    for ev in _read_events(path):
        kind, d, at = ev["kind"], ev.get("data") or {}, _ts(ev)
        if kind == "appended":
            for g, p in d.get("items", []):
                key = f"{g}/{p}"
                group_of.setdefault(key, str(g))
                appended_at.setdefault(key, at)
        elif kind == "claimed":
            key, lease = str(d["key"]), str(d["lease_id"])
            g = grp(key)
            if occupied.get(g):
                overlaps += 1
            occupied.setdefault(g, set()).add((key, lease))
            computing[lease] = key
            attempts[key] = attempts.get(key, 0) + 1
            lease_attempt[lease] = attempts[key]
            lease_claimed_at[lease] = at
            first_claim.setdefault(key, at)
            max_out = max(max_out, len(computing))
        elif kind == "completion_claimed":
            lease = str(d["lease_id"])
            if computing.pop(lease, None) is not None:  # its group stays occupied: see above
                handed_in.add(lease)
        elif kind in LEASE_ENDS:
            key, lease = str(d["key"]), str(d["lease_id"])
            g = grp(key)
            computing.pop(lease, None)
            handed_in.discard(lease)
            occupied.get(g, set()).discard((key, lease))
            if kind == "lease_expired":
                occupied.setdefault(g, set()).add((key, "fence:" + str(d["worker_id"])))
                lost_pending.setdefault(key, []).append(lease_claimed_at.get(lease, at))
            elif kind == "accepted":
                accept_at[lease] = at
                accept_count[key] = accept_count.get(key, 0) + 1
                accepted.setdefault(key, lease_attempt.get(lease, attempts.get(key, 0)))
                for t0 in lost_pending.pop(key, []):
                    recovery.append(at - t0)
                if d.get("fence_worker") is not None:  # accepted at expiry: a lost worker
                    recovery.append(at - lease_claimed_at.get(lease, at))
                    fence(key, d["fence_worker"])
                else:
                    last_accept[key] = lease
        elif kind == "fence_set":
            key = str(d["key"])
            lease = last_accept.pop(key, None)  # older ledgers: accepted at expiry, then this
            if lease is not None and lease in lease_claimed_at:
                recovery.append(accept_at[lease] - lease_claimed_at[lease])
            fence(key, d["worker_id"])
        elif kind == "fence_cleared":
            key = str(d["key"])
            occupied.get(grp(key), set()).discard((key, "fence:" + str(d["worker_id"])))
        elif "lease_id" in d and str(d["lease_id"]) in handed_in:
            # activity on a handed-in lease before its verdict: computing again
            lease = str(d["lease_id"])
            handed_in.discard(lease)
            computing[lease] = str(d.get("key", ""))
            activity.append(int(ev.get("seq", -1)))
            max_out = max(max_out, len(computing))

    latency = [first_claim[k] - appended_at[k] for k in appended_at if k in first_claim]
    return Audit(
        max_leases_out=max_out, same_group_overlaps=overlaps,
        duplicate_accepts=sum(n - 1 for n in accept_count.values() if n > 1),
        accepted=accepted, queue_latency_s=latency, recovery_s=recovery,
        activity_after_hand_in=tuple(activity))


def compare(manifest: dict[str, Any], expected: dict[str, int],
            read_value: Callable[[str, dict[str, Any]], int | None]) -> dict[str, Any]:
    """Expected items against the manifest's. ``read_value(key, item_view)`` returns the value
    the item's accepted attempt actually produced, or ``None`` if it cannot be read."""
    items = {str(v["key"]): v for v in manifest.get("items", [])}
    missing = sorted(k for k in expected if k not in items)
    unexpected = sorted(k for k in items if k not in expected)
    not_succeeded: list[str] = []
    wrong: list[dict[str, Any]] = []
    for key in sorted(k for k in expected if k in items):
        view = items[key]
        if view.get("state") != "succeeded":
            not_succeeded.append(key)
            continue
        got = read_value(key, view)
        if got != expected[key]:
            wrong.append({"key": key, "expected": expected[key], "got": got})
    return {
        "missing": missing, "unexpected": unexpected, "wrong_values": wrong,
        "not_succeeded": not_succeeded,
        "counts": {"expected": len(expected), "manifest": len(items),
                   "succeeded": sum(1 for v in items.values() if v.get("state") == "succeeded"),
                   "missing": len(missing), "unexpected": len(unexpected),
                   "wrong_values": len(wrong), "not_succeeded": len(not_succeeded)},
    }
