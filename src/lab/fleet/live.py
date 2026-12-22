"""Live runs: the pure core (spec 3.2-3.7, 3.9).

A live run's tasks send messages up (each attempt's outbox in R2) and a referee function the
experiment supplies, called in the laptop's fleet loop, judges them and publishes a shared
``public`` value back down (``fleet/<run>/live/state.json``). This module owns what that needs
apart from moving bytes: parsing outboxes and archived ``live_out.jsonl`` files under their size
limits, the run's referee ``params``, calling the referee safely, the versions of ``public``,
giving each message to the referee exactly once across restarts, the run's local live files and
the latency figures. It does no I/O to R2 or to any provider; ``lab.fleet.loop`` reads and writes
the objects and hands bytes and messages here.

Its only I/O is the run's own two local files, ``<job_dir>/live/state.json`` (the current state:
rewritten atomically after every referee call) and ``<job_dir>/live/log.jsonl`` (appended: one
``call`` line per referee call, one ``seen`` line per batch of first sightings of a version).

Messages are untrusted input (3.9): nothing here logs, and nothing it returns for logging carries
a message's contents -- parsers return counts and a fixed-text ``cause``; the loop logs those.

Every datetime given to or returned by this module is on R2's clock (:class:`R2Clock`), recorded
to the millisecond.
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
import threading
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeGuard

from lab._util import atomic_write_text
from lab.fleet.model import FleetTask, LiveLatency, LiveRuntime

#: The most bytes one line of ``LAB_LIVE_OUT`` may hold (its newline not counted); a payload is
#: held to the same size as compact JSON. The stdlib worker carries an equal copy (pinned).
LIVE_LINE_MAX_BYTES = 4096
#: The most messages one attempt may send: lines past this are dropped and counted.
LIVE_MAX_MESSAGES = 1000
#: A referee call's budget (3.2); longer is a local fault.
REFEREE_TIMEOUT_S = 10.0
#: The files, in a task's ``LAB_RUN_DIR``, that ``LAB_LIVE_IN`` and ``LAB_LIVE_OUT`` name.
LIVE_IN_NAME = "live_in.json"
LIVE_OUT_NAME = "live_out.jsonl"
#: How a run the referee ended (``done``) words its stop reason (R-P8).
GOAL_PREFIX = "goal reached"

#: The most ``seen`` entries of one outbox looked at: a run has a version every few seconds at
#: most, and an outbox is written by a rented box, so never trusted small.
LIVE_SEEN_MAX = 10_000
#: How many R2 ``Date`` samples :class:`R2Clock` takes the median of.
CLOCK_SAMPLES = 15
#: A count a box reports (its own ``dropped``) is clamped to this.
_COUNT_MAX = 10**9
#: ``live/state.json``'s format; a file of another one is refused, never guessed at.
STATE_FORMAT = 1

_REPLY_TYPES: dict[str, type] = {
    "state": dict, "public": dict, "verdicts": list, "done": bool, "reason": str, "summary": dict,
}

Ident = tuple[str, int, int]


# --- small helpers -------------------------------------------------------------------------------


def _utc(dt: datetime) -> datetime:
    """``dt`` in UTC; a naive one is read as UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _ms(dt: datetime) -> datetime:
    """``dt`` in UTC, cut to the millisecond: what the files record, so a figure computed now
    equals the one rebuilt from them after a restart."""
    d = _utc(dt)
    return d.replace(microsecond=d.microsecond - d.microsecond % 1000)


def _iso(dt: datetime) -> str:
    return _ms(dt).isoformat(timespec="milliseconds")


def _parse_time(v: object) -> datetime | None:
    """An ISO-8601 time with a zone, as UTC; anything else (no zone included, or one that is
    out of range in UTC) is None."""
    if not isinstance(v, str) or len(v) > 64:
        return None
    try:
        dt = datetime.fromisoformat(v)
        return None if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _is_int(v: object) -> TypeGuard[int]:
    """A JSON integer: ``True`` is not the attempt 1."""
    return type(v) is int


def _finite_float(v: object) -> float | None:
    """A JSON number as a finite float; anything else (a bool, NaN, an int too big for a
    float) is None."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def _dumps(x: Any) -> str:
    return json.dumps(x, separators=(",", ":"), allow_nan=False)


def _canon(x: Any) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _json_copy(x: Any) -> Any:
    return json.loads(json.dumps(x))


def _digest(payload: dict[str, Any]) -> str:
    """A payload's identity: the SHA-256 of its canonical JSON (keys sorted, ASCII), so the same
    object read from an outbox, an archive line or a restarted loop's re-read hashes the same."""
    return hashlib.sha256(_canon(payload).encode("ascii")).hexdigest()


def _payload(v: object) -> dict[str, Any] | None:
    """A message payload as the lab takes it: a JSON object (no NaN or infinity) whose compact
    JSON is at most :data:`LIVE_LINE_MAX_BYTES` in UTF-8; anything else is None."""
    if not isinstance(v, dict):
        return None
    try:
        text = json.dumps(v, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return None
    return v if len(text.encode("utf-8", "surrogatepass")) <= LIVE_LINE_MAX_BYTES else None


def _exc_text(e: BaseException) -> str:
    try:
        text = str(e)
    except Exception:  # noqa: BLE001 -- a __str__ that raises is the referee's, not ours
        text = "<unprintable>"
    return f"{type(e).__name__}: {text}"[:300]


# --- messages ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Message:
    """One message from a running task. ``seq`` is its 1-based line number in the attempt's
    ``LAB_LIVE_OUT``; ``read_at`` is when the worker read the line (None from a result archive),
    ``received_at`` when the loop read the object that carried it."""

    task_id: str
    attempt: int
    machine: str
    seq: int
    read_at: datetime | None
    received_at: datetime
    payload: dict[str, Any]

    @property
    def ident(self) -> Ident:
        """The message's place across the run (3.3): (task_id, attempt, seq). Not unique on its
        own: a worker that restarts before its result is delivered runs the attempt again from
        scratch and numbers its lines from 1 again, so a message is (ident, :attr:`digest`)."""
        return (self.task_id, self.attempt, self.seq)

    @property
    def digest(self) -> str:
        """The payload's SHA-256 (canonical JSON): with :attr:`ident`, the message's identity."""
        return _digest(self.payload)

    def to_referee(self) -> dict[str, Any]:
        """The message as the referee is given it (3.2)."""
        return {"task_id": self.task_id, "attempt": self.attempt, "machine": self.machine,
                "seq": self.seq, "received_at": _iso(self.received_at), "payload": self.payload}


@dataclass(frozen=True)
class Outbox:
    """An attempt's outbox as read. ``seen``: (version, when the worker wrote it to
    ``LAB_LIVE_IN``). ``dropped``: messages the worker dropped (its own count) plus entries
    dropped here, cumulative for the attempt like the outbox itself. ``cause``: why an outbox
    gave nothing, in fixed words (never its contents), else None."""

    messages: list[Message]
    seen: list[tuple[int, datetime]]
    dropped: int
    clock_offset_s: float | None
    cause: str | None = None


def _no_outbox(cause: str, dropped: int = 0) -> Outbox:
    return Outbox(messages=[], seen=[], dropped=dropped, clock_offset_s=None, cause=cause)


def parse_outbox(raw: bytes, *, task_id: str, attempt: int, machine: str,
                 received_at: datetime) -> Outbox:
    """An outbox object's bytes as an :class:`Outbox`. Never raises.

    Wire format (the worker's): ``{"task_id", "attempt", "machine", "clock_offset_s",
    "messages": [{"seq", "read_at", "payload"}], "seen": [{"version", "at"}], "dropped",
    "final"}``. The machine is the caller's (who holds the attempt), not the object's. An
    outbox naming another task or attempt gives nothing, its messages counted as dropped. Of
    ``messages`` only the first :data:`LIVE_MAX_MESSAGES` entries are looked at (a worker never
    writes more); an entry without a 1..``LIVE_MAX_MESSAGES`` int ``seq``, or whose ``payload``
    is not a JSON object within :data:`LIVE_LINE_MAX_BYTES`, or that repeats a ``seq``, is
    dropped and counted. A ``read_at`` that is not a zoned ISO time reads as None; the message
    stays."""
    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001 -- bad UTF-8, not JSON, nested past the recursion limit
        return _no_outbox("not JSON")
    if not isinstance(doc, dict):
        return _no_outbox("not a JSON object")
    items = doc.get("messages", [])
    if not isinstance(items, list):
        return _no_outbox("messages is not a list")
    if doc.get("task_id") != task_id or not _is_int(doc.get("attempt")) \
            or doc.get("attempt") != attempt:
        return _no_outbox("written for another task or attempt", dropped=len(items))
    at = _utc(received_at)
    reported = doc.get("dropped")
    dropped = min(reported, _COUNT_MAX) if _is_int(reported) and reported > 0 else 0
    head = items[:LIVE_MAX_MESSAGES]
    dropped += len(items) - len(head)
    by_seq: dict[int, Message] = {}
    for item in head:
        seq = item.get("seq") if isinstance(item, dict) else None
        payload = _payload(item.get("payload")) if isinstance(item, dict) else None
        if not (_is_int(seq) and 1 <= seq <= LIVE_MAX_MESSAGES) or payload is None \
                or seq in by_seq:
            dropped += 1
            continue
        by_seq[seq] = Message(task_id=task_id, attempt=attempt, machine=machine, seq=seq,
                              read_at=_parse_time(item.get("read_at")), received_at=at,
                              payload=payload)
    seen: list[tuple[int, datetime]] = []
    raw_seen = doc.get("seen", [])
    for s in raw_seen[:LIVE_SEEN_MAX] if isinstance(raw_seen, list) else []:
        if isinstance(s, dict):
            v, when = s.get("version"), _parse_time(s.get("at"))
            if _is_int(v) and v >= 0 and when is not None:
                seen.append((v, when))
    return Outbox(messages=[by_seq[k] for k in sorted(by_seq)], seen=seen, dropped=dropped,
                  clock_offset_s=_finite_float(doc.get("clock_offset_s")))


def parse_live_lines(data: bytes, *, task_id: str, attempt: int, machine: str,
                     received_at: datetime) -> tuple[list[Message], int]:
    """An attempt's ``live_out.jsonl`` (from its result archive) as messages, under the
    outbox's rules and numbering: line n is seq n, only complete lines count (a partial last
    one is not yet a message), and only the first :data:`LIVE_MAX_MESSAGES`. A line over
    :data:`LIVE_LINE_MAX_BYTES` (newline not counted), not UTF-8, or not a JSON object within
    the payload limit is dropped and counted, as are complete lines past the limit.
    ``read_at`` is None. Never raises."""
    at = _utc(received_at)
    out: list[Message] = []
    dropped = pos = seq = 0
    while seq < LIVE_MAX_MESSAGES:
        end = data.find(b"\n", pos)
        if end < 0:
            break
        seq += 1
        line, pos = data[pos:end], end + 1
        payload: dict[str, Any] | None = None
        if len(line) <= LIVE_LINE_MAX_BYTES:
            try:
                payload = _payload(json.loads(line.decode("utf-8")))
            except Exception:  # noqa: BLE001 -- bad UTF-8, not JSON, nested too deep
                payload = None
        if payload is None:
            dropped += 1
            continue
        out.append(Message(task_id=task_id, attempt=attempt, machine=machine, seq=seq,
                           read_at=None, received_at=at, payload=payload))
    if seq == LIVE_MAX_MESSAGES:
        dropped += data.count(b"\n", pos)
    return out, dropped


def run_params(tasks: Sequence[FleetTask]) -> dict[str, str]:
    """The run's ``params`` for the referee (R-P1): every override key with one value across
    every task (a key some task lacks is not one), values as written. ``k=v`` splits at the
    first ``=``; an override without one is not a key."""
    common: dict[str, str] | None = None
    for t in tasks:
        kv: dict[str, str] = {}
        for o in t.overrides:
            k, sep, v = o.partition("=")
            if sep and k:
                kv[k] = v
        common = kv if common is None else {k: v for k, v in common.items() if kv.get(k) == v}
    return dict(sorted((common or {}).items()))


# --- the referee ---------------------------------------------------------------------------------


class RefereeFault(Exception):
    """The referee raised, took longer than its budget or returned a malformed reply: a local
    fault (3.2), never a machine's. The message names the cause."""


@dataclass(frozen=True)
class RefereeReply:
    """A referee's checked reply, every value a fresh JSON copy (3.2)."""

    state: dict[str, Any]
    public: dict[str, Any]
    verdicts: list[dict[str, Any]]
    done: bool
    reason: str
    summary: dict[str, Any]


def call_referee(fn: Callable[..., Any], state: dict[str, Any] | None,
                 messages: list[dict[str, Any]], params: dict[str, str], *,
                 timeout_s: float = REFEREE_TIMEOUT_S) -> RefereeReply:
    """``fn(state, messages, params)`` in a daemon thread joined for ``timeout_s``.

    ``fn`` is given JSON copies, so whatever it does to them -- before a fault included --
    never reaches the caller's state. Raises :class:`RefereeFault` naming the cause when ``fn``
    raises (``SystemExit`` included), is still running at the timeout (the thread is left
    behind: the run stops anyway), or returns anything but a dict with exactly the keys
    ``state``/``public``/``summary`` (dicts), ``verdicts`` (a list of dicts, one per message),
    ``done`` (a bool) and ``reason`` (a str), each JSON-serialisable without NaN or infinity."""
    args = (None if state is None else _json_copy(state), _json_copy(messages), dict(params))
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = fn(*args)
        except BaseException as e:  # noqa: BLE001 -- SystemExit too: the referee's fault
            box["error"] = e

    t = threading.Thread(target=target, name="lab-fleet-referee", daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        raise RefereeFault(f"referee took longer than {timeout_s:g} s")
    if "error" in box:
        raise RefereeFault(f"referee raised {_exc_text(box['error'])}")
    return _check_reply(box.get("value"), len(messages))


def _check_reply(value: object, n: int) -> RefereeReply:
    if not isinstance(value, dict):
        raise RefereeFault(f"referee returned {type(value).__name__}, not a dict")
    if set(value) != set(_REPLY_TYPES):
        missing = sorted(set(_REPLY_TYPES) - set(value))
        extra = sorted(repr(k) for k in set(value) - set(_REPLY_TYPES))
        what = [f"missing {', '.join(missing)}"] if missing else []
        what += [f"unexpected {', '.join(extra)}"] if extra else []
        raise RefereeFault(f"referee's reply has {'; '.join(what)}"[:300])
    for key, want in _REPLY_TYPES.items():
        v = value[key]
        if not (type(v) is bool if want is bool else isinstance(v, want)):
            raise RefereeFault(f"referee's {key} is {type(v).__name__}, not a {want.__name__}")
    verdicts = value["verdicts"]
    if len(verdicts) != n:
        raise RefereeFault(
            f"referee returned {len(verdicts)} verdicts for {n} message{'' if n == 1 else 's'}")
    for i, v in enumerate(verdicts):
        if not isinstance(v, dict):
            raise RefereeFault(f"referee's verdict {i} is {type(v).__name__}, not a dict")
    out: dict[str, Any] = {}
    for key in ("state", "public", "verdicts", "summary"):
        try:
            out[key] = json.loads(json.dumps(value[key], allow_nan=False))
        except (TypeError, ValueError, RecursionError) as e:
            raise RefereeFault(f"referee's {key} is not JSON: {_exc_text(e)}") from None
    return RefereeReply(state=out["state"], public=out["public"], verdicts=out["verdicts"],
                        done=value["done"], reason=value["reason"], summary=out["summary"])


# --- R2's clock ----------------------------------------------------------------------------------


class R2Clock:
    """This side's offset to R2's clock (3.5): the median of the last :data:`CLOCK_SAMPLES`
    samples of R2's ``Date`` minus the local time of the request. ``Date`` has whole seconds;
    the worker measures the same way, so the bias cancels in a latency."""

    def __init__(self) -> None:
        self._offsets: deque[float] = deque(maxlen=CLOCK_SAMPLES)

    def observe(self, server_time: datetime | None, local: datetime) -> None:
        """One sample; a response without a readable ``Date`` (None) is none."""
        if server_time is not None:
            self._offsets.append((_utc(server_time) - _utc(local)).total_seconds())

    @property
    def offset_s(self) -> float | None:
        return statistics.median(self._offsets) if self._offsets else None

    def to_r2(self, local: datetime) -> datetime:
        """``local`` on R2's clock; unchanged while there is no sample."""
        off = self.offset_s
        return local if off is None else local + timedelta(seconds=off)


# --- the run -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PassResult:
    """One :meth:`LiveRun.deliver`: ``published`` is the new R2 ``state.json`` document when
    ``public`` changed (else None); ``done``/``reason`` the referee's."""

    published: dict[str, Any] | None
    done: bool
    reason: str


class LiveStateError(Exception):
    """``live/state.json`` and ``live/log.jsonl`` are not files this module wrote, were written
    for other referee params, or disagree beyond what a crash between their two writes leaves.
    Carrying on could give a message to the referee twice, or restart the versions at 0 under
    machines holding a later one. Its own kind, not a ``ValueError``: a caller catching that for
    something else must never swallow it."""


def _latency(xs: list[float]) -> LiveLatency:
    if not xs:
        return LiveLatency()
    return LiveLatency(n=len(xs), median_s=round(statistics.median(xs), 3),
                       max_s=round(max(xs), 3))


class LiveRun:
    """A live run's referee state, versions, delivered messages and timings, kept in
    ``<job_dir>/live/``. Build it with :meth:`open`. Not thread-safe: one thread at a time owns
    it -- the loop's live pass thread while that runs, its main thread before the pass thread
    starts and after it is joined. :meth:`log_length` and :meth:`log_slice` alone may be read
    from another thread (the log only grows).

    Exactly once (3.3, 3.7): ``state.json`` is the commit point. A referee call's result is
    written there first (with the call's log line in ``tail``), then the line is appended to
    ``log.jsonl``. The delivered ids are rebuilt from the log on :meth:`open`, which first cuts
    a torn last line and appends whatever ``tail`` holds that the log lacks -- so a crash
    between the two writes neither loses a call nor repeats one.

    A message is its ident and its payload's digest: a re-run of an attempt (its worker
    restarted before the result was delivered) reuses seqs with other payloads, and those are new
    messages (counted in :attr:`rerun_messages`), while the same ident with the same payload is a
    re-read and never goes twice. A call line records each message's digest
    (``payload_sha256``); one from before digests (none recorded) keeps its idents delivered
    whatever the payload, as it always did. The line also carries the payloads themselves
    (``payloads``, aligned with ``ids``; each at most :data:`LIVE_LINE_MAX_BYTES`), so a message
    the referee ignores is still in the log; the reader needs none of it, and a line without
    the field (an older lab's) folds exactly as before."""

    def __init__(self, job_dir: Path, fn: Callable[..., Any], params: dict[str, str],
                 referee_sha256: str | None = None, referee_name: str = "the referee file"
                 ) -> None:
        self._dir = job_dir / "live"
        #: The referee file's hash as the state records it (None: an older state, none kept).
        self._referee_sha = referee_sha256
        self._referee_name = referee_name
        self._fn = fn
        self._params = dict(params)
        self.version = 0
        self.public: dict[str, Any] = {}
        self.done = False
        self.reason = ""
        self.summary: dict[str, Any] = {}
        #: What :meth:`open` had to repair in the files (for the loop to log), else None.
        self.recovery: str | None = None
        self._state: dict[str, Any] = {}
        self._published_at: dict[int, datetime] = {}
        self._calls = 0
        self._tail: list[str] = []
        #: Each delivered ident's payload digests; None for one logged before digests were
        #: (any payload under that ident then reads as delivered, as it always did).
        self._delivered: dict[Ident, set[str | None]] = {}
        #: Messages delivered, and of those, ones whose ident an earlier message already had.
        self._n_delivered = 0
        self.rerun_messages = 0
        self._dropped: dict[tuple[str, int], int] = {}
        self._seen: set[tuple[str, int]] = set()
        self._up: list[float] = []
        self._down: list[float] = []
        self._pass: list[float] = []
        self._lines: list[str] = []
        self._log_size = 0
        self._unwritten: list[tuple[str, bool]] = []  # (line, is a call line)

    @property
    def _state_path(self) -> Path:
        return self._dir / "state.json"

    @property
    def _log_path(self) -> Path:
        return self._dir / "log.jsonl"

    @classmethod
    def open(cls, job_dir: Path, fn: Callable[..., Any], params: dict[str, str],
             now: datetime, referee_sha256: str | None = None,
             referee_name: str = "the referee file") -> LiveRun:
        """The run's live state: loaded from ``job_dir/live/state.json`` when present (the
        referee is not called; the delivered ids and timings are rebuilt from
        ``live/log.jsonl``), else made by calling the referee with ``(None, [], params)`` at
        version 0. Raises :class:`RefereeFault` on a bad initial call (nothing written) and
        :class:`LiveStateError` on files it cannot trust -- those of other ``params``
        included, and those that make a parser fail in any way (nesting past the recursion
        limit, a number too big to convert). ``referee_sha256`` is the referee file's hash: a
        fresh state records it, a loaded one that recorded another is refused naming
        ``referee_name``; a loaded state with none (an older run) is accepted and records none."""
        run = cls(job_dir, fn, params, referee_sha256, referee_name)
        if run._state_path.exists():
            try:
                run._load()
            except (ValueError, RecursionError, OverflowError) as e:
                raise LiveStateError(
                    f"live/state.json or live/log.jsonl is not one this lab wrote "
                    f"({type(e).__name__})") from None
        else:
            run._start(now)
        return run

    # -- what the loop calls --

    def state_doc(self, published_at: datetime) -> dict[str, Any]:
        """The R2 ``state.json`` document of the current version. The first time it is asked
        for, a version's publish time is recorded (and persisted) for the down latency; later
        asks -- a retried PUT, a restarted loop republishing -- carry that first time."""
        at = self._published_at.get(self.version)
        if at is None:
            at = self._published_at[self.version] = _ms(published_at)
            self._save()
        return {"version": self.version, "public": _json_copy(self.public),
                "published_at": _iso(at)}

    def deliver(self, messages: list[Message], now: datetime) -> PassResult:
        """Give the referee the messages it has not had, in one call, ordered by
        ``(received_at, task_id, attempt, seq)``; a message read twice in one batch (outbox
        and archive) goes once, the copy with a ``read_at`` preferred. A message is its ident
        and payload: a re-run's line under a delivered ident with another payload is new
        (:attr:`rerun_messages` counts it), the same payload is a re-read. No call when nothing
        is new, and none once the run is done. ``version`` moves only when ``public`` changes.
        Raises :class:`RefereeFault` with the run unchanged and nothing written."""
        if self.done:
            return PassResult(None, True, self.reason)
        fresh: dict[tuple[Ident, str], Message] = {}
        for m in messages:
            key = (m.ident, m.digest)
            have = self._delivered.get(m.ident)
            if have is not None and (key[1] in have or None in have):
                continue
            got = fresh.get(key)
            if got is None or (got.read_at is None and m.read_at is not None):
                fresh[key] = m
        if not fresh:
            return PassResult(None, False, "")
        new = sorted(fresh.values(),
                     key=lambda m: (_utc(m.received_at), m.task_id, m.attempt, m.seq))
        reply = call_referee(self._fn, self._state, [m.to_referee() for m in new], self._params)
        return self._commit(new, reply, now, first=False)

    def note_seen(self, machine: str, seen: list[tuple[int, datetime]]) -> None:
        """Down latencies (R-P2): a version's publish to ``machine``'s worker writing it,
        for each (machine, version) seen for the first time; a version never published is
        ignored. New sightings are logged as one ``seen`` line."""
        new: list[list[Any]] = []
        for v, when in seen:
            pub = self._published_at.get(v)
            if pub is None or (machine, v) in self._seen:
                continue
            at = _ms(when)
            down = (at - pub).total_seconds()
            self._seen.add((machine, v))
            self._down.append(down)
            new.append([v, _iso(at), down])
        if new:
            self._append([(_dumps({"kind": "seen", "machine": machine, "seen": new}), False)])

    def note_pass(self, seconds: float) -> None:
        """One live pass's duration (kept for this process only)."""
        if math.isfinite(seconds) and seconds >= 0:
            self._pass.append(float(seconds))

    def note_dropped(self, task_id: str, attempt: int, dropped: int) -> None:
        """An attempt's dropped count as last read: an outbox's and its archive's both count
        the attempt's whole history, so each attempt keeps its largest. Persisted with the
        next state write."""
        if dropped > 0:
            key = (task_id, attempt)
            self._dropped[key] = max(self._dropped.get(key, 0), min(dropped, _COUNT_MAX))

    def log_lines_since(self, n: int) -> list[str]:
        """``live/log.jsonl``'s lines from the n-th on (0-based), as written."""
        return self._lines[n:]

    @property
    def log_length(self) -> int:
        """How many lines ``live/log.jsonl`` has."""
        return len(self._lines)

    def log_slice(self, start: int, end: int) -> list[str]:
        """``live/log.jsonl``'s lines ``start`` to ``end`` (0-based, end excluded), as written:
        for the R2 mirror's chunks. Safe beside the owning thread's appends (one list slice)."""
        return self._lines[start:end]

    def referee_json(self) -> str:
        """The run's live state as ``live/state.json`` holds it (the R2 ``referee.json``)."""
        return _dumps(self._snapshot())

    def runtime(self) -> LiveRuntime:
        """The manifest's ``live`` block: medians and maxima over every sample so far (pass
        times: this process's)."""
        return LiveRuntime(
            version=self.version, messages=self._n_delivered,
            dropped=sum(self._dropped.values()), done=self.done,
            reason=self.reason if self.done else None, summary=_json_copy(self.summary),
            down_s=_latency(self._down), up_s=_latency(self._up), pass_s=_latency(self._pass),
        )

    # -- the files --

    def _snapshot(self, **changes: Any) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "format": STATE_FORMAT, "version": self.version, "public": self.public,
            "referee_state": self._state, "done": self.done, "reason": self.reason,
            "summary": self.summary, "params": self._params,
            "published_at": self._published_at, "calls": self._calls,
            "messages": self._n_delivered, "rerun_messages": self.rerun_messages,
            "dropped": [[t, a, n] for (t, a), n in sorted(self._dropped.items())],
            "tail": self._tail,
        }
        if self._referee_sha is not None:
            doc["referee_sha256"] = self._referee_sha
        doc.update(changes)
        doc["published_at"] = {str(v): _iso(t) for v, t in sorted(doc["published_at"].items())}
        return doc

    def _save(self, **changes: Any) -> None:
        atomic_write_text(self._state_path, _dumps(self._snapshot(**changes)))

    def _start(self, now: datetime) -> None:
        if self._log_path.exists() and self._log_path.stat().st_size > 0:
            raise LiveStateError("live/log.jsonl exists without live/state.json")
        reply = call_referee(self._fn, None, [], self._params)
        self._commit([], reply, now, first=True)

    def _commit(self, new: list[Message], reply: RefereeReply, now: datetime, *,
                first: bool) -> PassResult:
        at = _ms(now)
        bumped = not first and _canon(reply.public) != _canon(self.public)
        version = self.version + 1 if bumped else self.version
        published_at = {**self._published_at, **({version: at} if bumped else {})}
        digests = [m.digest for m in new]
        reruns = 0
        batch: set[Ident] = set()
        for m in new:  # counted as a restart's fold of this line counts them
            reruns += int(m.ident in self._delivered or m.ident in batch)
            batch.add(m.ident)
        line = _dumps({
            "kind": "call", "at": _iso(at), "version": version,
            "ids": [list(m.ident) for m in new], "payload_sha256": digests,
            "payloads": [m.payload for m in new],
            "machines": [m.machine for m in new],
            "verdicts": reply.verdicts,
            "read_at": [None if m.read_at is None else _iso(m.read_at) for m in new],
            "received_at": [_iso(m.received_at) for m in new],
            "done": reply.done, "reason": reply.reason,
        })
        tail = [ln for ln, is_call in self._unwritten if is_call] + [line]
        self._save(version=version, public=reply.public, referee_state=reply.state,
                   done=reply.done, reason=reply.reason, summary=reply.summary,
                   published_at=published_at, calls=self._calls + 1,
                   messages=self._n_delivered + len(new),
                   rerun_messages=self.rerun_messages + reruns, tail=tail)
        # committed: state.json now holds this call
        self.version, self.public, self._state = version, reply.public, reply.state
        self.done, self.reason, self.summary = reply.done, reply.reason, reply.summary
        self._published_at, self._calls, self._tail = published_at, self._calls + 1, tail
        for m, d in zip(new, digests):
            self._delivered.setdefault(m.ident, set()).add(d)
        self._n_delivered += len(new)
        self.rerun_messages += reruns
        self._up.extend((at - _ms(m.read_at)).total_seconds()
                        for m in new if m.read_at is not None)
        self._append([(line, True)])
        doc = None
        if bumped:
            doc = {"version": version, "public": _json_copy(reply.public),
                   "published_at": _iso(at)}
        return PassResult(doc, self.done, self.reason)

    def _append(self, lines: list[tuple[str, bool]]) -> None:
        """Append to the log, after any lines an earlier append failed to write; a torn
        write of an earlier failure is cut first (the file is truncated to what is known
        whole). On an OSError the lines stay pending and it is raised."""
        pending = self._unwritten + lines
        data = "".join(f"{ln}\n" for ln, _ in pending).encode()
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            with open(self._log_path, "ab") as f:
                f.truncate(self._log_size)
                f.write(data)
        except OSError:
            self._unwritten = pending
            raise
        self._unwritten = []
        self._log_size += len(data)
        self._lines.extend(ln for ln, _ in pending)

    def _load(self) -> None:
        try:
            doc = json.loads(self._state_path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise LiveStateError(f"live/state.json is not JSON: {type(e).__name__}") from None
        self._load_state(doc)
        data = self._log_path.read_bytes() if self._log_path.exists() else b""
        notes: list[str] = []
        whole = data.rfind(b"\n") + 1
        if whole < len(data):
            with open(self._log_path, "r+b") as f:
                f.truncate(whole)
            data = data[:whole]
            notes.append("cut a torn last line from live/log.jsonl")
        self._log_size = len(data)
        try:
            lines = data.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            raise LiveStateError("live/log.jsonl is not UTF-8") from None
        last_version: int | None = None
        logged = 0
        for i, ln in enumerate(lines, start=1):
            v = self._fold(ln, i)
            if v is not None:
                last_version, logged = v, logged + 1
        self._lines = lines
        need = self._calls - logged
        if need < 0 or need > len(self._tail):
            raise LiveStateError(
                f"live/log.jsonl has {logged} referee calls, live/state.json {self._calls}")
        if need:
            restore = self._tail[len(self._tail) - need:]
            for j, ln in enumerate(restore, start=len(lines) + 1):
                v = self._fold(ln, j)
                if v is not None:
                    last_version = v
            self._append([(ln, True) for ln in restore])
            notes.append(f"restored {need} referee call line(s) of live/log.jsonl from "
                         "live/state.json")
        if last_version != self.version:
            raise LiveStateError(f"live/log.jsonl ends at version {last_version}, "
                                 f"live/state.json is at {self.version}")
        self.recovery = "; ".join(notes) or None

    def _load_state(self, doc: object) -> None:
        def bad(what: str) -> LiveStateError:
            return LiveStateError(f"live/state.json is not one this lab wrote ({what})")

        if not isinstance(doc, dict) or doc.get("format") != STATE_FORMAT:
            raise bad("format")
        v, calls, tail = doc.get("version"), doc.get("calls"), doc.get("tail")
        pubs, dropped = doc.get("published_at"), doc.get("dropped")
        if not (_is_int(v) and v >= 0):
            raise bad("version")
        if doc.get("params") != self._params:
            raise LiveStateError("live/state.json was written for other referee params")
        stored = doc.get("referee_sha256")
        if isinstance(stored, str):
            if self._referee_sha is not None and stored != self._referee_sha:
                raise LiveStateError(
                    f"{self._referee_name} changed since this run's live state was made "
                    f"(sha256 {stored[:12]} then, {self._referee_sha[:12]} now): restore the "
                    "file as it was, a restart must judge with the same code")
            self._referee_sha = stored
        else:
            self._referee_sha = None  # an older state: record nothing new
        for key in ("public", "referee_state", "summary"):
            if not isinstance(doc.get(key), dict):
                raise bad(key)
        if type(doc.get("done")) is not bool or not isinstance(doc.get("reason"), str):
            raise bad("done")
        if not (_is_int(calls) and calls >= 1):
            raise bad("calls")
        if not (isinstance(tail, list) and all(isinstance(x, str) for x in tail)):
            raise bad("tail")
        if not isinstance(pubs, dict):
            raise bad("published_at")
        published: dict[int, datetime] = {}
        for k, t in pubs.items():
            when = _parse_time(t)
            if when is None or not (isinstance(k, str) and k.isdigit()):
                raise bad("published_at")
            published[int(k)] = when
        if not isinstance(dropped, list):
            raise bad("dropped")
        for d in dropped:
            if not (isinstance(d, list) and len(d) == 3 and isinstance(d[0], str)
                    and _is_int(d[1]) and _is_int(d[2])):
                raise bad("dropped")
            self._dropped[(d[0], d[1])] = d[2]
        self.version, self.public, self._state = v, doc["public"], doc["referee_state"]
        self.done, self.reason, self.summary = doc["done"], doc["reason"], doc["summary"]
        self._calls, self._tail, self._published_at = calls, tail, published

    def _fold(self, line: str, n: int) -> int | None:
        """One log line into the delivered ids and timings; a call line's version, else
        None."""
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
        bad = LiveStateError(f"live/log.jsonl line {n} is not one this lab wrote")
        if not isinstance(rec, dict):
            raise bad
        if rec.get("kind") == "seen":
            machine, seen = rec.get("machine"), rec.get("seen")
            if not isinstance(machine, str) or not isinstance(seen, list):
                raise bad
            for s in seen:
                if not (isinstance(s, list) and len(s) == 3 and _is_int(s[0])
                        and isinstance(s[2], (int, float))):
                    raise bad
                self._seen.add((machine, s[0]))
                self._down.append(float(s[2]))
            return None
        at, ids, read_at, version = (rec.get("at"), rec.get("ids"), rec.get("read_at"),
                                     rec.get("version"))
        when = _parse_time(at)
        if rec.get("kind") != "call" or when is None or not _is_int(version) \
                or not isinstance(ids, list) or not isinstance(read_at, list) \
                or len(ids) != len(read_at):
            raise bad
        digests: list[str | None]
        if "payload_sha256" in rec:
            digests = rec["payload_sha256"]
            if not (isinstance(digests, list) and len(digests) == len(ids)
                    and all(isinstance(d, str) for d in digests)):
                raise bad
        else:  # a line from before digests: its idents stay delivered whatever the payload
            digests = [None] * len(ids)
        for ident, d, r in zip(ids, digests, read_at):
            if not (isinstance(ident, list) and len(ident) == 3 and isinstance(ident[0], str)
                    and _is_int(ident[1]) and _is_int(ident[2])):
                raise bad
            key: Ident = (ident[0], ident[1], ident[2])
            self.rerun_messages += int(key in self._delivered)
            self._delivered.setdefault(key, set()).add(d)
            self._n_delivered += 1
            t = _parse_time(r)
            if t is not None:
                self._up.append((when - t).total_seconds())
        return int(version)
