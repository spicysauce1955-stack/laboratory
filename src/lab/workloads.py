"""Workloads, laptop side: create a tracked, growing set of work items under one ID and read it back.

A thin library over the controller's ``/v1/workloads`` routes (:mod:`lab.openshift.workload`); the
CLI and MCP tools wrap it. **The workload ID alone is enough to read one**: ``create`` writes a
small pointer file (``<home>/workloads/<wid>.json``) recording the cluster it went to, and a read
with no pointer (a workload made on another machine) goes to the backend's own client (``LAB_OCP_
CONTEXT`` / the current context). The library never writes stdout; notes go to stderr.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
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
    ControllerUnavailable,
    JobTarget,
    OcpAuthError,
    OcpContextError,
)
from lab.openshift.workload.model import (
    AppendRequest,
    WorkloadSpec,
    check_workload_id,
    new_workload_id,
)
from lab.openshift.workload.service import ITEMS_PAGE_MAX

if TYPE_CHECKING:
    from lab.backends.openshift import OpenShiftBackend

POLL_FLOOR_S = 30.0
#: Items per manifest page when the library walks the whole manifest.
MANIFEST_PAGE = ITEMS_PAGE_MAX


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
        client = self.backend._ctl()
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
        client = self._client(wid)
        try:
            return client.workload_append(wid, body, digest)
        except ControllerUnavailable:
            # The reply may have been lost after the controller applied it; the same request id
            # makes the resend safe (it returns the stored receipt with replayed: true).
            return client.workload_append(wid, body, digest)

    def seal(self, wid: str) -> dict[str, Any]:
        return self._client(wid).workload_seal(wid)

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
