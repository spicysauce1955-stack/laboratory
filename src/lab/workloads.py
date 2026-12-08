"""Workloads, laptop side: create a tracked, growing set of work items under one ID and read it back.

A thin library over the controller's ``/v1/workloads`` routes (:mod:`lab.openshift.workload`); the
CLI and MCP tools wrap it. **The workload ID alone is enough to read one**: ``create`` writes a
small pointer file (``<home>/workloads/<wid>.json``) recording the cluster it went to, and a read
with no pointer (a workload made on another machine) goes to the backend's own client (``LAB_OCP_
CONTEXT`` / the current context). The library never writes stdout; notes go to stderr.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from pydantic import BaseModel, ValidationError

import lab
from lab import events
from lab._util import atomic_write_text, now, parse_duration
from lab.core import LabError, openshift_request, resolve_backend_profile
from lab.manifest import capture_diff, current_commit, is_dirty, uv_lock_sha256
from lab.models import CodeRef, ResourceRequest
from lab.openshift import client as ocp_client
from lab.openshift.client import (
    ControllerClient,
    ControllerError,
    ControllerUnavailable,
    JobTarget,
    OcpAuthError,
    OcpContextError,
)
from lab.openshift.workload.model import (
    AppendRequest,
    WorkloadSpec,
    check_name,
    check_workload_id,
    new_workload_id,
)
from lab.openshift.workload.results import COMMITTED, RESULT_JSON, attempt_dir, parse_listing
from lab.openshift.workload.service import ITEMS_PAGE_MAX
from lab.scheduler.skew import parse_version

if TYPE_CHECKING:
    from lab.backends.openshift import OpenShiftBackend

POLL_FLOOR_S = 30.0
#: Items per manifest page when the library walks the whole manifest.
MANIFEST_PAGE = ITEMS_PAGE_MAX
#: How long a write waits for the controller's ``/healthz`` before going ahead unchecked (C-5).
VERSION_CHECK_TIMEOUT_S = 15.0
#: How many results ``results --to`` fetches at once unless ``LAB_OCP_FETCH_CONCURRENCY`` says
#: otherwise (L-5). Every controller request opens its own port-forward tunnel (~0.8 s live), so
#: one result at a time ran at ~0.6 results/s; each result is its own folder, so they overlap.
DEFAULT_FETCH_CONCURRENCY = 8
#: The most it may say: each result under way holds a port-forward (a websocket, its threads and
#: a few file descriptors -- macOS allows 256 by default) and one ``pods/portforward`` upgrade on
#: a shared API server.
MAX_FETCH_CONCURRENCY = 32
FETCH_CONCURRENCY_ENV = "LAB_OCP_FETCH_CONCURRENCY"


class WorkloadPointer(BaseModel):
    """Where a workload this machine created lives (``<home>/workloads/<wid>.json``)."""

    workload_id: str
    context: str | None = None
    namespace: str
    api_host: str | None = None
    name: str | None = None
    created_at: datetime


class WaitTimeout(LabError):
    """``wait`` ran out of time; ``status`` is the last status read (``{}`` when none was)."""

    def __init__(self, message: str, status: dict[str, Any]) -> None:
        super().__init__(message)
        self.status = status


class RequestIdMismatch(LabError):
    """A ``request_id`` argument that disagrees with the one inside the request."""


class WaitArgError(LabError):
    """A ``wait`` argument the shells refuse before any call (a usage error)."""


class WaitArgs(NamedTuple):
    until: Literal["caught_up", "finished"]
    timeout_s: float | None
    poll_s: float


def wait_args(until: str, timeout: str | float | None, poll: str | float | None) -> WaitArgs:
    """The ``wait`` arguments as both shells take them (``--until caught-up|finished``, a
    duration or seconds for the timeout and the poll), checked and converted in one place: the
    CLI and the MCP tool must not disagree about what they accept (M-9)."""
    targets: dict[str, Literal["caught_up", "finished"]] = {
        "caught-up": "caught_up", "finished": "finished"}
    target = targets.get(until)
    if target is None:
        raise WaitArgError(f"until must be caught-up or finished (got {until!r})")
    try:
        timeout_s = parse_duration(timeout)
        poll_s = parse_duration(poll)
    except ValueError as e:
        raise WaitArgError(f"bad duration: {e}") from None
    return WaitArgs(target, timeout_s, POLL_FLOOR_S if poll_s is None else poll_s)


def apply_request_id(request: dict[str, Any], request_id: str | None) -> dict[str, Any]:
    """The request with ``request_id`` filled in, or unchanged when none was given; a request
    that already carries a different one is refused (shared by the CLI and MCP shells)."""
    body = dict(request)
    if request_id is not None:
        if body.get("request_id") not in (None, request_id):
            raise RequestIdMismatch(
                f"request_id {request_id!r} differs from the request's {body['request_id']!r}")
        body["request_id"] = request_id
    return body


def create_resources(
    *, accelerators: str | None, cpus: int | None, memory: str | None,
    mount: list[str] | None, secret_env: list[str] | None,
) -> ResourceRequest:
    """The create flags as the OpenShift ``ResourceRequest`` ``submit`` would build for them."""
    _, resources = resolve_backend_profile("openshift", ResourceRequest(
        cpus=cpus, memory=memory, accelerators=accelerators,
        openshift=openshift_request(mount, secret_env, None)))
    return resources


def _fields(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())


def _result_dir(to: Path, row: dict[str, Any]) -> Path:
    """Where ``results --to`` puts ``row``'s result: ``to/<group>/<param_id>``. Both come from
    the controller, so each is checked to stay inside ``to``."""
    try:
        group = check_name(str(row["group"]), "group")
        param_id = check_name(str(row["param_id"]), "param_id")
    except ValueError as e:
        raise LabError(f"refusing to download the result of {row.get('key')!r}: {e}") from None
    return to.joinpath(group, param_id)


def _result_path(leaf: Path, row: dict[str, Any], name: str) -> Path:
    """Where ``results --to`` puts ``row``'s file ``name`` (a name ``result.json`` lists):
    under ``leaf``, checked to stay there."""
    parts = name.split("/")
    if ("\x00" in name or name == RESULT_JSON
            or any(p in ("", ".", "..") for p in parts)):
        raise LabError(f"refusing to download result file {name!r} of {row.get('key')!r}: not "
                       "a plain relative path inside the result")
    return leaf.joinpath(*parts)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
    except OSError as e:
        raise LabError(f"cannot read {path} on this machine: {e.strerror or e}") from None
    return h.hexdigest()


def _fetch_verified(client: ControllerClient, wid: str, row: dict[str, Any], rel: str,
                    dest: Path, digest: str, *, what: str) -> bool:
    """Make ``dest`` hold the accepted bytes of ``rel`` (whose sha256 is ``digest``): ``False``
    when they were already there, ``True`` once fetched through a ``.unverified`` file,
    checked, and renamed into place. A file there that differs is never overwritten."""
    if dest.exists() or dest.is_symlink():
        if _sha256_file(dest) == digest:
            return False
        raise LabError(
            f"{dest} is already there and is not {row['key']}'s {what} (its sha256 differs); "
            "nothing is overwritten -- move it away and run this again")
    part = dest.with_name(f".{dest.name}.unverified")
    try:
        client.workload_file(wid, rel, part)
        got = _sha256_file(part)
        if got != digest:
            raise LabError(
                f"{row['key']}: the downloaded {what} does not match its accepted sha256 "
                f"(expected {digest}, got {got}), so it was not kept. Run this again; if it "
                "repeats, the file on the volume changed after it was accepted")
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)
    return True


def _fetch_concurrency() -> int:
    """``LAB_OCP_FETCH_CONCURRENCY`` (blank: unset, :data:`DEFAULT_FETCH_CONCURRENCY`); anything
    but a whole number from 1 to :data:`MAX_FETCH_CONCURRENCY` is refused, naming the
    variable."""
    raw = (os.environ.get(FETCH_CONCURRENCY_ENV) or "").strip()
    if not raw:
        return DEFAULT_FETCH_CONCURRENCY
    try:
        n = int(raw)
    except ValueError:
        n = 0
    if not 1 <= n <= MAX_FETCH_CONCURRENCY:
        raise LabError(
            f"{FETCH_CONCURRENCY_ENV}={raw[:40]!r} is not a whole number from 1 to "
            f"{MAX_FETCH_CONCURRENCY}: it is how many results `results --to` fetches at once "
            f"(default {DEFAULT_FETCH_CONCURRENCY}; 1 fetches one at a time)")
    return n


def _result_json(client: ControllerClient, wid: str, row: dict[str, Any], rel: str,
                 dest: Path) -> dict[str, dict[str, Any]]:
    """``row``'s ``result.json`` -- the link between the ledger's digest and the files --
    fetched (or found at ``dest``), checked against ``result_sha256`` and parsed from the same
    bytes, then kept at ``dest``. What does not match is never kept or overwritten."""
    digest = str(row["result_sha256"])
    what = f"{RESULT_JSON} (its result_sha256)"
    src = dest if dest.exists() or dest.is_symlink() else dest.with_name(
        f".{dest.name}.unverified")
    try:
        if src is not dest:
            client.workload_file(wid, rel, src)
        try:
            raw = src.read_bytes()
        except OSError as e:
            raise LabError(f"cannot read {src} on this machine: {e.strerror or e}") from None
        got = hashlib.sha256(raw).hexdigest()
        if got != digest:
            if src is dest:
                raise LabError(
                    f"{dest} is already there and is not {row['key']}'s {what} (its sha256 "
                    "differs); nothing is overwritten -- move it away and run this again")
            raise LabError(
                f"{row['key']}: the downloaded {what} does not match the manifest's "
                f"result_sha256 (expected {digest}, got {got}), so none of its files is "
                "fetched. Run this again; if it repeats, the result on the volume changed "
                "after it was accepted")
        try:
            listing = parse_listing(raw)
        except ValueError as e:
            raise LabError(f"{row['key']}: its {RESULT_JSON} cannot be read: {e}") from None
        if src is not dest:
            os.replace(src, dest)
    finally:
        if src is not dest:
            src.unlink(missing_ok=True)
    return listing


class _Stopped(Exception):
    """A result left between two requests because ``stop`` was set (another result failed, or
    Ctrl-C): not a failure of its own. Never leaves :meth:`Workloads._download`."""


def _download_one(client: ControllerClient, wid: str, row: dict[str, Any], leaf: Path,
                  stop: threading.Event | None = None) -> tuple[int, int]:
    """Fetch and verify one result into ``leaf``: its ``result.json``, then each file it lists
    (every name checked before any is fetched). Returns (files fetched, files already present).
    With ``stop``, it is looked at before ``result.json`` and before each file, and once set
    the result is left there (:class:`_Stopped`): what is in place is verified, a re-run
    finishes the rest, and a Ctrl-C waits for the requests in flight, not for whole results
    (review I-2: a result lists up to 10,000 files)."""

    def check() -> None:
        if stop is not None and stop.is_set():
            raise _Stopped

    base = (attempt_dir(Path(), row["key"], int(row["attempt"])) / COMMITTED).as_posix()
    check()
    leaf.mkdir(parents=True, exist_ok=True)
    listing = _result_json(client, wid, row, f"{base}/{RESULT_JSON}", leaf / RESULT_JSON)
    files = [(name, str(entry["sha256"]), _result_path(leaf, row, name))
             for name, entry in sorted(listing.items())]
    fetched = present = 0
    for name, digest, dest in files:
        check()
        if _fetch_verified(client, wid, row, f"{base}/{name}", dest, digest, what=name):
            fetched += 1
        else:
            present += 1
    return fetched, present


def _units(leaves: list[Path]) -> list[list[int]]:
    """The indexes of ``leaves`` as units of work, in row order: leaves that are one folder on a
    case-insensitive filesystem (``LR/p`` and ``lr/p`` on macOS, Windows, an SMB or exFAT
    mount) share a unit, whose results run one after another as the serial loop ran them -- side
    by side they would race each other's temporary names and ``os.replace`` (review I-1).
    ``casefold`` is the whole comparison because a group or param_id is ASCII (``NAME_RE``);
    names that could hold other letters would need ``unicodedata.normalize("NFC", ...)`` too."""
    units: dict[str, list[int]] = {}
    for i, leaf in enumerate(leaves):
        units.setdefault(str(leaf).casefold(), []).append(i)
    return list(units.values())


class Workloads:
    def __init__(
        self,
        backend: OpenShiftBackend,
        *,
        preflight: Callable[[str, ResourceRequest], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.backend = backend
        self.home = backend.store.home
        self.repo = backend.repo
        self._preflight = preflight
        self._sleep = sleep
        self._clock = clock
        self._clients: dict[str, ControllerClient] = {}
        #: Controllers (context, namespace) whose lab version a write already checked (C-5).
        self._compatible: set[tuple[str | None, str]] = set()

    # ------------------------------------------------------------ pointers and clients

    def _pointer_path(self, wid: str) -> Path:
        return self.home / "workloads" / f"{check_workload_id(wid)}.json"

    def _pointer(self, wid: str) -> WorkloadPointer | None:
        try:
            return WorkloadPointer.model_validate_json(self._pointer_path(wid).read_text())
        except (OSError, ValueError):
            return None  # absent or unreadable: the ID alone still reads it

    def _client(self, wid: str) -> ControllerClient:
        try:
            check_workload_id(wid)
        except ValueError as e:
            raise LabError(str(e)) from None
        cached = self._clients.get(wid)
        if cached is not None:
            return cached
        ptr = self._pointer(wid)
        if ptr is not None and ptr.context:
            factory = self.backend._job_factory or ocp_client.client_for_job
            client = factory(wid, JobTarget(ptr.context, ptr.namespace, ptr.api_host))
        else:
            client = self.backend._ctl()
        self._clients[wid] = client
        return client

    def drop_clients(self, wid: str) -> None:
        """Forget ``wid``'s cached client and the backend's (and the controller tokens): the
        next call rebuilds them from the kubeconfig as it is now."""
        self._clients.pop(wid, None)
        self.backend.drop_clients()

    def _require_compatible(self, client: ControllerClient) -> None:
        """Refuse a write to a controller whose workload API may not match ours (C-5, spec
        "Upgrades while a workload is open"): one of another major version, or OLDER than this
        client -- an older controller drops request fields it does not know. A newer one within
        the major is fine, so appending clients need not all upgrade at once. Asked once per
        controller per client (``/healthz``); reads never ask. A version that cannot be read
        (either side unparseable, or the health check unanswered) never blocks: one line on
        stderr, and the write goes ahead -- it is the controller's own answer that counts."""
        key = (getattr(client, "context", None), client.namespace)
        if key in self._compatible:
            return
        local = lab.__version__
        try:
            theirs = client.healthz(timeout=VERSION_CHECK_TIMEOUT_S).get("lab_version")
        except (ControllerUnavailable, ControllerError) as e:
            reply = getattr(e, "reply", None)  # a stalled tick's 503 still names its version
            theirs = reply.get("lab_version") if isinstance(reply, dict) else None
            if theirs is None:
                print(f"[lab] could not ask the controller its lab version ({e}); going ahead",
                      file=sys.stderr)
                return  # asked again by the next write
        remote, ours = parse_version(None if theirs is None else str(theirs)), parse_version(local)
        if remote is None or ours is None:
            print(f"[lab] cannot compare the controller's lab version ({theirs!r}) with this "
                  f"client's ({local!r}); going ahead without the workload API check",
                  file=sys.stderr)
        elif remote[0] != ours[0]:
            raise LabError(
                f"the controller runs lab {theirs} and this client lab {local}: another major "
                "version, whose workload API this client cannot rely on. Put the controller on "
                f"this client's version with `lab openshift setup`, or move this project to lab "
                f"{remote[0]}.x.")
        elif remote < ours:
            raise LabError(
                f"the controller runs lab {theirs}, older than this client's lab {local}: a "
                "command that changes a workload needs a controller at least as new (an older "
                "one may drop what it does not know). Upgrade the controller with `lab "
                "openshift setup` (it serves the whole namespace).")
        self._compatible.add(key)

    def _write_pointer(self, wid: str, client: ControllerClient, name: str | None,
                       created_at: datetime) -> None:
        ptr = WorkloadPointer(
            workload_id=wid, context=getattr(client, "context", None) or None,
            namespace=client.namespace, api_host=getattr(client, "api_host", None) or None,
            name=name, created_at=created_at)
        path = self._pointer_path(wid)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, ptr.model_dump_json(indent=2))

    # ------------------------------------------------------------ create

    def create(
        self,
        *,
        command: str,
        resources: ResourceRequest,
        max_workers: int,
        max_attempts: int = 3,
        name: str | None = None,
        request_id: str | None = None,
        allow_dirty: bool = True,
        preflight: bool = True,
    ) -> dict[str, Any]:
        from lab.backends.openshift import build_ocp_bundle
        from lab.backends.skypilot import current_project
        from lab.openshift.gpus import resolve
        from lab.openshift.objects import runs_dir_hash

        if max_workers < 1:
            raise LabError("max_workers must be >= 1")
        if max_attempts < 1:
            raise LabError("max_attempts must be >= 1")
        if preflight and self._preflight is not None:
            self._preflight("openshift", resources)  # a refusal propagates
        repo = self.repo
        dirty = is_dirty(repo)
        if dirty and not allow_dirty:
            raise LabError("working tree is dirty; commit or pass allow_dirty=True (FR-B1)")
        lock = repo / "uv.lock"
        try:
            lock_sha = uv_lock_sha256(lock)
        except FileNotFoundError as e:
            raise LabError(
                f"no uv.lock at {lock} — the lab records its sha256 so the remote environment "
                "provably matches yours (FR-B2). Run `uv lock` in this project first "
                "(`uv init` first if it is not uv-managed yet)."
            ) from e
        client = self.backend._ctl()
        self._require_compatible(client)  # before the bundle is built and sent
        created_at = now()
        wid = new_workload_id(created_at)
        commit = current_commit(repo)
        diff_ref: str | None = None
        if dirty:
            diff_ref = capture_diff(repo, self.home / "workloads" / wid)
            if diff_ref is None:
                raise LabError(
                    "working tree changed during submit (no diff to capture); retry (FR-B1)")
        code = CodeRef(git_commit=commit, git_dirty=dirty, diff_ref=diff_ref)
        code.assert_fail_closed()
        req = resources.openshift
        spec = WorkloadSpec(
            workload_id=wid, name=name, project=current_project() or "",
            runs_dir_hash=runs_dir_hash(self.home), command=command,
            gpu=resolve(resources.accelerators), cpus=resources.cpus, memory=resources.memory,
            mounts=list(req.mounts) if req else [],
            secret_env=list(req.secret_env) if req else [],
            max_workers=max_workers, max_attempts=max_attempts, code=code,
            uv_lock_sha256=lock_sha, lab_version=lab.__version__, created_at=created_at,
            request_id=request_id)
        data = build_ocp_bundle(repo, self.home, git_commit=commit, git_dirty=dirty, label=wid)
        client.workload_upload_bundle(wid, data)
        try:
            answer = client.workload_create(spec)
        except ControllerUnavailable:
            # The controller may have applied the create and lost the reply; the same spec
            # (same wid, same digest) comes back as a 200 replay. The bundle upload before it
            # is idempotent until the create lands.
            answer = client.workload_create(spec)
        answered = str(answer.get("workload_id") or wid)  # a replayed request_id: theirs, not ours
        self._write_pointer(answered, client, name, created_at)
        self._clients[answered] = client
        from lab.attribution import record_job

        record_job(answered, project=spec.project or None, runs_dir=self.home)
        return {"workload_id": answered, "replayed": bool(answer.get("replayed")),
                "context": getattr(client, "context", None), "namespace": client.namespace}

    # ------------------------------------------------------------ writes

    def append(self, wid: str, request: dict[str, Any]) -> dict[str, Any]:
        try:
            req = AppendRequest.model_validate(request)
        except ValidationError as e:
            raise LabError(f"invalid append request: {_fields(e)}") from None
        body = req.model_dump(mode="json")
        digest = req.digest()
        # The append's preflight is this version check only; quota and schedule are checked at
        # create, and a quota that changes later shows up as the workload's `blocked` status.
        client = self._writer(wid)
        try:
            return client.workload_append(wid, body, digest)
        except ControllerUnavailable:
            # The reply may have been lost after the controller applied it; the same request id
            # makes the resend safe (it returns the stored receipt with replayed: true).
            return client.workload_append(wid, body, digest)

    def _writer(self, wid: str) -> ControllerClient:
        """``wid``'s client, for a command that changes the workload (version-checked, C-5)."""
        client = self._client(wid)
        self._require_compatible(client)
        return client

    def seal(self, wid: str) -> dict[str, Any]:
        return self._writer(wid).workload_seal(wid)

    # Operator controls. Each is idempotent on the controller (pausing a paused workload says
    # ``already: true``), so a lost reply is safe to resend by re-running the command; none is
    # resent here, as seal is not -- a resent retry would answer ``already`` for items the lost
    # reply requeued, and that receipt would mislead.

    def pause(self, wid: str) -> dict[str, Any]:
        """No new claims; running items are told to stop (each saves a checkpoint or not and is
        released) and the workers exit. Completed results are kept."""
        return self._writer(wid).workload_pause(wid)

    def resume(self, wid: str) -> dict[str, Any]:
        return self._writer(wid).workload_resume(wid)

    def cancel(self, wid: str) -> dict[str, Any]:
        """Every queued item becomes ``cancelled`` and the workload takes nothing more; running
        items are stopped, and a result one of them still completes is accepted."""
        return self._writer(wid).workload_cancel(wid)

    def retry(self, wid: str, keys: list[str] | None = None) -> dict[str, Any]:
        """Failed items back to the queue with a fresh attempt budget: ``keys`` (item keys,
        ``group/param``), or every failed item (``None``). The controller's answer as it is: a
        queued or running key needs nothing (a no-op, so a resend is safe); an unknown,
        succeeded or cancelled one is refused, naming it."""
        return self._writer(wid).workload_retry(wid, keys)

    # ------------------------------------------------------------ reads

    def status(self, wid: str) -> dict[str, Any]:
        return self._client(wid).workload_status(wid)

    def items(self, wid: str, *, states: list[str] | None = None, group: str | None = None,
              limit: int | None = None, cursor: str | None = None) -> dict[str, Any]:
        return self._client(wid).workload_items(
            wid, states=states, group=group, limit=limit, cursor=cursor)

    def manifest(self, wid: str, *, limit: int | None = None,
                 cursor: str | None = None) -> dict[str, Any]:
        """The workload's provenance manifest. With neither ``limit`` nor ``cursor``, the whole
        of it (every page walked, no ``next_cursor``); with either, that one page as the
        controller answers it (``next_cursor`` continues it)."""
        client = self._client(wid)
        if limit is not None or cursor is not None:
            return client.workload_manifest(wid, limit=limit, cursor=cursor)
        items: list[dict[str, Any]] = []
        at: str | None = None
        while True:
            page = client.workload_manifest(wid, limit=MANIFEST_PAGE, cursor=at)
            items += page.get("items") or []
            nxt = page.get("next_cursor")
            if not nxt:  # the last page -- or an older controller, which sends every item
                break
            if nxt == at:
                raise LabError(f"reading the manifest of {wid}: the controller's cursor did not "
                               f"advance past {at}")
            at = str(nxt)
        out = {k: v for k, v in page.items() if k != "next_cursor"}
        if len(items) != out.get("item_count", len(items)):
            raise LabError(f"reading the manifest of {wid}: {len(items)} items read, but the "
                           f"controller counts {out.get('item_count')}")
        out["items"] = items
        # The header is the last page's; an earlier page's item may have moved on since. Never
        # claim complete over an item read before it succeeded.
        out["complete"] = bool(out.get("complete")) and all(
            i.get("state") == "succeeded" for i in items)
        return out

    def results(self, wid: str, *, to: Path | None = None, limit: int | None = None,
                cursor: str | None = None) -> dict[str, Any]:
        """The accepted results, in acceptance order: ``{"results": [{"key", "group",
        "param_id", "params", "attempt", "result_sha256", "files"}], "next_cursor"}``, read
        from the manifest's items that have one (P2-R4). ``result_sha256`` is the sha256 of the
        result's ``result.json`` and ``files`` how many files it lists (P2-R20: the controller
        keeps no file list). With neither ``limit`` nor ``cursor``, every result; ``limit``
        returns at most that many, and ``next_cursor`` (``None``: no more) continues after them.

        With ``to``, each result is downloaded to ``to/<group>/<param_id>/`` along a chain of
        trust: its ``result.json`` first, checked against ``result_sha256`` and kept there; then
        every file it lists, to ``<name>``, each checked against its sha256 in ``result.json``.
        Anything that does not match is refused (a LabError naming it) and never left under its
        name. A file already there with the right sha256 is not fetched again -- an interrupted
        download is finished by running this again -- and one there that differs is refused,
        never overwritten. Adds ``to``, ``files_downloaded`` and ``files_present`` (the
        result files, not their ``result.json``). ``LAB_OCP_FETCH_CONCURRENCY`` results are
        fetched at once (default :data:`DEFAULT_FETCH_CONCURRENCY`; ``1``: one at a time)."""
        if limit is not None and limit < 1:
            raise LabError("limit must be >= 1")
        concurrency = _fetch_concurrency() if to is not None else 1
        client = self._client(wid)
        rows: list[dict[str, Any]] = []
        at = cursor
        while True:
            # Always a whole page: every call is a round trip through the tunnel, and a page
            # sized to the results still wanted made one per item scanned (1,111 calls for 10
            # results in 1e5 items at limit=100). A limit reached mid-page sets the cursor --
            # a position -- right after the last result returned.
            page = client.workload_manifest(wid, limit=MANIFEST_PAGE, cursor=at)
            items = page.get("items") or []
            nxt = page.get("next_cursor") or None
            stop: int | None = None
            for i, it in enumerate(items):
                if "result" not in it:
                    if it.get("state") == "succeeded":
                        raise LabError(
                            f"the controller does not report the results of {wid} (it is "
                            "older than this client); upgrade it with `lab openshift setup`")
                    continue
                res = it["result"]
                if res:
                    if not isinstance(res.get("result_sha256"), str):
                        raise LabError(
                            f"the controller reports the results of {wid} without their "
                            "result_sha256 (it is older than this client); upgrade it with "
                            "`lab openshift setup`")
                    rows.append({"key": it["key"], "group": it["group"],
                                 "param_id": it["param_id"], "params": it.get("params", {}),
                                 "attempt": res["attempt"],
                                 "result_sha256": res["result_sha256"],
                                 "files": res.get("files")})
                    if limit is not None and len(rows) >= limit:
                        stop = i
                        break
            if stop is not None:
                more = nxt is not None or any(it.get("result") for it in items[stop + 1:])
                at = str(int(at or 0) + stop + 1) if more else None
                break
            if nxt is None:
                at = None
                break
            if nxt == at:
                raise LabError(f"reading the results of {wid}: the controller's cursor did not "
                               f"advance past {at}")
            at = str(nxt)
        out: dict[str, Any] = {"results": rows, "next_cursor": at}
        if to is not None:
            fetched, present = self._download(client, wid, Path(to), rows,
                                              concurrency=concurrency)
            out |= {"to": str(to), "files_downloaded": fetched, "files_present": present}
        return out

    @staticmethod
    def _download(client: ControllerClient, wid: str, to: Path, rows: list[dict[str, Any]],
                  *, concurrency: int) -> tuple[int, int]:
        """Fetch and verify ``rows``' results under ``to`` (see :meth:`results`): the ledger's
        digest -> ``result.json`` -> each file. Every result's folder is checked before
        anything is fetched, and every name a ``result.json`` lists before any of its files is.
        Returns (files fetched, files already present), summed over the results.

        Results are fetched ``concurrency`` at a time (L-5), each unit of :func:`_units` (one
        folder, case-insensitively) one after another; ``1`` is the plain loop, one at a time.
        The first failure starts no further result, and those under way stop before their next
        request. The error raised is the earliest failed result's in ``rows``, its own kind with
        how many others failed added to its message -- and an exception that is not a
        :class:`LabError` (a bug) as itself. A Ctrl-C cancels the results not started, waits for
        the requests in flight and re-raises."""
        plan = [(row, _result_dir(to, row)) for row in rows]
        fetched = present = 0
        units = _units([leaf for _, leaf in plan])
        if concurrency == 1 or len(units) <= 1:
            for row, leaf in plan:
                f, p = _download_one(client, wid, row, leaf)
                fetched, present = fetched + f, present + p
            return fetched, present
        stop = threading.Event()
        failed: dict[int, BaseException] = {}  # row index -> what it raised

        def run(unit: list[int]) -> tuple[int, int]:
            f = p = 0
            for i in unit:
                if stop.is_set():
                    break  # an earlier failure (or Ctrl-C): the rest never start
                row, leaf = plan[i]
                try:
                    got = _download_one(client, wid, row, leaf, stop)
                except _Stopped:
                    break
                except BaseException as e:
                    failed[i] = e
                    stop.set()
                    break
                f, p = f + got[0], p + got[1]
            return f, p

        pool = ThreadPoolExecutor(max_workers=min(concurrency, len(units)),
                                  thread_name_prefix="lab-workload-results")
        try:
            futures: list[Future[tuple[int, int]]] = [pool.submit(run, u) for u in units]
            wait(futures)
        except BaseException:  # Ctrl-C: never wait for every queued result
            stop.set()
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        pool.shutdown(wait=True)
        for fut in futures:
            f, p = fut.result()
            fetched, present = fetched + f, present + p
        if not failed:
            return fetched, present
        errors = [failed[i] for i in sorted(failed)]
        bug = next((e for e in errors if not isinstance(e, LabError)), None)
        if bug is not None:
            raise bug
        first, others = errors[0], len(errors) - 1
        if others:
            # Re-raised as its own kind: the ledger groups failures by type (review M-1), and an
            # outage fails every result under way at once.
            first.args = (f"{first} (and {others} other result{'s' if others > 1 else ''} "
                          "failed)",)
        raise first

    def list_workloads(self) -> list[dict[str, Any]]:
        rows = self.backend._ctl().workload_list()
        for row in rows:
            wid = row.get("workload_id")
            if isinstance(wid, str) and self._pointer_path_exists(wid):
                row["local"] = True
        return rows

    def _pointer_path_exists(self, wid: str) -> bool:
        try:
            return self._pointer_path(wid).exists()
        except ValueError:
            return False

    def wait(self, wid: str, *, until: Literal["caught_up", "finished"],
             timeout_s: float | None = None, poll_s: float = POLL_FLOOR_S) -> dict[str, Any]:
        """Poll the status until ``until`` is reached and return it. A cancelled workload also
        ends the wait (it would never get there): the caller tells the two apart by
        ``progress`` -- ``lab workload wait`` exits 4 on it. A controller outage, an expired
        login or a kubeconfig that no longer reaches the cluster is "no news yet"; a broken
        workload or any other refusal ends it at once. ``timeout_s`` (``None``: none) is the
        only bound; :class:`WaitTimeout` carries the last status read."""
        if until not in ("caught_up", "finished"):
            raise LabError("until must be 'caught_up' or 'finished'")
        interval = max(poll_s, POLL_FLOOR_S)
        # A cancelled workload never reaches caught_up: ending on it keeps an unbounded wait finite.
        accepted = {"caught_up", "finished", "cancelled"} if until == "caught_up" else {
            "finished", "cancelled"}
        deadline = None if timeout_s is None else self._clock() + timeout_s
        last: dict[str, Any] = {}
        warned: set[str] = set()

        def warn(line: str) -> None:  # once per distinct message, never once per poll
            if line not in warned:
                warned.add(line)
                print(line, file=sys.stderr)  # stdout carries only JSON

        while True:
            # A broken workload (WorkloadBroken) and any other refusal end the wait at once:
            # they are the controller's answer, and polling would only repeat it (I-3).
            try:
                last = self.status(wid)
            except ControllerUnavailable as e:
                warn(f"[lab] {wid}: controller unavailable, still waiting ({e})")
            except (OcpAuthError, OcpContextError) as e:
                # An `oc login` expiring mid-wait -- workloads run for days -- or a kubeconfig
                # that no longer reaches the cluster is "no news yet", as in `lab wait` (final2
                # M3): drop the cached clients so the next poll sees a fresh login.
                events.note("workload_wait.openshift_auth" if isinstance(e, OcpAuthError)
                            else "workload_wait.openshift_context", workload_id=wid, error=str(e))
                self.drop_clients(wid)
                warn(f"[lab] {wid}: {e} — still waiting; its status is read again on the next "
                     "poll (this wait's own timeout is the bound)")
            else:
                if last.get("progress") in accepted:
                    return last
            pause = interval
            if deadline is not None:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    raise WaitTimeout(
                        f"{wid} did not reach {until} within {timeout_s:g}s "
                        f"(progress: {last.get('progress', 'unknown')})", last)
                pause = min(interval, remaining)
            self._sleep(pause)
