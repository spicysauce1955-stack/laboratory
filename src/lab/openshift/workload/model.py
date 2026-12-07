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
from typing import Any, NamedTuple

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


def apply(state: WorkloadState, ev: Event) -> None:
    if ev.kind not in ("created", "appended", "sealed"):
        raise ValueError(f"unknown event kind {ev.kind!r} (written by a newer lab?)")
    if ev.seq != state.last_seq + 1:
        raise ValueError(f"event seq {ev.seq} does not follow {state.last_seq}")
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


def status_view(state: WorkloadState) -> dict[str, Any]:
    s = state.spec
    return {
        "workload_id": s.workload_id, "name": s.name, "phase": effective_phase(state),
        "paused": state.paused, "progress": progress(state),
        "intake": "open" if state.phase is WorkloadPhase.open else "closed",
        "items": counts(state), "workers": {"limit": s.max_workers, "running": 0},
        "last_event_seq": state.last_seq, "created_at": wire_time(s.created_at),
        "sealed_at": wire_time(state.sealed_at), "max_attempts": s.max_attempts,
        "code": s.code.model_dump(mode="json"), "lab_version": s.lab_version,
    }


def item_view(state: WorkloadState, item: Item) -> dict[str, Any]:
    params = state.params.get(item.param_id, {})
    return {
        "key": item.key, "group": item.group, "param_id": item.param_id,
        "params_digest": sha256_hex(canonical_json(params)), "state": item.state.value,
        "attempts": item.attempts, "last_reason": item.last_reason,
        "has_checkpoint": item.has_checkpoint, "accepted_attempt": item.accepted_attempt,
        "added_seq": item.added_seq,
    }


def manifest_view(state: WorkloadState,
                  page: Iterable[Item] | None = None) -> dict[str, Any]:
    """The provenance manifest's header and the items of ``page`` (every item: ``None``)."""
    phase = effective_phase(state)
    return {
        "workload_id": state.spec.workload_id, "phase": phase,
        "complete": phase == "finished" and all(
            it.state is ItemState.succeeded for it in state.items.values()),
        "code": state.spec.code.model_dump(mode="json"),
        "uv_lock_sha256": state.spec.uv_lock_sha256, "item_count": len(state.items),
        "items": [item_view(state, it) | {"params": state.params.get(it.param_id, {})}
                  for it in (state.items.values() if page is None else page)],
    }
