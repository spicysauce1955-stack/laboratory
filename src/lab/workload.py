"""The worker SDK: what a workload's entrypoint runs inside a worker job.

A workload is a growing set of items, each a (group, parameter set) pair. Its worker jobs pull
the items one at a time from the in-cluster controller::

    from lab.workload import items

    for item in items():                      # claims one at a time; heartbeats in a thread
        with item:                            # an exception fails the item; the loop goes on
            state = load(item.checkpoint_path) if item.has_checkpoint else None
            for chunk in work(item.params, state):
                if item.stop_requested():     # window closing, pause, or cancel
                    save(chunk.state, item.checkpoint_dir)
                    item.save_checkpoint()
                    item.release()            # back to the queue, no attempt used
                    break
            else:
                write_result(item.output_dir / "result.csv")
                item.complete()               # commit, then acknowledge

What it guarantees:

- **A result is whole or absent.** The application writes into ``item.output_dir`` (the
  attempt's ``staging/``); ``commit()`` fsyncs it, writes ``result.json`` (each file's name,
  size and SHA-256) and renames ``staging/`` to ``committed/`` in one step. ``ack()`` sends
  ``result.json``'s listing to the controller, which keeps only its digest and verifies every
  file before it accepts. ``complete()`` is both.
- **A completed result is never thrown away by the SDK.** An item whose result was committed
  is acknowledged when the body ends without ``ack()`` -- never failed or released.
- **An exception in the body fails the item, not the worker**: ``with item:`` reports it as
  ``fail("<Type>: <message>")`` (the controller masks anything that looks like a secret) and
  the loop goes on to the next item. A body that ends without ``complete()`` or ``release()``
  fails the item too.
- **A worker cut off from the controller ends itself.** Every call is retried with backoff
  for up to a lease period; once a whole lease period passes without a heartbeat getting
  through, the process exits with :data:`SELF_FENCE_EXIT_CODE`, so the controller can give the
  item's group to another worker once this job is gone. A result committed before that stays
  on the volume, and the controller accepts it if it verifies.

The loop ends when the controller says stop (the workload is paused, cancelled or finished, or
this worker's lease expired), when the lab asks the job to stop (``lab.experiment.
stop_requested()``: the window is closing), or after :data:`IDLE_EXIT_S` seconds with nothing
to claim (``LAB_WORKLOAD_IDLE_S`` overrides).

This module imports only the standard library and :mod:`lab.experiment`: it runs in the job's
own environment, where only the project's pinned lab is installed, without extras. Hence its
own copy of the commit and of ``result.json``'s rendering (``lab.openshift.workload.results.
commit_staging`` and ``render_result_json``; a test pins the two equal byte for byte).
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib.metadata
import json
import math
import os
import shutil
import stat
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import Any

from lab.experiment import stop_requested as _lab_stop_requested

#: A worker with nothing to claim for this long exits (``LAB_WORKLOAD_IDLE_S`` overrides).
IDLE_EXIT_S = 300.0
#: The exit status of a worker that went a whole lease period without a heartbeat through.
SELF_FENCE_EXIT_CODE = 70
#: How long a call is retried before a claim has named the lease period: the controller's own
#: (P2-R21; pinned to it by a test, since this module cannot import the controller's).
DEFAULT_LEASE_TTL_S = 300.0
#: The controller's ceiling on a claim's long-poll.
CLAIM_WAIT_S = 30.0
#: A claim that records a checkpoint the volume does not show yet: looked for this long, this
#: often, before the item starts from the beginning (a network volume may show it late).
CHECKPOINT_WAIT_S = 60.0
CHECKPOINT_POLL_S = 1.0
#: A call's own timeout; a claim's (and a complete's, which the controller answers once it has
#: hashed a result of up to 256 MiB -- a bigger one is answered pending at once) is its
#: long-poll plus this.
CALL_TIMEOUT_S = 15.0
LONG_CALL_TIMEOUT_S = CLAIM_WAIT_S + CALL_TIMEOUT_S
BACKOFF_FIRST_S = 0.5
BACKOFF_MAX_S = 10.0
#: A failure reason is cut to this many characters before it is sent (the controller cuts it
#: to the same, masks it, and keeps the first 500).
REASON_MAX = 2000
DEFAULT_DATA = "/lab-data"
#: The controller's limits on a result, mirrored (it cannot be imported here; a test pins them
#: equal): files per result (``service.RESULT_FILES_MAX``), and the bytes of a worker call's
#: body (``routes.MAX_WORKER_BYTES``), which a ``complete`` naming every file must fit in.
#: :meth:`Item.commit` refuses a result outside them before anything is committed.
RESULT_FILES_MAX = 10_000
MAX_WORKER_BYTES = 4 << 20
#: The controller's refusal of a lease that is not this worker's, or no longer open
#: (``service.LEASE_MISMATCH``; pinned equal by a test). Any other refusal leaves it open.
_LEASE_MISMATCH = "lease is not yours or no longer open"

ENDED_REASON = "the worker ended the item without complete() or release()"
#: How an item reads once its ending call was refused or never answered: the SDK sends nothing
#: more for it, and its lease expires at the controller.
_UNANSWERED = "ended without the controller's answer"
LEFT_LOOP_REASON = ("the worker left the items() loop while it held the item (an exception "
                    "outside `with item:`, or a break), without complete() or release()")

_ENV = ("LAB_CONTROLLER_URL", "LAB_WORKLOAD_ID", "LAB_WORKER_ID", "LAB_WORKER_TOKEN_FILE")
_STOP_WHY = {
    "paused": "the workload is paused",
    "cancelled": "the workload is cancelled",
    "finished": "the workload is finished",
    "lease_lost": "this worker's lease on an earlier item expired, so the controller is "
                  "ending this worker",
}
# The result layout: lab.openshift.workload.results' constants (pinned equal by a test).
_STAGING, _COMMITTED, _RESULT_JSON, _RESULT_FORMAT = "staging", "committed", "result.json", 1


class WorkloadUnavailable(RuntimeError):
    """The controller refused a call, or could not be reached for a whole lease period.

    ``status`` is the refusal's HTTP status (``None``: the controller was unreachable) and
    ``detail`` the controller's own message (``None`` when there was none)."""

    def __init__(self, message: str, *, status: int | None = None,
                 detail: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail

    @property
    def lease_mismatch(self) -> bool:
        """The lease is not this worker's, or no longer open: nothing is left to end."""
        return self.status == 409 and self.detail == _LEASE_MISMATCH


class _Transient(Exception):
    """A connection error, a timeout or a 5xx: worth another try."""


def _say(line: str) -> None:
    """One line to stderr (the job's log). Never raises: a log line must not end the worker."""
    with contextlib.suppress(Exception):
        sys.stderr.write(f"lab.workload: {line}\n")
        sys.stderr.flush()


def _sdk_version() -> str:
    try:
        return importlib.metadata.version("laboratory")
    except Exception:  # noqa: BLE001 -- a source tree, or odd metadata: the header is advisory
        return "unknown"


def _positive(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    f = float(value)
    return f if math.isfinite(f) and f > 0 else None


# -- the controller channel ------------------------------------------------------------------


class _Channel:
    """The six worker routes over HTTP: ``POST <url>/v1/workloads/<wid>/<verb>`` with the
    workload's worker token. Never through a proxy: the controller is in the cluster."""

    def __init__(self, url: str, wid: str, worker_id: str, token: str) -> None:
        self.url = url.rstrip("/")
        self._base = f"{self.url}/v1/workloads/{wid}/"
        self.worker_id = worker_id
        self._token = token
        self._version = _sdk_version()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def once(self, verb: str, fields: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        """One request. ``_Transient`` for what is worth retrying; a refusal (4xx, or the 503 of
        a workload the controller cannot load: final news, not an outage) raises
        :class:`WorkloadUnavailable` with the controller's message."""
        body = _body(self.worker_id, fields)
        req = urllib.request.Request(
            self._base + verb, data=body, method="POST",
            headers={"Content-Type": "application/json", "X-Lab-Worker-Token": self._token,
                     "X-Lab-Version": self._version})
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            status = e.code
            message, broken = _refusal(e)
            if status >= 500 and not broken:
                raise _Transient(f"HTTP {status}: {message}") from None
            raise WorkloadUnavailable(
                f"the workload controller refused {verb} (HTTP {status}): {message}",
                status=status, detail=message) from None
        except urllib.error.URLError as e:
            raise _Transient(str(e.reason)) from None
        except (OSError, http.client.HTTPException) as e:
            raise _Transient(f"{type(e).__name__}: {e}") from None
        try:
            answer = json.loads(raw)
        except ValueError:
            raise _Transient("its answer was not JSON") from None
        if not isinstance(answer, dict):
            raise _Transient("its answer was not a JSON object")
        return answer

    def call(self, verb: str, fields: dict[str, Any], *, timeout: float,
             retry_for: float) -> dict[str, Any]:
        """:meth:`once`, retried with backoff (0.5 s doubling, at most 10 s apart) for up to
        ``retry_for`` seconds. Every worker call is safe to resend: the controller answers a
        resent one as it answered the first."""
        deadline = time.monotonic() + retry_for
        backoff = BACKOFF_FIRST_S
        while True:
            try:
                return self.once(verb, fields, timeout=timeout)
            except _Transient as e:
                last = str(e)
            left = deadline - time.monotonic()
            if left <= 0:
                raise WorkloadUnavailable(
                    f"cannot reach the workload controller at {self.url} for {retry_for:g}s "
                    f"({verb}: {last}). The controller may be restarting, or a NetworkPolicy "
                    "may block traffic from this pod to it; a result committed before now "
                    "stays on the volume, and the controller checks it when it is back.")
            time.sleep(min(backoff, left))
            backoff = min(backoff * 2, BACKOFF_MAX_S)


def _body(worker_id: str, fields: dict[str, Any]) -> bytes:
    """A worker call's JSON body: exactly what is sent (and what a result's size is checked
    against before it is committed)."""
    return json.dumps({"worker_id": worker_id, **fields}).encode()


def _refusal(e: urllib.error.HTTPError) -> tuple[str, bool]:
    """The controller's message (``{"error": ...}``) and whether it marks the workload
    broken."""
    try:
        raw = e.read()
    except Exception:  # noqa: BLE001 -- the status alone still says what happened
        raw = b""
    finally:
        with contextlib.suppress(Exception):
            e.close()
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("error"), str):
        return data["error"], data.get("broken") is True
    text = raw.decode("utf-8", "replace").strip()[:200]
    return text or (e.reason if isinstance(e.reason, str) else "no message"), False


# -- the heartbeat and the self-fence --------------------------------------------------------


class _Heartbeat(threading.Thread):
    """Keeps one item's lease: a heartbeat every ``heartbeat_s`` from the claim, retried with
    backoff when it does not get through. Once ``lease_ttl_s`` passes without one getting
    through it ends the process (the self-fence). A refused heartbeat (4xx) is not retried: the
    item's ``stop_requested()`` turns true at once, and the fence still counts from the last
    heartbeat that got through."""

    def __init__(self, item: Item, channel: _Channel, *, renewed_at: float) -> None:
        super().__init__(name=f"lab.workload heartbeat {item.key}", daemon=True)
        self._item = item
        self._channel = channel
        self.halt = threading.Event()
        #: Monotonic time of the last renewal that got through (a heartbeat's send time).
        self.last_ok = renewed_at
        self.ok_count = 0

    def run(self) -> None:
        item = self._item
        next_at = self.last_ok + item._heartbeat_s
        backoff = BACKOFF_FIRST_S
        refused = False
        while True:
            fence_at = self.last_ok + item._lease_ttl_s
            wake = fence_at if refused else min(next_at, fence_at)
            if self.halt.wait(max(0.0, wake - time.monotonic())):
                return
            now = time.monotonic()
            if now >= fence_at:
                self._fence()
                return
            try:
                answer = self._channel.once(
                    "heartbeat", {"lease_id": item._lease_id},
                    timeout=max(0.05, min(CALL_TIMEOUT_S, fence_at - now)))
            except WorkloadUnavailable as e:
                refused = True  # never retried (P2-R5); the fence still counts
                if self.halt.is_set():
                    return
                # A 409 while the item is being ended is that ending closing the lease
                # before its answer arrived: nothing to report or stop.
                if not (item._ending and e.status == 409):
                    item._heartbeat_refused(e)
                continue
            except Exception:  # noqa: BLE001 -- _Transient, or anything odd: try again
                next_at = time.monotonic() + backoff
                backoff = min(backoff * 2, BACKOFF_MAX_S)
                continue
            if self.halt.is_set():
                return
            self.last_ok = now
            self.ok_count += 1
            backoff = BACKOFF_FIRST_S
            item._heartbeat_answered(answer)
            next_at = now + item._heartbeat_s

    def _fence(self) -> None:
        if self.halt.is_set():
            return
        item = self._item
        _say(f"self-fence: no heartbeat for item {item.key} (attempt {item.attempt}) reached "
             f"the workload controller for {item._lease_ttl_s:g}s, a whole lease period; the "
             "controller treats this worker as lost, so this process ends now (exit "
             f"{SELF_FENCE_EXIT_CODE}). A result committed before now stays on the volume, "
             "and the controller accepts it if it verifies.")
        with contextlib.suppress(Exception):
            sys.stdout.flush()
        os._exit(SELF_FENCE_EXIT_CODE)


# -- an item ---------------------------------------------------------------------------------


class Item:
    """One claimed item: its parameters, its directories on the shared volume, and the calls
    that end it -- exactly one of :meth:`complete` (or :meth:`commit` then :meth:`ack`),
    :meth:`release` or :meth:`fail`. Use it as a context manager (``with item:``)."""

    def __init__(self, raw: dict[str, Any], *, channel: _Channel, data: Path) -> None:
        self._channel = channel
        self._key = _text(raw, "key")
        self._group = _text(raw, "group")
        self._param_id = _text(raw, "param_id")
        params = raw.get("params")
        if not isinstance(params, dict):
            raise _malformed("params")
        self._params: dict[str, Any] = dict(params)
        attempt = raw.get("attempt")
        if isinstance(attempt, bool) or not isinstance(attempt, int):
            raise _malformed("attempt")
        self._attempt = attempt
        self._lease_id = _text(raw, "lease_id")
        ttl, beat = _positive(raw.get("lease_ttl_s")), _positive(raw.get("heartbeat_s"))
        if ttl is None:
            raise _malformed("lease_ttl_s")
        if beat is None:
            raise _malformed("heartbeat_s")
        self._lease_ttl_s = ttl
        # A few tries inside every lease period, whatever the controller says.
        self._heartbeat_s = min(beat, ttl / 2)
        self._group_dir = _under(data, raw, "group_dir")
        self._ck = _under(data, raw, "checkpoint_dir")
        self._adir = _under(data, raw, "attempt_dir")
        self._ck_staging = self._ck.with_name(self._ck.name + ".staging")
        self._ck_prev = self._ck.with_name(self._ck.name + ".prev")
        self._stop = threading.Event()
        #: "completed", "released", "failed", or _UNANSWERED: ended here, unconfirmed.
        self._resolved: str | None = None
        #: The committed ``result.json``'s listing, ``{name: {"sha256", "bytes"}}``.
        self._committed: dict[str, dict[str, Any]] | None = None
        self._heartbeat: _Heartbeat | None = None
        #: A call that ends the item is under way: a heartbeat refused meanwhile is that call
        #: closing the lease, not news.
        self._ending = False
        #: Why the item could not be ended while its lease may stay open (a refusal other than
        #: a lease mismatch, or no answer at all -- M1): this worker must claim nothing more,
        #: or it could be handed the same attempt again, to run over its dirty ``staging/``.
        #: The lease expires; the controller decides then.
        self._left_open: str | None = None
        #: The end call went unanswered for a lease period: the loop raises (``items()``
        #: raises :class:`WorkloadUnavailable` when the controller cannot be reached).
        self._unreachable: str | None = None
        #: The attempt was already committed when claimed (the controller handed back a lease
        #: this worker holds): it is acknowledged, never run again or failed. ``None`` while
        #: the attempt is fresh; else ``""``, or why its ``result.json`` cannot be read.
        self._handed_back: str | None = None
        #: Monotonic time no end call retries past (set when the heartbeat, and with it the
        #: self-fence, is stopped before the item is ended: the lease's own end).
        self._end_by: float | None = None
        self._recover_checkpoint()
        recorded = raw.get("has_checkpoint") is True
        self._has_checkpoint = recorded and self._ck.is_dir()
        #: Recorded by the controller, not (yet) shown by the volume: :meth:`_await_checkpoint`.
        self._checkpoint_unseen = recorded and not self._has_checkpoint
        committed = self._adir / _COMMITTED
        if os.path.lexists(committed):
            try:
                self._committed = _read_listing(committed)
                self._handed_back = ""
            except (OSError, ValueError) as e:
                self._handed_back = f"{type(e).__name__}: {e}"
            return
        with contextlib.suppress(OSError):  # the controller made it; on a lagging volume, again
            self.output_dir.mkdir(parents=True, exist_ok=True)

    def __repr__(self) -> str:
        return f"Item(key={self.key!r}, attempt={self.attempt})"

    # -- what the application reads ------------------------------------------------------

    @property
    def key(self) -> str:
        """The item's key, ``<group>/<param_id>``."""
        return self._key

    @property
    def group(self) -> str:
        return self._group

    @property
    def param_id(self) -> str:
        return self._param_id

    @property
    def params(self) -> dict[str, Any]:
        """The parameter set's values, as appended."""
        return self._params

    @property
    def attempt(self) -> int:
        """This attempt's number (1 for the first; numbers continue across retries)."""
        return self._attempt

    @property
    def group_dir(self) -> Path:
        """The group's folder on the shared volume, in the application's own format. Only one
        job of a group runs at a time; the lab never undoes what a job writes here."""
        return self._group_dir

    @property
    def output_dir(self) -> Path:
        """Where this attempt's result files go (the attempt's ``staging/``): :meth:`commit`
        makes them the result, all at once."""
        return self._adir / _STAGING

    @property
    def checkpoint_path(self) -> Path:
        """The item's committed checkpoint (when :attr:`has_checkpoint`). Read it; never write
        here -- write the next one into :attr:`checkpoint_dir`."""
        return self._ck

    @property
    def has_checkpoint(self) -> bool:
        """A committed checkpoint exists at :attr:`checkpoint_path` (an earlier attempt's, or
        one this attempt saved)."""
        return self._has_checkpoint

    @property
    def checkpoint_dir(self) -> Path:
        """Where the next checkpoint is written: a staging directory, empty at the claim.
        :meth:`save_checkpoint` commits what is in it. Read the last committed checkpoint from
        :attr:`checkpoint_path`, never from here."""
        self._ck_staging.mkdir(parents=True, exist_ok=True)
        return self._ck_staging

    def stop_requested(self) -> bool:
        """True once the controller asked this worker to stop (the workload was paused or
        cancelled, or this worker no longer holds the item's lease), or once the lab asked the
        job to stop (the window is closing). Check it at safe points; then save a checkpoint
        and :meth:`release` the item -- or finish it, if that is quicker."""
        return self._stop.is_set() or _lab_stop_requested()

    # -- what the application calls ------------------------------------------------------

    def save_checkpoint(self) -> None:
        """Commit :attr:`checkpoint_dir` as the item's checkpoint: fsync its files, rename it
        over :attr:`checkpoint_path` (the previous checkpoint is kept until that rename), then
        tell the controller. The next attempt -- after a release, a pause or a lost worker --
        starts with ``has_checkpoint`` true."""
        self._require_open("save_checkpoint")
        staging, ck, prev = self.checkpoint_dir, self.checkpoint_path, self._ck_prev
        _sync_tree(staging)
        if prev.exists() or prev.is_symlink():
            _remove(prev)
        if ck.exists() or ck.is_symlink():
            os.rename(ck, prev)
        os.rename(staging, ck)
        _fsync_dir(ck.parent)
        with contextlib.suppress(OSError):
            _remove(prev)
        self._has_checkpoint = True
        self._call("checkpoint", {"lease_id": self._lease_id})

    def release(self, reason: str | None = None) -> None:
        """Give the item back without using an attempt: it is queued again, and the next attempt
        resumes from its checkpoint if one was saved. For a window close or a pause; an item
        released at two window closes without ever saving a checkpoint fails."""
        self._require_open("release")
        self._refuse_after_commit("release")
        if reason is None:
            reason = self._stop_reason()
        fields: dict[str, Any] = {"lease_id": self._lease_id,
                                  "checkpointed": self._has_checkpoint}
        if reason is not None:
            fields["reason"] = reason[:REASON_MAX]
        self._end("release", fields, "released")

    def commit(self) -> dict[str, str]:
        """Commit :attr:`output_dir` as this attempt's result: fsync its files, write
        ``result.json``, rename ``staging/`` to ``committed/``. Returns ``{name: sha256}``.
        Once committed, the result is acknowledged even if the body then raises -- a completed
        result is never failed. A second call returns the same checksums.

        A result the controller would refuse is refused here, before anything is committed
        (``ValueError`` naming the limit): more than :data:`RESULT_FILES_MAX` files, or so many
        names that ``complete`` would exceed :data:`MAX_WORKER_BYTES`."""
        if self._committed is None:
            self._require_open("commit")
            self._committed = _commit_staging(self._adir, check=self._check_count,
                                              check_listing=self._check_body)
        return _sums(self._committed)

    def ack(self, checksums: dict[str, str] | None = None) -> None:
        """Tell the controller the result is committed (``complete``, with the committed
        ``result.json``'s listing). It verifies every file before it accepts the result; one it
        cannot see yet is checked again within its grace. A result it does not accept is
        reported on stderr, not raised: the item is ended either way. ``checksums``, when
        given, must be what :meth:`commit` returned (``ValueError`` otherwise, before anything
        is sent)."""
        self._require_open("ack")
        if self._committed is None:
            raise RuntimeError(f"item {self.key} (attempt {self.attempt}) has no committed "
                               "result: call commit() (or complete()) first")
        if checksums is not None and dict(checksums) != _sums(self._committed):
            raise ValueError(f"item {self.key} (attempt {self.attempt}): these are not the "
                             "checksums commit() returned; ack() acknowledges the committed "
                             "result as it is")
        # Refused or unanswered, its lease is left to expire: the controller then accepts a
        # committed result if it verifies.
        answer = self._end("complete", {"lease_id": self._lease_id, "files": self._committed},
                           "completed", timeout=LONG_CALL_TIMEOUT_S)
        if answer.get("accepted") is True or answer.get("pending") is True:
            return
        _say(f"the result of item {self.key} (attempt {self.attempt}) was not accepted: "
             f"{answer.get('reason') or 'the controller gave no reason'}.")

    def complete(self) -> None:
        """:meth:`commit`, then :meth:`ack`."""
        self.ack(self.commit())

    def fail(self, reason: str) -> None:
        """End this attempt as failed with ``reason``: the item is queued again, or fails at its
        attempt limit."""
        self._require_open("fail")
        self._refuse_after_commit("fail")
        self._end("fail", {"lease_id": self._lease_id, "reason": str(reason)[:REASON_MAX]},
                  "failed")

    # -- the context manager -------------------------------------------------------------

    def __enter__(self) -> Item:
        return self

    def __exit__(self, et: type[BaseException] | None, e: BaseException | None,
                 tb: TracebackType | None) -> bool:
        """An exception fails the item (``"<Type>: <message>"``) and is suppressed, so the loop
        goes on -- except an interrupt or ``SystemExit``, which still fails the item and then
        propagates. Ending without an exception and without resolving fails the item too. A
        committed result is acknowledged instead, in both cases."""
        if e is None:
            self._end_unresolved(ENDED_REASON)
            return False
        if self._resolved is not None:
            what = f"raised after it was {self._resolved}"
        elif self._committed is not None:
            what = "raised after its result was committed (the result is kept)"
        else:
            what = "failed"
        then = "; the loop goes on to the next item" if isinstance(e, Exception) else ""
        # The researcher's error first: ending the item may wait on the controller for a lease
        # period, and the self-fence may end the process meanwhile.
        _say(f"item {self.key} (attempt {self.attempt}) {what}: {type(e).__name__}: {e}{then}")
        with contextlib.suppress(Exception):
            sys.stderr.write("".join(traceback.format_exception(et, e, tb)))
            sys.stderr.flush()
        self._end_unresolved(f"{type(e).__name__}: {e}")
        return isinstance(e, Exception)

    # -- internals -----------------------------------------------------------------------

    def _call(self, verb: str, fields: dict[str, Any], *,
              timeout: float = CALL_TIMEOUT_S) -> dict[str, Any]:
        retry_for = self._lease_ttl_s
        if self._end_by is not None:  # no fence bounds this process any more: the lease does
            left = self._end_by - time.monotonic()
            retry_for = max(0.0, min(retry_for, left))
            timeout = max(0.05, min(timeout, left))
        return self._channel.call(verb, fields, timeout=timeout, retry_for=retry_for)

    def _await_checkpoint(self) -> None:
        """M2: the claim records a checkpoint the volume does not show yet (a network volume
        may show a fresh directory late): look again for up to CHECKPOINT_WAIT_S, then say so
        once and start from the beginning."""
        if not self._checkpoint_unseen:
            return
        deadline = time.monotonic() + CHECKPOINT_WAIT_S
        while not self._ck.is_dir():
            left = deadline - time.monotonic()
            if left <= 0 or self._stop.is_set() or _lab_stop_requested():
                _say(f"item {self.key}: the controller records a checkpoint, but "
                     f"{self.checkpoint_path} is not there (looked for "
                     f"{CHECKPOINT_WAIT_S:g}s); the item starts from the beginning.")
                return
            time.sleep(min(CHECKPOINT_POLL_S, left))
        self._has_checkpoint = True
        self._checkpoint_unseen = False

    def _end(self, verb: str, fields: dict[str, Any], how: str, *,
             timeout: float = CALL_TIMEOUT_S) -> dict[str, Any]:
        """The call that ends the item (``complete``, ``release`` or ``fail``). Answered, the
        item is ``how``; refused or unanswered, it is ended here all the same (the SDK sends
        nothing more for it) -- and anything but a lease mismatch may leave its lease open, so
        the loop claims nothing more (:attr:`_left_open`)."""
        self._ending = True
        try:
            answer = self._call(verb, fields, timeout=timeout)
        except WorkloadUnavailable as e:
            # Refused (but for a lease mismatch: then it is not ours) or unanswered (M1), the
            # lease may still be open: claiming again could hand the same attempt back.
            if not e.lease_mismatch:
                self._left_open = str(e)
                if e.status is None:  # unanswered: the controller could not be reached
                    self._unreachable = str(e)
            self._resolve(_UNANSWERED)
            raise
        except BaseException:
            self._resolve(_UNANSWERED)
            raise
        self._resolve(how)
        return answer

    def _check_count(self, names: list[str]) -> None:
        """Refuse a result with more files than the controller takes, before any is read."""
        if len(names) > RESULT_FILES_MAX:
            raise ValueError(
                f"this result has {len(names):,} files; a workload result holds at most "
                f"{RESULT_FILES_MAX:,} — write bulky outputs to item.group_dir or pack them "
                "into one file")

    def _check_body(self, listing: dict[str, dict[str, Any]]) -> None:
        """Refuse a result whose ``complete`` -- exactly this request -- the controller would
        refuse as too big, before ``result.json`` is written."""
        size = len(_body(self._channel.worker_id, {"lease_id": self._lease_id,
                                                   "files": listing}))
        if size > MAX_WORKER_BYTES:
            raise ValueError(
                f"this result's {len(listing):,} file names make its complete request "
                f"{size:,} bytes; the controller takes at most {MAX_WORKER_BYTES:,} — use "
                "shorter names, or pack the files into one")

    def _require_open(self, what: str) -> None:
        if self._resolved is not None:
            raise RuntimeError(f"item {self.key} (attempt {self.attempt}) was already "
                               f"{self._resolved}; {what}() cannot change that. complete(), "
                               "release() and fail() end an item once.")

    def _refuse_after_commit(self, what: str) -> None:
        if self._committed is not None:
            raise RuntimeError(
                f"item {self.key} (attempt {self.attempt}): its result is already committed, "
                f"so {what}() would throw a completed result away. Call ack() with the "
                "checksums commit() returned (or just let the item end: the SDK acknowledges "
                "it).")

    def _stop_reason(self) -> str | None:
        if self._stop.is_set():
            return "the controller asked the worker to stop"
        if _lab_stop_requested():
            return "the lab asked the job to stop (the window is closing)"
        return None

    def _resolve(self, how: str) -> None:
        if self._resolved is None:
            self._resolved = how
        self._stop_heartbeat()

    def _end_unresolved(self, reason: str) -> None:
        """End an item the application left unresolved: a committed result is acknowledged,
        anything else failed with ``reason``. A refusal or an outage is reported on stderr,
        never raised; the loop then claims nothing more (:attr:`_left_open`)."""
        if self._resolved is not None:
            return
        try:
            if self._committed is not None:
                _say(f"item {self.key} (attempt {self.attempt}) was committed but not "
                     "acknowledged; acknowledging it now.")
                self.ack()
            else:
                self.fail(reason)
        except WorkloadUnavailable as e:
            _say(f"could not end item {self.key} (attempt {self.attempt}): {e}")
        except Exception as e:  # noqa: BLE001 -- never raise out of a context manager's exit
            _say(f"could not end item {self.key} (attempt {self.attempt}): "
                 f"{type(e).__name__}: {e}")
            self._resolve(_UNANSWERED)

    def _settle_handed_back(self) -> None:
        """The controller handed back an attempt this worker already committed (its earlier
        acknowledgement never got through): acknowledge the result, never run it again or
        fail it. A ``result.json`` that cannot be read is left for the controller to check
        when the lease expires."""
        if self._handed_back:
            self._left_open = (f"it came back already committed, and its {_RESULT_JSON} cannot "
                               f"be read ({self._handed_back})")
            self._resolve(_UNANSWERED)
            return
        _say(f"item {self.key} (attempt {self.attempt}) came back from the controller already "
             "committed (an earlier acknowledgement did not get through); acknowledging its "
             "result, not running it again.")
        try:
            self.ack()
        except WorkloadUnavailable as e:
            _say(f"could not end item {self.key} (attempt {self.attempt}): {e}")

    def _recover_checkpoint(self) -> None:
        """Tidy what an earlier attempt's checkpoint save left. Safe: nobody else writes here
        -- an item has one lease, and a group with a lost worker is not handed out again until
        that worker is gone."""
        ck, prev, staging = self.checkpoint_path, self._ck_prev, self._ck_staging
        try:
            if prev.exists():
                if not ck.exists():  # the save stopped between its two renames
                    os.rename(prev, ck)
                    _fsync_dir(ck.parent)
                    _say(f"item {self.key}: an earlier checkpoint save stopped half-way; "
                         "the checkpoint before it is restored.")
                else:
                    _remove(prev)
            if staging.exists() or staging.is_symlink():
                _remove(staging)  # an unfinished save: never a checkpoint
        except OSError as e:
            _say(f"item {self.key}: could not tidy its checkpoint directory: {e}")

    def _start_heartbeat(self, renewed_at: float) -> None:
        self._heartbeat = _Heartbeat(self, self._channel, renewed_at=renewed_at)
        self._heartbeat.start()

    def _stop_heartbeat(self, join_s: float = 1.0) -> None:
        """Stop this item's heartbeat (a test hook too: it simulates the worker's death)."""
        hb = self._heartbeat
        if hb is None:
            return
        hb.halt.set()
        if hb.is_alive() and hb is not threading.current_thread():
            hb.join(join_s)

    def _heartbeat_alive(self) -> bool:
        return self._heartbeat is not None and self._heartbeat.is_alive()

    def _heartbeats_ok(self) -> int:
        return self._heartbeat.ok_count if self._heartbeat is not None else 0

    def _heartbeat_answered(self, answer: dict[str, Any]) -> None:
        ttl = _positive(answer.get("lease_ttl_s"))
        if ttl is not None:
            self._lease_ttl_s = ttl
        # A stop while the item is being ended is that ending (P2-R24: a heartbeat on a result
        # handed in answers stop): nothing to report.
        if answer.get("action") == "stop" and not self._stop.is_set() and not self._ending:
            self._stop.set()
            _say(f"the controller asks this worker to stop (the workload was paused or "
                 f"cancelled): stop_requested() is now true for item {self.key}. Save a "
                 "checkpoint if there is one to save, then release() the item.")

    def _heartbeat_refused(self, e: WorkloadUnavailable) -> None:
        self._stop.set()
        _say(f"the heartbeat for item {self.key} was refused: {e}. This worker no longer "
             f"holds the item's lease (attempt {self.attempt}); stop_requested() is now "
             "true -- stop work on it.")


def _malformed(name: str) -> WorkloadUnavailable:
    return WorkloadUnavailable(
        f"the controller's claim answer has no valid {name!r}: this lab's worker SDK and the "
        "controller may not match (`lab openshift setup` installs the controller this lab "
        "version expects).")


def _text(raw: dict[str, Any], name: str) -> str:
    value = raw.get(name)
    if not isinstance(value, str) or not value:
        raise _malformed(name)
    return value


def _under(data: Path, raw: dict[str, Any], name: str) -> Path:
    """A path the controller sent, relative to the volume's root, under ``LAB_DATA``."""
    rel = PurePosixPath(_text(raw, name))
    if rel.is_absolute() or ".." in rel.parts:
        raise _malformed(name)
    return data.joinpath(*rel.parts)


# -- the loop --------------------------------------------------------------------------------


def _idle_period(idle_exit_s: float | None) -> float:
    if idle_exit_s is not None:
        if not math.isfinite(idle_exit_s) or idle_exit_s < 0:
            raise ValueError(f"idle_exit_s must be a number of seconds >= 0, not {idle_exit_s}")
        return float(idle_exit_s)
    raw = os.environ.get("LAB_WORKLOAD_IDLE_S", "").strip()
    if not raw:
        return IDLE_EXIT_S
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if not math.isfinite(value) or value < 0:
        _say(f"LAB_WORKLOAD_IDLE_S={raw!r} is not a number of seconds >= 0; using "
             f"{IDLE_EXIT_S:g}s.")
        return IDLE_EXIT_S
    return value


def _connect() -> tuple[_Channel, Path]:
    for name in _ENV:
        if not os.environ.get(name):
            raise WorkloadUnavailable(
                f"{name} is not set: lab.workload.items() runs inside a workload's worker job, "
                "where the controller sets it (a workload started with `lab workload create`). "
                "It does not run under `lab submit` or outside the cluster.")
    url = os.environ["LAB_CONTROLLER_URL"]
    if not url.startswith(("http://", "https://")):
        raise WorkloadUnavailable(f"LAB_CONTROLLER_URL must be an http(s) URL, not {url!r}.")
    token_file = os.environ["LAB_WORKER_TOKEN_FILE"]
    try:
        token = Path(token_file).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError) as e:
        why = e.strerror if isinstance(e, OSError) and e.strerror else type(e).__name__
        raise WorkloadUnavailable(
            f"cannot read the worker token at {token_file} (LAB_WORKER_TOKEN_FILE): {why}. "
            "The controller writes it on the shared volume when the workload is created; is "
            "the volume mounted?") from None
    if not token:
        raise WorkloadUnavailable(f"the worker token at {token_file} (LAB_WORKER_TOKEN_FILE) "
                                  "is empty.")
    channel = _Channel(url, os.environ["LAB_WORKLOAD_ID"], os.environ["LAB_WORKER_ID"], token)
    return channel, Path(os.environ.get("LAB_DATA") or DEFAULT_DATA)


def items(*, idle_exit_s: float | None = None) -> Iterator[Item]:
    """The workload's items, claimed one at a time from the controller (each claim long-polls
    while there is nothing to hand out). Each item's lease is kept by a heartbeat thread from
    its claim until it is ended. An item still unresolved when the loop asks for the next one is
    failed (its result acknowledged instead, if it was committed).

    Ends when the controller says stop (paused, cancelled, finished, or this worker's lease
    expired), when the lab asks the job to stop, or after ``idle_exit_s`` (default
    :data:`IDLE_EXIT_S`, or ``LAB_WORKLOAD_IDLE_S``) with nothing to claim. Raises
    :class:`WorkloadUnavailable` when the controller refuses this worker or cannot be reached
    for a lease period."""
    idle = _idle_period(idle_exit_s)
    channel, data = _connect()
    ttl = DEFAULT_LEASE_TTL_S
    held: Item | None = None
    idle_since = time.monotonic()
    claimed = False  # a claim was made since the idle period began: at least one always is
    try:
        while True:
            if _lab_stop_requested():
                _say("the lab asked this job to stop (its window is closing, or it was "
                     "cancelled); this worker claims nothing more.")
                return
            left = idle - (time.monotonic() - idle_since)
            if left <= 0 and claimed:
                _say(f"nothing to claim for {idle:g}s; this worker exits.")
                return
            wait = min(CLAIM_WAIT_S, max(0.0, left))
            sent = time.monotonic()
            answer = channel.call("claim", {"max_items": 1, "wait_s": wait},
                                  timeout=wait + CALL_TIMEOUT_S, retry_for=ttl)
            arrived = time.monotonic()
            claimed = True
            if answer.get("stop") is True:
                why = str(answer.get("reason") or "no reason given")
                _say(f"the controller says stop: {_STOP_WHY.get(why, why)}; this worker "
                     "exits.")
                return
            raw = answer.get("item")
            if raw is None:  # nothing to hand out, the window is shut, or the worker limit
                if arrived - sent < wait / 2:  # an early empty answer: never a busy loop
                    time.sleep(min(1.0, max(0.0, wait - (arrived - sent))))
                continue
            if not isinstance(raw, dict):
                raise _malformed("item")
            held = Item(raw, channel=channel, data=data)
            ttl = held._lease_ttl_s
            # The claim renewed the lease by the time its answer arrived (a long-poll's send
            # time says nothing about when the item was granted).
            held._start_heartbeat(renewed_at=arrived)
            held._await_checkpoint()  # under the heartbeat: the wait may be a minute
            if held._handed_back is not None:
                held._settle_handed_back()  # committed already: never run again, never failed
            else:
                yield held
                held._end_unresolved(ENDED_REASON)
            ttl = held._lease_ttl_s
            if held._left_open is not None:
                # Claiming again would hand this worker the same attempt back.
                _say(f"item {held.key} (attempt {held.attempt}) could not be ended: "
                     f"{held._left_open}. Its lease stays open, so this worker claims nothing "
                     f"more and exits; when the lease expires (about {ttl:g}s) the controller "
                     "checks the attempt: a committed result is accepted if it verifies, "
                     "anything else is retried.")
                unreachable, held = held._unreachable, None
                if unreachable is not None:  # as a claim that cannot reach it would
                    raise WorkloadUnavailable(unreachable)
                return
            held = None
            idle_since = time.monotonic()
            claimed = False
    finally:
        if held is not None and held._resolved is None:
            # Closed: a break, or an exception outside `with item:`, which the generator
            # cannot see. The heartbeat stops first, so that the self-fence cannot end the
            # process before Python prints that exception.
            _say(f"the items() loop was left while item {held.key} (attempt {held.attempt}) "
                 "was unresolved (a break, or an exception outside `with item:`, printed "
                 "after this); ending the item now.")
            held._stop_heartbeat()
            hb = held._heartbeat
            if hb is not None:  # the fence is gone with it: the end call stops by the lease's end
                held._end_by = hb.last_ok + held._lease_ttl_s
            held._end_unresolved(LEFT_LOOP_REASON)


# -- files: the commit, and fsync ------------------------------------------------------------


def _fsync_dir(path: Path) -> None:
    with contextlib.suppress(OSError):  # some filesystems refuse a directory fsync
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _open_regular(path: Path) -> int:
    """An fd on ``path`` only if it is a regular file: never through a link, never blocking on a
    FIFO. ``ValueError`` otherwise."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("not a regular file")
    return fd


def _hash(path: Path, *, sync: bool = False) -> tuple[str, int]:
    fd = _open_regular(path)
    try:
        h, size = hashlib.sha256(), 0
        while chunk := os.read(fd, 1 << 20):
            h.update(chunk)
            size += len(chunk)
        if sync:
            os.fsync(fd)
        return h.hexdigest(), size
    finally:
        os.close(fd)


def _walk(top: Path) -> tuple[list[tuple[str, Path]], list[Path]]:
    """Every regular file under ``top`` (relative POSIX name, path) and every directory. A link
    or special file raises ``ValueError`` naming it; nothing is followed."""
    files: list[tuple[str, Path]] = []
    dirs = [top]

    def fail(e: OSError) -> None:
        raise e

    for root, dirnames, filenames in os.walk(top, onerror=fail):
        for name in sorted(dirnames) + sorted(filenames):
            p = Path(root, name)
            rel = p.relative_to(top).as_posix()
            mode = p.lstat().st_mode
            if stat.S_ISDIR(mode):
                dirs.append(p)
            elif stat.S_ISREG(mode):
                files.append((rel, p))
            else:
                raise ValueError(f"{rel!r} is a link or special file; a result holds regular "
                                 "files only")
    return files, dirs


def _render_result_json(listing: dict[str, dict[str, Any]]) -> bytes:
    """``result.json``'s exact bytes: the controller hashes a ``complete``'s listing with its own
    copy (``results.render_result_json``; a test pins the two equal), so never change one
    alone."""
    return json.dumps({"format": _RESULT_FORMAT, "files": listing}, sort_keys=True,
                      indent=1).encode("utf-8")


def _sums(listing: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {name: str(entry["sha256"]) for name, entry in listing.items()}


def _commit_staging(adir: Path, *,
                    check: Callable[[list[str]], None] | None = None,
                    check_listing: Callable[[dict[str, dict[str, Any]]], None] | None = None,
                    ) -> dict[str, dict[str, Any]]:
    """Commit ``adir/staging``: fsync its files, write ``result.json``, rename it to
    ``committed`` (atomic), and return its listing ``{name: {"sha256", "bytes"}}``. Never
    replaces a committed result. The same layout as ``lab.openshift.workload.results.
    commit_staging`` (a test pins it). ``check`` sees the file names first and
    ``check_listing`` the listing once hashed; either may refuse: then nothing is written."""
    staging, committed = adir / _STAGING, adir / _COMMITTED
    if committed.exists():
        raise FileExistsError(f"{committed} exists: an attempt is committed once")
    if staging.is_symlink():
        raise ValueError(f"{_STAGING} is a link; commit a real directory")
    found, dirs = _walk(staging)
    if check is not None:
        check([rel for rel, _ in found])
    listing: dict[str, dict[str, Any]] = {}
    for rel, p in found:
        if rel == _RESULT_JSON:
            raise ValueError(f"{_RESULT_JSON} is written by the commit; name the file otherwise")
        digest, size = _hash(p, sync=True)
        listing[rel] = {"sha256": digest, "bytes": size}
    if check_listing is not None:
        check_listing(listing)
    with open(staging / _RESULT_JSON, "xb") as f:
        f.write(_render_result_json(listing))
        f.flush()
        os.fsync(f.fileno())
    for d in reversed(dirs):
        _fsync_dir(d)
    os.rename(staging, committed)
    _fsync_dir(adir)
    return listing


def _read_listing(committed: Path) -> dict[str, dict[str, Any]]:
    """A committed result's ``result.json`` listing, ``{name: {"sha256", "bytes"}}`` (the
    controller's own reading). ``OSError`` or ``ValueError`` when it cannot be read or is not
    one."""
    fd = _open_regular(committed / _RESULT_JSON)
    with os.fdopen(fd, "rb") as f:
        data = json.loads(f.read())
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        raise ValueError(f"{_RESULT_JSON} has no files mapping")
    out: dict[str, dict[str, Any]] = {}
    for name, entry in files.items():
        digest = entry.get("sha256") if isinstance(entry, dict) else None
        if not isinstance(digest, str):
            raise ValueError(f"{_RESULT_JSON} has no sha256 for {name!r}")
        out[str(name)] = dict(entry)
    return out


def _sync_tree(top: Path) -> None:
    """fsync every regular file and directory under ``top`` (links are not followed)."""
    for root, _dirs, files in os.walk(top):
        for name in files:
            p = Path(root, name)
            if not stat.S_ISREG(p.lstat().st_mode):
                continue  # a link or special file: nothing of ours to sync
            fd = _open_regular(p)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        _fsync_dir(Path(root))


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


__all__ = ["IDLE_EXIT_S", "SELF_FENCE_EXIT_CODE", "Item", "WorkloadUnavailable", "items"]
