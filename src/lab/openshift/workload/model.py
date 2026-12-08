"""The workload model: pure -- no I/O, no kubernetes.

A workload is a spec plus an append-only event log; :class:`WorkloadState` is the fold of that
log. ``plan_append`` decides what an append request would add (raising :class:`AppendRefused`),
``apply`` folds one event into the state.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from typing import Any, NamedTuple, TypedDict

from pydantic import BaseModel, ConfigDict, TypeAdapter, field_validator, model_validator

from lab.models import CodeRef
from lab.openshift.gpus import GpuChoice

FORMAT: int = 1
WORKLOAD_ID_RE = re.compile(r"w-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,127}")
RECEIPT_KEYS_MAX = 1000


def check_name(value: str, what: str) -> str:
    if not isinstance(value, str) or not NAME_RE.fullmatch(value):
        raise ValueError(
            f"{what} {value!r} is not a valid name (1-128 characters of letters, digits and "
            "._:@+-, starting with a letter or digit)")
    return value


def check_workload_id(value: str) -> str:
    if not isinstance(value, str) or not WORKLOAD_ID_RE.fullmatch(value):
        raise ValueError(
            f"workload id {value!r} is not valid (expected w-YYYYMMDD-HHMMSS-xxxxxx)")
    return value


def new_workload_id(at: datetime) -> str:
    return f"w-{at:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      default=str).encode()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ItemState(StrEnum):
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"


TERMINAL_ITEM_STATES = frozenset(
    {ItemState.succeeded, ItemState.failed, ItemState.cancelled})


class WorkloadPhase(StrEnum):
    open = "open"
    sealed = "sealed"
    cancelled = "cancelled"


class WorkloadSpec(BaseModel):
    # Unknown fields are refused, never dropped: an older controller silently losing a newer
    # laptop's field is the ``--price-cap`` / ``OcpJobSpec.env`` class of skew (I-5).
    model_config = ConfigDict(extra="forbid")

    format: int = FORMAT
    workload_id: str
    name: str | None = None
    project: str | None = None
    runs_dir_hash: str
    command: str
    gpu: GpuChoice
    cpus: int | None = None
    memory: str | None = None
    mounts: list[str] = []
    secret_env: list[str] = []
    max_workers: int
    max_attempts: int = 3
    code: CodeRef
    uv_lock_sha256: str | None = None
    lab_version: str
    created_at: datetime
    request_id: str | None = None

    @field_validator("workload_id")
    @classmethod
    def _wid(cls, v: str) -> str:
        return check_workload_id(v)

    @field_validator("request_id")
    @classmethod
    def _rid(cls, v: str | None) -> str | None:
        return None if v is None else check_name(v, "request_id")

    @field_validator("max_workers", "max_attempts")
    @classmethod
    def _positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError("must be >= 1")
        return v

    def digest(self) -> str:
        """What a retried create must match. Not the id or the time, which a retry draws anew,
        nor ``code.diff_ref``: a path on the laptop that embeds the drawn id, not content (I-2).
        The cost: one request id reused for the same commit with *different* uncommitted edits
        is no longer told apart from a retry."""
        return sha256_hex(canonical_json(self.model_dump(
            mode="json", exclude={"workload_id": True, "created_at": True,
                                  "code": {"diff_ref"}})))


class ParamSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    values: dict[str, Any]

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        return check_name(v, "param id")

    def values_digest(self) -> str:
        return sha256_hex(canonical_json(self.values))


class ItemsEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group: str
    params: list[str]

    @field_validator("group")
    @classmethod
    def _group(cls, v: str) -> str:
        return check_name(v, "group")

    @field_validator("params")
    @classmethod
    def _params(cls, v: list[str]) -> list[str]:
        for pid in v:
            check_name(pid, "param id")
        return v

    @model_validator(mode="after")
    def _check(self) -> ItemsEntry:
        if not self.params:
            raise ValueError(f"items entry for group {self.group!r} lists no params")
        if len(set(self.params)) != len(self.params):
            raise ValueError(f"items entry for group {self.group!r} repeats a param id")
        return self


class AppendRequest(BaseModel):
    # A misspelled ``"item"`` beside valid params was a 0-item append that burned the request id.
    model_config = ConfigDict(extra="forbid")

    request_id: str
    params: list[ParamSet] = []
    items: list[ItemsEntry] = []

    @field_validator("request_id")
    @classmethod
    def _rid(cls, v: str) -> str:
        return check_name(v, "request_id")

    @model_validator(mode="after")
    def _check(self) -> AppendRequest:
        if not self.params and not self.items:
            raise ValueError("an append request must carry params or items")
        ids = [p.id for p in self.params]
        if len(set(ids)) != len(ids):
            raise ValueError("an append request repeats a param id")
        return self

    def digest(self) -> str:
        return sha256_hex(canonical_json(self.model_dump(mode="json")))


class Receipt(BaseModel):
    workload_id: str
    request_id: str
    digest: str
    seq: int
    accepted_at: datetime
    groups_new: list[str]
    groups_new_truncated: bool = False
    groups_touched: int
    params_new: list[str]
    items_added: int
    items_already_present: int
    added: list[str]
    added_truncated: bool
    already_present: list[str]
    already_present_truncated: bool
    #: The ``lab workload items`` cursor just before this append's first new item:
    #: ``items(cursor=items_cursor, limit=items_added)`` pages exactly the items it added.
    items_cursor: str
    replayed: bool = False


class Attempt(BaseModel):
    """One claim of an item by a worker. Kept lean: one is stored per attempt per item -- and
    of its result only the digest and the file count, never the file list (P2-R20: the list
    made the controller's memory grow with items x files)."""

    n: int
    worker_id: str
    lease_id: str
    claimed_at: datetime
    ended_at: datetime | None = None
    #: accepted | failed | lost | released | superseded | completion_claimed
    outcome: str | None = None
    reason: str | None = None
    from_checkpoint: bool = False
    #: The sha256 of the result's ``result.json`` bytes, and how many files it lists.
    result_sha256: str | None = None
    files: int | None = None


class Item(BaseModel):
    key: str
    group: str
    param_id: str
    state: ItemState = ItemState.queued
    added_seq: int
    attempts: int = 0
    last_reason: str | None = None
    has_checkpoint: bool = False
    accepted_attempt: int | None = None
    history: list[Attempt] = []
    #: The open lease, while a worker holds the item.
    lease_id: str | None = None
    #: Failed + lost attempts since the last retry.
    failures: int = 0
    unsaved_releases: int = 0
    ever_checkpointed: bool = False
    #: Set when a lease expired: the group stays busy until that worker job is gone.
    fence_worker: str | None = None


class Event(BaseModel):
    format: int = FORMAT
    seq: int
    at: datetime
    kind: str
    data: dict[str, Any] = {}


class RequestRef(NamedTuple):
    """What the state keeps of an accepted append request: enough to tell a replay from a
    conflict, and where its receipt is (the ``appended`` event ``seq``) -- not the receipt itself,
    which at 1e5 appends was most of the state and of every snapshot (I-4)."""

    digest: str
    seq: int


class WorkloadState(BaseModel):
    """The fold of a workload's events; also its snapshot's shape. ``format`` lets an older lab
    refuse a newer snapshot instead of loading it with fields dropped (and persisting the loss).
    """

    format: int = FORMAT
    spec: WorkloadSpec
    phase: WorkloadPhase = WorkloadPhase.open
    paused: bool = False
    last_seq: int = 0
    params: dict[str, dict[str, Any]] = {}
    groups: dict[str, int] = {}
    items: dict[str, Item] = {}
    requests: dict[str, RequestRef] = {}
    sealed_at: datetime | None = None
    cancelled_at: datetime | None = None


class AppendRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class AppendPlan(NamedTuple):
    receipt: Receipt
    new_params: dict[str, dict[str, Any]]
    new_items: list[tuple[str, str]]


def item_key(group: str, param_id: str) -> str:
    return f"{group}/{param_id}"


def plan_append(state: WorkloadState, req: AppendRequest, *, seq: int,
                at: datetime) -> AppendPlan:
    wid = state.spec.workload_id
    if state.phase is WorkloadPhase.sealed:
        raise AppendRefused(409, f"workload {wid} is sealed: it accepts no more work")
    if state.phase is WorkloadPhase.cancelled:
        raise AppendRefused(409, f"workload {wid} is cancelled: it accepts no more work")

    new_params: dict[str, dict[str, Any]] = {}
    for p in req.params:
        known = state.params.get(p.id)
        if known is not None:
            if canonical_json(known) != canonical_json(p.values):
                raise AppendRefused(
                    409, f"param {p.id!r} already exists in workload {wid} with different "
                    "values; param ids are immutable")
        else:
            new_params[p.id] = p.values
    for entry in req.items:
        for pid in entry.params:
            if pid not in state.params and pid not in new_params:
                raise AppendRefused(
                    400, f"item {item_key(entry.group, pid)!r} names unknown param {pid!r}: "
                    "declare it in this request's params or an earlier one")

    new_items: list[tuple[str, str]] = []
    present: list[str] = []
    seen: set[str] = set()
    groups_new: list[str] = []
    touched: set[str] = set()
    for entry in req.items:
        for pid in entry.params:
            key = item_key(entry.group, pid)
            if key in seen:
                continue
            seen.add(key)
            touched.add(entry.group)
            if key in state.items:
                present.append(key)
                continue
            new_items.append((entry.group, pid))
            if (entry.group not in state.groups and entry.group not in groups_new):
                groups_new.append(entry.group)
    added = [item_key(g, p) for g, p in new_items]
    receipt = Receipt(
        workload_id=wid, request_id=req.request_id, digest=req.digest(), seq=seq,
        accepted_at=at, groups_new=groups_new[:RECEIPT_KEYS_MAX],
        groups_new_truncated=len(groups_new) > RECEIPT_KEYS_MAX, groups_touched=len(touched),
        params_new=list(new_params), items_added=len(added),
        items_already_present=len(present), added=added[:RECEIPT_KEYS_MAX],
        added_truncated=len(added) > RECEIPT_KEYS_MAX,
        already_present=present[:RECEIPT_KEYS_MAX],
        already_present_truncated=len(present) > RECEIPT_KEYS_MAX,
        items_cursor=str(len(state.items)))  # new items take the next positions, in order
    return AppendPlan(receipt, new_params, new_items)


def appended_data(plan: AppendPlan) -> dict[str, Any]:
    return {"receipt": plan.receipt.model_dump(mode="json"), "params": plan.new_params,
            "items": [[g, p] for g, p in plan.new_items]}


NO_CHECKPOINT_REASON = "cannot resume: no checkpoint after 2 windows"
LOST_REASON = "worker lost (no heartbeat)"
_RUNNING_KINDS = frozenset({
    "claimed", "released", "checkpointed", "completion_claimed", "accepted", "attempt_failed",
    "lease_expired", "fence_set", "fence_cleared", "superseded", "paused", "resumed",
    "cancelled", "retried"})


def _item(state: WorkloadState, ev: Event) -> Item:
    key = ev.data.get("key")
    item = state.items.get(key) if isinstance(key, str) else None
    if item is None:
        raise ValueError(f"{ev.kind} event {ev.seq} names unknown item {key!r}")
    return item


def _open_attempt(item: Item, ev: Event) -> Attempt:
    """The item's open attempt; ``ev`` must carry that attempt's lease."""
    lease = ev.data.get("lease_id")
    if item.lease_id is None or lease != item.lease_id:
        raise ValueError(
            f"{ev.kind} event {ev.seq} for {item.key!r} names lease {lease!r}, "
            f"which is not its open lease ({item.lease_id!r})")
    for att in reversed(item.history):
        if att.lease_id == lease:
            return att
    raise ValueError(f"{ev.kind} event {ev.seq}: {item.key!r} has no attempt for lease {lease!r}")


def _lost_attempt(item: Item, ev: Event) -> Attempt:
    """The closed attempt an ``accepted`` with no open lease names: only a ``lost`` one, whose
    worker's result arrived (or became visible) after its lease expired (P2-R11)."""
    lease = ev.data.get("lease_id")
    att = next((a for a in reversed(item.history) if a.lease_id == lease), None)
    if att is None or att.outcome != "lost":
        raise ValueError(
            f"accepted event {ev.seq} for {item.key!r} names lease {lease!r}, which is neither "
            f"its open lease nor a lost attempt's")
    return att


def _close(att: Attempt, ev: Event, outcome: str, reason: str | None = None) -> None:
    att.outcome = outcome
    att.ended_at = ev.at
    if reason is not None:
        att.reason = reason


def _result(att: Attempt, d: dict[str, Any]) -> None:
    att.result_sha256 = str(d["result_sha256"])
    att.files = int(d["files"])


def _requeue(state: WorkloadState, item: Item) -> None:
    """The item's lease ended without a result: back to the queue, or out of attempts."""
    item.lease_id = None
    if state.phase is WorkloadPhase.cancelled:
        item.state = ItemState.cancelled
    elif item.failures >= state.spec.max_attempts:
        item.state = ItemState.failed
    else:
        item.state = ItemState.queued


def _apply_running(state: WorkloadState, ev: Event) -> None:
    kind, d = ev.kind, ev.data
    try:
        _apply_running_inner(state, ev, kind, d)
    except KeyError as e:
        raise ValueError(f"{kind} event {ev.seq} lacks field {e.args[0]!r}") from None


def _apply_running_inner(state: WorkloadState, ev: Event, kind: str, d: dict[str, Any]) -> None:
    if kind == "paused":
        state.paused = True
    elif kind == "resumed":
        state.paused = False
    elif kind == "cancelled":
        if state.phase is not WorkloadPhase.cancelled:
            state.phase = WorkloadPhase.cancelled
            state.cancelled_at = ev.at
        for it in state.items.values():
            if it.state is ItemState.queued:
                it.state = ItemState.cancelled
    elif kind == "retried":
        keys = [str(k) for k in d["keys"]]
        unknown = next((k for k in keys if k not in state.items), None)
        if unknown is not None:
            raise ValueError(f"retried event {ev.seq} names unknown item {unknown!r}")
        for k in keys:
            it = state.items[k]
            # a cancelled workload runs nothing more: its failed items stay failed
            if it.state is ItemState.failed and state.phase is not WorkloadPhase.cancelled:
                it.state = ItemState.queued
                it.failures = 0
                it.unsaved_releases = 0
    elif kind == "fence_set":
        # An accept at lease expiry (worker killed between commit and ack) has no expiry event
        # to carry the fence; the service emits ``accepted`` then this.
        it = _item(state, ev)
        if it.lease_id is not None:
            raise ValueError(f"fence_set event {ev.seq}: {it.key!r} has an open lease "
                             f"({it.lease_id!r})")
        it.fence_worker = str(d["worker_id"])
    elif kind == "fence_cleared":
        # Clears only the fence it names: a stale clear for another worker is a no-op.
        it = _item(state, ev)
        if it.fence_worker == str(d["worker_id"]):
            it.fence_worker = None
    elif kind == "claimed":
        it = _item(state, ev)
        if it.state is not ItemState.queued:
            raise ValueError(f"claimed event {ev.seq}: {it.key!r} is {it.state.value}, not queued")
        it.attempts += 1
        it.state = ItemState.running
        it.lease_id = str(d["lease_id"])
        it.history.append(Attempt(
            n=it.attempts, worker_id=str(d["worker_id"]), lease_id=it.lease_id,
            claimed_at=ev.at, from_checkpoint=bool(d.get("from_checkpoint", False))))
    elif kind == "superseded":
        it = _item(state, ev)
        lease = d["lease_id"]
        att = next((a for a in reversed(it.history) if a.lease_id == lease), None)
        if att is None:
            raise ValueError(f"superseded event {ev.seq}: {it.key!r} has no attempt for "
                             f"lease {lease!r}")
        _close(att, ev, "superseded")
    else:
        it = _item(state, ev)
        if kind == "accepted" and it.accepted_attempt is not None:
            raise ValueError(f"accepted event {ev.seq}: {it.key!r} already has an accepted "
                             f"attempt ({it.accepted_attempt})")
        if kind == "accepted" and it.lease_id is None:
            att = _lost_attempt(it, ev)  # P2-R11: a lost attempt's late result
        else:
            att = _open_attempt(it, ev)
        if kind == "checkpointed":
            it.has_checkpoint = it.ever_checkpointed = True
        elif kind == "completion_claimed":
            att.outcome = "completion_claimed"
            _result(att, d)
        elif kind == "accepted":
            _close(att, ev, "accepted")
            if "result_sha256" in d:  # no completion_claimed carried it (expiry, a late result)
                _result(att, d)
            it.state = ItemState.succeeded
            it.accepted_attempt = att.n
            it.lease_id = None
            it.has_checkpoint = False
            if "fence_worker" in d:  # P2-R12: accepted at expiry fences in the same event
                it.fence_worker = str(d["fence_worker"])
        elif kind == "released":
            _close(att, ev, "released")
            # P2-R15: only a window that closed on the item counts (a pause or cancel does
            # not); a ledger written before the field existed counts every release.
            if (d.get("window_close", True) and not d.get("checkpointed")
                    and not it.ever_checkpointed):
                it.unsaved_releases += 1
            _requeue(state, it)
            if it.state is ItemState.queued and it.unsaved_releases >= 2:
                it.state = ItemState.failed
                it.last_reason = NO_CHECKPOINT_REASON
        elif kind == "attempt_failed":
            reason = str(d["reason"])
            _close(att, ev, "failed", reason)
            it.failures += 1
            it.last_reason = reason
            _requeue(state, it)
        else:  # lease_expired
            # ``reason``: why its committed result was refused, when it was (over a limit)
            why = str(d["reason"]) if d.get("reason") else LOST_REASON
            _close(att, ev, "lost", why)
            if d.get("reason"):
                it.last_reason = why
            it.failures += 1
            # One fence per item: group exclusivity means a fenced item's group cannot be
            # claimed again until the fence is cleared, so it cannot be overwritten meanwhile.
            it.fence_worker = str(d["worker_id"])
            _requeue(state, it)


def busy_groups(state: WorkloadState) -> set[str]:
    """Groups with a running item, or a fence (an expired lease whose worker job may live)."""
    return {it.group for it in state.items.values()
            if it.state is ItemState.running or it.fence_worker is not None}


def claimable(state: WorkloadState, *, window_left_s: float | None,
              min_slice_s: float) -> Item | None:
    """The next item a worker may take: the first queued one, in acceptance order, whose group
    is idle -- and, with no checkpoint, only when a window has room for a first slice."""
    if state.paused or state.phase is WorkloadPhase.cancelled:
        return None
    short = window_left_s is not None and window_left_s < min_slice_s
    busy = busy_groups(state)
    for it in state.items.values():
        if it.state is ItemState.queued and it.group not in busy and (
                it.has_checkpoint or not short):
            return it
    return None


def apply(state: WorkloadState, ev: Event) -> None:
    if ev.kind not in ("created", "appended", "sealed") and ev.kind not in _RUNNING_KINDS:
        raise ValueError(f"unknown event kind {ev.kind!r} (written by a newer lab?)")
    if ev.seq != state.last_seq + 1:
        raise ValueError(f"event seq {ev.seq} does not follow {state.last_seq}")
    if ev.kind in _RUNNING_KINDS:
        _apply_running(state, ev)
        state.last_seq = ev.seq
        return
    if ev.kind == "appended":
        receipt = Receipt.model_validate(ev.data["receipt"])
        pairs = [(str(g), str(p)) for g, p in ev.data.get("items", [])]
        keys = [item_key(g, p) for g, p in pairs]
        dup = next((k for k in keys if k in state.items), None)
        if dup is None and len(set(keys)) != len(keys):
            dup = next(k for k in keys if keys.count(k) > 1)
        if dup is not None:
            raise ValueError(f"appended event {ev.seq} re-adds item {dup!r} "
                             "(duplicated or corrupt ledger)")
        state.params.update(ev.data.get("params", {}))
        for (group, pid), key in zip(pairs, keys, strict=True):
            state.groups.setdefault(group, ev.seq)
            state.items[key] = Item(key=key, group=group, param_id=pid, added_seq=ev.seq)
        state.requests[receipt.request_id] = RequestRef(receipt.digest, ev.seq)
    elif ev.kind == "sealed":
        state.phase = WorkloadPhase.sealed
        state.sealed_at = ev.at
    state.last_seq = ev.seq


def counts(state: WorkloadState) -> dict[str, int]:
    out = {"accepted": len(state.items), "queued": 0, "running": 0, "succeeded": 0,
           "failed": 0, "cancelled": 0}
    for it in state.items.values():
        out[it.state.value] += 1
    return out


def effective_phase(state: WorkloadState) -> str:
    if state.phase is WorkloadPhase.sealed and all(
            it.state in TERMINAL_ITEM_STATES for it in state.items.values()):
        return "finished"
    return state.phase.value


def progress(state: WorkloadState) -> str:
    if state.phase is WorkloadPhase.cancelled:
        return "cancelled"
    if effective_phase(state) == "finished":
        return "finished"
    if any(it.state in (ItemState.queued, ItemState.running) for it in state.items.values()):
        return "working"
    return "caught_up"


_DATETIME = TypeAdapter(datetime)


def wire_time(at: datetime | None) -> str | None:
    """``at`` as the wire writes every timestamp: ISO-8601, exactly as the receipts'
    ``model_dump(mode="json")`` does (``...Z`` for UTC), never ``str(datetime)``."""
    return None if at is None else str(_DATETIME.dump_python(at, mode="json"))


#: How a blocked workload's ``waiting_reason`` begins (the spec's ``blocked:`` plus the reason):
#: what makes :func:`status_view` say ``progress: blocked``.
BLOCKED_PREFIX = "blocked: "


class WorkerCounts(TypedDict):
    """A workload's worker jobs as the controller's last pass saw them (the service's
    ``workers_reader``): ``running`` (started) and ``starting`` (not yet) live worker jobs, and
    why the workload's queued items wait on its workers (``None``: they don't, as far as the
    controller can tell) -- ``blocked: <why>`` while workers end before they ever claim."""

    running: int
    starting: int
    waiting_reason: str | None


def status_view(state: WorkloadState, *,
                workers: WorkerCounts | None = None) -> dict[str, Any]:
    """``workers``: the controller's view of the workload's live worker jobs. The view's
    ``workers`` always has the same three keys: without a count, ``running`` is the running
    items' (each holds a worker's lease) and ``starting`` is 0 -- the workload alone cannot see
    a worker job that has not started.

    ``waiting_reason``, while something is queued or running: ``paused`` (the workload's own
    pause wins over everything), else -- with items queued -- the controller's reason, and a
    ``blocked: ...`` one makes ``progress`` ``blocked`` -- unless an item still runs: then it
    is ``working``, and the reason says how many workers still run (R10). Nothing queued:
    nothing waits."""
    s = state.spec
    c = counts(state)
    live = ({"running": c["running"], "starting": 0} if workers is None else
            {"running": int(workers.get("running", 0)),
             "starting": int(workers.get("starting", 0))})
    prog = progress(state)
    waiting: str | None = None
    if prog == "working":
        if state.paused:
            waiting = "paused"
        elif c["queued"] and workers is not None:
            waiting = workers.get("waiting_reason")
            if waiting is not None and waiting.startswith(BLOCKED_PREFIX):
                if c["running"]:  # R10: still working -- never "blocked" while an item runs
                    n = c["running"]
                    waiting = f"{waiting} ({n} worker{'' if n == 1 else 's'} still running)"
                else:
                    prog = "blocked"
    return {
        "workload_id": s.workload_id, "name": s.name, "phase": effective_phase(state),
        "paused": state.paused, "progress": prog, "waiting_reason": waiting,
        "intake": "open" if state.phase is WorkloadPhase.open else "closed",
        "items": c, "workers": {"limit": s.max_workers, **live},
        "last_event_seq": state.last_seq, "created_at": wire_time(s.created_at),
        "sealed_at": wire_time(state.sealed_at),
        "cancelled_at": wire_time(state.cancelled_at), "max_attempts": s.max_attempts,
        "code": s.code.model_dump(mode="json"), "lab_version": s.lab_version,
    }


def item_view(state: WorkloadState, item: Item) -> dict[str, Any]:
    params = state.params.get(item.param_id, {})
    return {
        "key": item.key, "group": item.group, "param_id": item.param_id,
        "params_digest": sha256_hex(canonical_json(params)), "state": item.state.value,
        "attempts": item.attempts, "last_reason": item.last_reason,
        "has_checkpoint": item.has_checkpoint, "accepted_attempt": item.accepted_attempt,
        "added_seq": item.added_seq, "attempts_used": item.failures,
        "history": [a.model_dump(mode="json") for a in item.history],
        "fenced": item.fence_worker is not None,
    }


def manifest_view(state: WorkloadState,
                  page: Iterable[Item] | None = None) -> dict[str, Any]:
    """The provenance manifest's header and the items of ``page`` (every item: ``None``). Each
    item's ``result`` is its accepted result -- ``{"attempt", "result_sha256", "files"}``, the
    item's ``accepted_attempt``, the sha256 of that attempt's ``result.json`` and its file count
    (P2-R20: ``result.json`` itself, fetched and checked against the digest, lists the files) --
    or ``None`` (P2-R4). Accepted means that number, never an attempt's outcome: a lost
    attempt's late result may be the one (P2-R11), and ``lab workload results`` reads this."""
    phase = effective_phase(state)

    def result(it: Item) -> dict[str, Any] | None:
        n = it.accepted_attempt
        if n is None:
            return None
        att = next((a for a in it.history if a.n == n), None)
        return {"attempt": n, "result_sha256": None if att is None else att.result_sha256,
                "files": None if att is None else att.files}

    return {
        "workload_id": state.spec.workload_id, "phase": phase,
        "complete": phase == "finished" and all(
            it.state is ItemState.succeeded for it in state.items.values()),
        "code": state.spec.code.model_dump(mode="json"),
        "uv_lock_sha256": state.spec.uv_lock_sha256, "item_count": len(state.items),
        "items": [item_view(state, it) | {"params": state.params.get(it.param_id, {}),
                                          "result": result(it)}
                  for it in (state.items.values() if page is None else page)],
    }
